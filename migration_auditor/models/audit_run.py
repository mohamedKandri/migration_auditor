import logging
import time

from odoo import _, api, fields, models, release
from odoo.exceptions import AccessError, UserError

from ..services import mapping as mapping_service
from ..services import presets
from ..services.checks import LineAuditor
from ..services.connectors import SourceError, parse_major
from ..services.xlsx import build_workbook
from .audit_profile import MATCH_STRATEGIES

_logger = logging.getLogger(__name__)

RUN_STATES = [
    ("draft", "Draft"),
    ("queued", "Queued"),
    ("running", "Running"),
    ("done", "Done"),
    ("failed", "Failed"),
    ("cancelled", "Cancelled"),
]
DASHBOARD_ISSUES = 6  # findings listed on the dashboard
CRON_TIME_BUDGET = 45  # seconds of work per cron call


def score(checked, errors, warnings):
    """100 % when nothing is wrong; each error costs one checked item, each
    warning half of one."""
    if not checked:
        return None
    return round(max(0.0, 100.0 * (1 - (errors + 0.5 * warnings) / checked)), 1)


class MigrationAuditRun(models.Model):
    _name = "migration.audit.run"
    _description = "Migration Audit Run"
    _order = "id desc"

    name = fields.Char(required=True, readonly=True, copy=False,
                       default=lambda self: _("New audit"))
    profile_id = fields.Many2one("migration.audit.profile", required=True,
                                 ondelete="restrict")
    source_id = fields.Many2one("migration.audit.source", string="Old database",
                                required=True, ondelete="restrict")
    company_id = fields.Many2one("res.company", default=lambda self: self.env.company)
    user_id = fields.Many2one("res.users", string="Started by",
                              default=lambda self: self.env.user, readonly=True)
    state = fields.Selection(RUN_STATES, default="draft", required=True, readonly=True,
                             copy=False, index=True)
    date_start = fields.Datetime(readonly=True, copy=False)
    date_end = fields.Datetime(readonly=True, copy=False)
    source_version = fields.Char(string="Old version", readonly=True, copy=False)
    target_version = fields.Char(string="New version", readonly=True, copy=False)
    log = fields.Text(readonly=True, copy=False)
    line_ids = fields.One2many("migration.audit.run.line", "run_id", string="Models",
                               readonly=True)
    result_ids = fields.One2many("migration.audit.result", "run_id", string="Findings",
                                 readonly=True)
    progress = fields.Float(compute="_compute_stats")
    checked_count = fields.Integer(string="Items checked", compute="_compute_stats")
    error_count = fields.Integer(string="Errors", compute="_compute_stats")
    warning_count = fields.Integer(string="Warnings", compute="_compute_stats")
    info_count = fields.Integer(string="Info", compute="_compute_stats")
    score = fields.Float(compute="_compute_stats", help="100 % = no difference found")

    @api.depends("line_ids.progress", "line_ids.checked_count", "line_ids.error_count",
                 "line_ids.warning_count", "line_ids.info_count")
    def _compute_stats(self):
        for run in self:
            lines = run.line_ids
            run.progress = sum(lines.mapped("progress")) / len(lines) if lines else 0.0
            run.checked_count = sum(lines.mapped("checked_count"))
            run.error_count = sum(lines.mapped("error_count"))
            run.warning_count = sum(lines.mapped("warning_count"))
            run.info_count = sum(lines.mapped("info_count"))
            run.score = score(run.checked_count, run.error_count, run.warning_count) or 0.0

    # ------------------------------------------------------------------
    # actions
    # ------------------------------------------------------------------
    def action_start(self):
        """Queue the run; the cron job processes it in batches."""
        for run in self:
            if run.state not in ("draft", "failed", "cancelled"):
                raise UserError(_("Only draft, failed or cancelled audits can be started."))
            if not run.profile_id.line_ids:
                raise UserError(_("The profile %(profile)s has no model to audit.",
                                  profile=run.profile_id.name))
            run.sudo().line_ids.unlink()
            run.sudo().result_ids.unlink()
            run.write({
                "state": "queued",
                "name": run.name if run.name != _("New audit") else _(
                    "Audit %(date)s", date=fields.Datetime.to_string(fields.Datetime.now())),
                "date_start": False, "date_end": False, "log": False,
                "line_ids": [(0, 0, line._run_line_values())
                             for line in run.profile_id.line_ids],
            })
        self._trigger_cron()
        return True

    def action_cancel(self):
        self.filtered(lambda r: r.state in ("queued", "running")).write({
            "state": "cancelled", "date_end": fields.Datetime.now()})

    def action_run_now(self):
        """Process the whole run in this request (small audits, demos)."""
        self.ensure_one()
        if self.state not in ("draft", "failed", "cancelled"):
            # A queued or running audit belongs to the cron job: processing it
            # here too would make two workers step the same lines.
            raise UserError(_("This audit is already queued or running in the background. "
                              "Wait for it to finish, or cancel it first."))
        self.action_start()
        self.sudo()._process(deadline=None, commit=False)
        return self.action_open_dashboard()

    def action_open_dashboard(self):
        self.ensure_one()
        action = self.env["ir.actions.client"]._for_xml_id(
            "migration_auditor.action_audit_dashboard")
        action["params"] = {"run_id": self.id}
        return action

    def action_view_results(self):
        self.ensure_one()
        action = self.env["ir.actions.act_window"]._for_xml_id(
            "migration_auditor.action_audit_result")
        action["domain"] = [("run_id", "=", self.id)]
        action["context"] = {"search_default_filter_issues": 1,
                             "search_default_group_area": 1,
                             "hide_run": True}
        return action

    def action_export_xlsx(self):
        self.ensure_one()
        return {"type": "ir.actions.act_url", "target": "self",
                "url": "/migration_auditor/run/%d/xlsx" % self.id}

    # ------------------------------------------------------------------
    # processing
    # ------------------------------------------------------------------
    def _trigger_cron(self):
        cron = self.env.ref("migration_auditor.ir_cron_process_audit_runs",
                            raise_if_not_found=False)
        if cron:
            cron.sudo()._trigger()

    @api.model
    def _cron_process_runs(self):
        deadline = time.monotonic() + CRON_TIME_BUDGET
        for run in self.search([("state", "in", ("queued", "running"))], order="id"):
            run._process(deadline=deadline, commit=True)
            if time.monotonic() >= deadline:
                break
        if self.search_count([("state", "in", ("queued", "running"))]):
            self._trigger_cron()

    def _commit(self, commit):
        """Commit between batches in the cron job, so progress is visible and
        a crash never loses finished work. Never inside tests."""
        if commit and not self.env.registry.in_test_mode():
            self.env.cr.commit()  # pylint: disable=invalid-commit

    def _log(self, message):
        stamp = fields.Datetime.to_string(fields.Datetime.now())
        self.log = "%s%s  %s\n" % (self.log or "", stamp, message)

    def _process(self, deadline=None, commit=True):
        """Advance the run until it is finished or ``deadline`` is reached."""
        self.ensure_one()
        run = self.sudo()
        if run.state not in ("queued", "running"):
            return
        connector = None
        try:
            connector = run.source_id._get_connector()
            source_version = connector.version()
        except Exception as exc:  # pylint: disable=broad-except
            # Any setup error (bad URL, bad encryption key, unreachable host)
            # fails this run only: it must never break the cron job for the
            # other runs.
            if not isinstance(exc, (SourceError, UserError)):
                _logger.exception("Migration audit %s: cannot open the old database", run.id)
            if connector is not None:
                connector.close()
            run.write({"state": "failed", "date_end": fields.Datetime.now()})
            run._log(_("Cannot connect to the old database: %(error)s", error=exc))
            run._commit(commit)
            return
        with connector:
            if run.state == "queued":
                run.write({"state": "running", "date_start": fields.Datetime.now(),
                           "source_version": source_version,
                           "target_version": release.version})
                run._log(_("Connected to Odoo %(old)s; auditing into Odoo %(new)s",
                           old=source_version, new=release.version))
                run._commit(commit)
            entries = run.env["migration.audit.mapping"]._entries()
            source_major = parse_major(source_version)
            target_major = release.version_info[0]
            for line in run.line_ids.sorted("sequence"):
                while line.state in ("pending", "records"):
                    if deadline and time.monotonic() >= deadline:
                        return
                    run.invalidate_recordset(["state"])
                    if run.state != "running":
                        return  # cancelled meanwhile
                    resolved = mapping_service.resolve(entries, line.model_name,
                                                       source_major, target_major)
                    line._step(connector, resolved)
                    run._commit(commit)
        if all(line.state in ("done", "failed") for line in run.line_ids):
            run.write({"state": "done", "date_end": fields.Datetime.now()})
            run._log(_("Audit finished: %(errors)s errors, %(warnings)s warnings",
                       errors=run.error_count, warnings=run.warning_count))
            run._commit(commit)

    # ------------------------------------------------------------------
    # dashboard / exports
    # ------------------------------------------------------------------
    @api.model
    def get_dashboard_data(self, run_id=False):
        runs = self.search([], limit=20)
        run = self.browse(run_id or []).exists() or \
            runs.filtered(lambda r: r.state == "done")[:1] or runs[:1]
        if run:
            run.check_access_rule("read")
            runs |= run  # an older audit than the ones listed
        data = {
            "runs": [{"id": r.id, "name": r.name, "state": r.state, "profile": r.profile_id.name,
                      "date": fields.Datetime.to_string(r.date_start or r.create_date)}
                     for r in runs],
            "run": False,
        }
        if not run:
            return data
        area_labels = dict(self.env["migration.audit.result"]._fields["area"]
                           ._description_selection(self.env))
        check_labels = dict(self.env["migration.audit.result"]._fields["check_type"]
                            ._description_selection(self.env))
        areas = {}
        for line in run.line_ids:
            area = areas.setdefault(line.area, {
                "area": line.area, "label": area_labels.get(line.area, line.area),
                "checked": 0, "errors": 0, "warnings": 0, "infos": 0, "models": 0})
            area["checked"] += line.checked_count
            area["errors"] += line.error_count
            area["warnings"] += line.warning_count
            area["infos"] += line.info_count
            area["models"] += 1
        for area in areas.values():
            area["score"] = score(area["checked"], area["errors"], area["warnings"])
        order = [code for code, _label in presets.AREAS]
        groups = self.env["migration.audit.result"].read_group(
            [("run_id", "=", run.id)], ["overflow_count:sum"], ["check_type", "severity"],
            lazy=False)
        checks = {}
        for group in groups:
            row = checks.setdefault(group["check_type"], {
                "check": group["check_type"],
                "label": check_labels.get(group["check_type"], group["check_type"]),
                "error": 0, "warning": 0, "info": 0, "hidden": 0})
            row["hidden"] += group["overflow_count"] or 0
            row[group["severity"]] = group["__count"]
        issues = self.env["migration.audit.result"].search([
            ("run_id", "=", run.id), ("severity", "in", ("error", "warning"))],
            order="severity_rank, id", limit=DASHBOARD_ISSUES)
        data["run"] = {
            "id": run.id, "name": run.name, "state": run.state,
            "progress": round(run.progress, 1),
            "source": run.source_id.name, "profile": run.profile_id.name,
            "source_version": run.source_version, "target_version": run.target_version,
            "date_start": fields.Datetime.to_string(run.date_start),
            "date_end": fields.Datetime.to_string(run.date_end),
            "score": score(run.checked_count, run.error_count, run.warning_count),
            "checked": run.checked_count, "errors": run.error_count,
            "warnings": run.warning_count, "infos": run.info_count,
            "areas": sorted(areas.values(), key=lambda a: order.index(a["area"])
                            if a["area"] in order else 99),
            "checks": sorted(checks.values(), key=lambda c: c["label"]),
            "lines": [{
                "id": line.id, "model": line.model_name,
                "area": area_labels.get(line.area, line.area), "state": line.state,
                "progress": round(line.progress, 1), "checked": line.checked_count,
                "errors": line.error_count, "warnings": line.warning_count,
            } for line in run.line_ids.sorted("sequence")],
            "issues": [{
                "id": issue.id, "severity": issue.severity, "message": issue.message,
                "model": issue.model_name, "record": issue.record_key or "",
                "old_value": issue.old_value or "", "new_value": issue.new_value or "",
                "has_record": issue.has_record,
            } for issue in issues],
            "log": run.log or "",
        }
        return data

    def _xlsx_content(self):
        self.ensure_one()
        return build_workbook(self)


