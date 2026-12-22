from odoo import _, api, fields, models
from odoo.exceptions import ValidationError

from ..services import presets
from ..services.checks import parse_domain

MATCH_STRATEGIES = [
    ("xmlid_then_key", "External ID, then natural key"),
    ("xmlid", "External ID only"),
    ("key", "Natural key"),
    ("id", "Database ID (in-place upgrade)"),
]

CHECK_FIELDS = ("check_count", "check_schema", "check_missing", "check_fields",
                "check_totals", "check_references", "check_active")


class MigrationAuditPreset(models.Model):
    _name = "migration.audit.preset"
    _description = "Migration Audit Preset"
    _order = "sequence, id"

    name = fields.Char(required=True, translate=True)
    code = fields.Char(required=True)
    sequence = fields.Integer(default=10)

    _sql_constraints = [("code_unique", "unique(code)", "Preset codes must be unique.")]


class MigrationAuditProfile(models.Model):
    _name = "migration.audit.profile"
    _description = "Migration Audit Profile"
    _order = "name"

    name = fields.Char(required=True)
    active = fields.Boolean(default=True)
    description = fields.Text()
    company_id = fields.Many2one("res.company", default=lambda self: self.env.company)
    preset_ids = fields.Many2many("migration.audit.preset", string="Presets")
    line_ids = fields.One2many("migration.audit.profile.line", "profile_id", string="Models",
                               copy=True)
    batch_size = fields.Integer(default=200, help="Old records read per batch. Smaller "
                                                  "batches keep each job short.")
    line_count = fields.Integer(compute="_compute_line_count")

    @api.depends("line_ids")
    def _compute_line_count(self):
        for profile in self:
            profile.line_count = len(profile.line_ids)

    @api.constrains("batch_size")
    def _check_batch_size(self):
        if any(p.batch_size < 1 or p.batch_size > 5000 for p in self):
            raise ValidationError(_("The batch size must be between 1 and 5000."))

    def action_apply_presets(self):
        """Add the lines of the selected presets that are not there yet."""
        for profile in self:
            existing = set(profile.line_ids.mapped("model_name"))
            commands = []
            for preset in profile.preset_ids:
                for line in presets.PRESETS.get(preset.code, []):
                    if line["model_name"] in existing:
                        continue
                    existing.add(line["model_name"])
                    commands.append((0, 0, self.env["migration.audit.profile.line"]
                                     ._values_from_preset(line)))
            profile.line_ids = commands
        return True

    @api.model
    def _create_default_profile(self):
        """Create the "Full audit" profile on install (once)."""
        if self.with_context(active_test=False).search_count([]):
            return self.browse()
        profile = self.create({
            "name": _("Full audit (all areas)"),
            "description": _("Every preset: contacts, products, sales, purchases, "
                             "inventory, accounting and point of sale."),
            "preset_ids": [(6, 0, self.env["migration.audit.preset"].search([]).ids)],
        })
        profile.action_apply_presets()
        return profile


class MigrationAuditProfileLine(models.Model):
    _name = "migration.audit.profile.line"
    _description = "Migration Audit Profile Line"
    _order = "sequence, id"

    profile_id = fields.Many2one("migration.audit.profile", required=True, ondelete="cascade",
                                 index=True)
    sequence = fields.Integer(default=10)
    area = fields.Selection(presets.AREAS, required=True, default="other")
    model_name = fields.Char(string="Model", required=True,
                             help="Technical name in the OLD database, e.g. sale.order")
    domain = fields.Char(default="[]",
                         help="Records to audit, written with the old field names")
    match_strategy = fields.Selection(MATCH_STRATEGIES, default="xmlid_then_key",
                                      required=True)
    natural_key = fields.Char(help="Comma-separated fields identifying a record when it "
                                   "has no external ID, e.g. 'default_code' or "
                                   "'name, company_id'")
    compare_fields = fields.Char(help="Comma-separated fields compared value by value "
                                      "(old names)")
    sample_size = fields.Integer(help="0 = compare all records; otherwise only the N most "
                                      "recent ones")
    check_count = fields.Boolean(string="Counts", default=True)
    check_schema = fields.Boolean(string="Schema", default=True)
    check_missing = fields.Boolean(string="Missing", default=True)
    check_fields = fields.Boolean(string="Fields", default=True)
    check_totals = fields.Boolean(string="Totals", default=True)
    check_references = fields.Boolean(string="References", default=True)
    check_active = fields.Boolean(string="Archived", default=True)
    total_rule_ids = fields.One2many("migration.audit.total.rule", "line_id",
                                     string="Totals that must match", copy=True)

    @api.constrains("domain", "match_strategy", "natural_key")
    def _check_config(self):
        for line in self:
            try:
                parse_domain(line.domain)
            except ValueError as exc:
                raise ValidationError(str(exc)) from exc
            if line.match_strategy == "key" and not line.natural_key and \
                    (line.check_missing or line.check_fields or line.check_active):
                raise ValidationError(_("Model %(model)s: a natural key is required to "
                                        "match records by key.", model=line.model_name))

    @api.model
    def _values_from_preset(self, line):
        values = {key: line[key] for key in ("model_name", "area") + CHECK_FIELDS
                  if key in line}
        values.update({
            "domain": line.get("domain", "[]"),
            "match_strategy": line.get("match_strategy", "xmlid_then_key"),
            "natural_key": line.get("natural_key", False),
            "compare_fields": line.get("compare_fields", False),
            "total_rule_ids": [(0, 0, {
                "sum_field": field, "group_by": group_by, "domain": domain, "name": label,
            }) for field, group_by, domain, label in line.get("totals", [])],
        })
        return values

    def _run_line_values(self):
        """Snapshot of this line for a run, so later profile edits do not
        change the meaning of past runs."""
        self.ensure_one()
        values = {field: self[field] for field in CHECK_FIELDS}
        values.update({
            "profile_line_id": self.id, "sequence": self.sequence, "area": self.area,
            "model_name": self.model_name.strip(), "domain": self.domain,
            "match_strategy": self.match_strategy, "natural_key": self.natural_key,
            "compare_fields": self.compare_fields, "sample_size": self.sample_size,
            "total_rules": [{
                "name": rule.name, "sum_field": rule.sum_field,
                "group_by": rule.group_by or False, "domain": rule.domain or "[]",
            } for rule in self.total_rule_ids],
        })
        return values


class MigrationAuditTotalRule(models.Model):
    _name = "migration.audit.total.rule"
    _description = "Migration Audit Total That Must Match"

    line_id = fields.Many2one("migration.audit.profile.line", required=True,
                              ondelete="cascade", index=True)
    name = fields.Char(string="Label", required=True)
    sum_field = fields.Char(required=True, help="Numeric field to sum, e.g. amount_total")
    group_by = fields.Char(help="Optional field to group by, e.g. partner_id")
    domain = fields.Char(default="[]")

    @api.constrains("domain")
    def _check_domain(self):
        for rule in self:
            try:
                parse_domain(rule.domain)
            except ValueError as exc:
                raise ValidationError(str(exc)) from exc