class MigrationAuditRunLine(models.Model):
    _name = "migration.audit.run.line"
    _description = "Migration Audit Run Line"
    _order = "sequence, id"

    run_id = fields.Many2one("migration.audit.run", required=True, ondelete="cascade",
                             index=True)
    company_id = fields.Many2one(related="run_id.company_id", store=True)
    profile_line_id = fields.Many2one("migration.audit.profile.line", ondelete="set null")
    sequence = fields.Integer()
    area = fields.Selection(presets.AREAS, required=True, default="other")
    model_name = fields.Char(string="Model", required=True)
    domain = fields.Char()
    match_strategy = fields.Selection(MATCH_STRATEGIES)
    natural_key = fields.Char()
    compare_fields = fields.Char()
    sample_size = fields.Integer()
    check_count = fields.Boolean()
    check_schema = fields.Boolean()
    check_missing = fields.Boolean()
    check_fields = fields.Boolean()
    check_totals = fields.Boolean()
    check_references = fields.Boolean()
    check_active = fields.Boolean()
    total_rules = fields.Json(help="Copy of the profile's totals when the audit started")
    state = fields.Selection(
        [("pending", "Pending"), ("records", "Comparing records"), ("done", "Done"),
         ("failed", "Failed")], default="pending", required=True)
    offset = fields.Integer(default=0)
    target = fields.Integer(help="Old records to compare record by record")
    progress = fields.Float(compute="_compute_progress")
    checked_count = fields.Integer(string="Items checked")
    error_count = fields.Integer(string="Errors")
    warning_count = fields.Integer(string="Warnings")
    info_count = fields.Integer(string="Info")
    result_ids = fields.One2many("migration.audit.result", "line_id")

    @api.depends("state", "offset", "target")
    def _compute_progress(self):
        for line in self:
            if line.state in ("done", "failed"):
                line.progress = 100.0
            elif line.state == "records" and line.target:
                line.progress = min(99.0, 5.0 + 95.0 * line.offset / line.target)
            else:
                line.progress = 0.0

    def _stored_counts(self):
        groups = self.env["migration.audit.result"].sudo().read_group(
            [("line_id", "=", self.id), ("severity", "!=", "info")],
            ["check_type"], ["check_type"])
        return {g["check_type"]: g["check_type_count"] for g in groups}

    def _step(self, connector, resolved):
        """Run one unit of work: the model checks, or one batch of records."""
        self.ensure_one()
        auditor = LineAuditor(self.env, connector, self, resolved)
        auditor.load_stored(self._stored_counts())
        batch = self.run_id.profile_id.batch_size or 200
        values = {}
        try:
            with self.env.cr.savepoint():
                if self.state == "pending":
                    total = auditor.run_model_checks()
                    if total is None:
                        values["state"] = "done"
                    else:
                        auditor.report_skipped_fields()
                        target = min(total, self.sample_size) if self.sample_size else total
                        values.update(state="records" if target else "done", target=target,
                                      offset=0)
                else:
                    limit = max(0, min(batch, self.target - self.offset))
                    read = auditor.run_batch(self.offset, limit) if limit else 0
                    offset = self.offset + read
                    values["offset"] = offset
                    if not read or offset >= self.target:
                        values["state"] = "done"
        except (SourceError, ValueError, AccessError, UserError) as exc:
            auditor.reset()
            auditor.add("stopped", "error", _("Audit of %(model)s stopped: %(error)s",
                                              model=self.model_name, error=exc))
            values = {"state": "failed"}
            _logger.warning("Migration audit of %s failed: %s", self.model_name, exc)
        except Exception as exc:  # pylint: disable=broad-except
            _logger.exception("Migration audit of %s crashed", self.model_name)
            auditor.reset()
            auditor.add("stopped", "error", _("Audit of %(model)s crashed: %(error)s",
                                              model=self.model_name, error=exc))
            values = {"state": "failed"}
        auditor.flush_overflow()
        self.env["migration.audit.result"].sudo().create([
            dict(finding, run_id=self.run_id.id, line_id=self.id, area=self.area)
            for finding in auditor.findings])
        values.update(
            checked_count=self.checked_count + auditor.checked,
            error_count=self.error_count + auditor.counts["error"],
            warning_count=self.warning_count + auditor.counts["warning"],
            info_count=self.info_count + auditor.counts["info"],
        )
        self.write(values)
