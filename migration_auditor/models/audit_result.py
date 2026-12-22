from odoo import _, api, fields, models
from odoo.exceptions import UserError

from ..services import presets

CHECK_TYPES = [
    ("count", "Record counts"),
    ("missing", "Missing records"),
    ("fields", "Field values"),
    ("totals", "Totals"),
    ("references", "Broken references"),
    ("schema", "Renamed / removed fields"),
    ("active", "Archived records"),
    ("stopped", "Audit stopped"),
]
SEVERITIES = [("error", "Error"), ("warning", "Warning"), ("info", "Info")]


class MigrationAuditResult(models.Model):
    _name = "migration.audit.result"
    _description = "Migration Audit Finding"
    _order = "run_id desc, severity_rank, area, model_name, id"
    _rec_name = "message"

    run_id = fields.Many2one("migration.audit.run", required=True, ondelete="cascade",
                             index=True, readonly=True)
    line_id = fields.Many2one("migration.audit.run.line", ondelete="cascade", readonly=True)
    company_id = fields.Many2one(related="run_id.company_id", store=True)
    area = fields.Selection(presets.AREAS, readonly=True, index=True)
    model_name = fields.Char(string="Model", readonly=True, index=True)
    check_type = fields.Selection(CHECK_TYPES, string="Check", required=True, readonly=True,
                                  index=True)
    severity = fields.Selection(SEVERITIES, required=True, readonly=True, index=True)
    severity_rank = fields.Integer(compute="_compute_severity_rank", store=True)
    message = fields.Char(required=True, readonly=True)
    record_key = fields.Char(string="Record", readonly=True,
                             help="External ID or natural key of the record")
    field_name = fields.Char(string="Field", readonly=True)
    old_value = fields.Char(readonly=True)
    new_value = fields.Char(readonly=True)
    res_model = fields.Char(string="New model", readonly=True)
    res_id = fields.Many2oneReference(string="New record ID", model_field="res_model",
                                      readonly=True)
    old_res_id = fields.Integer(string="Old record ID", readonly=True)
    overflow_count = fields.Integer(readonly=True)
    has_record = fields.Boolean(compute="_compute_has_record")

    @api.depends("severity")
    def _compute_severity_rank(self):
        ranks = {"error": 0, "warning": 1, "info": 2}
        for result in self:
            result.severity_rank = ranks.get(result.severity, 3)

    @api.depends("res_model", "res_id")
    def _compute_has_record(self):
        for result in self:
            result.has_record = bool(result.res_model and result.res_id
                                     and result.res_model in self.env)

    def action_open_record(self):
        self.ensure_one()
        if not self.has_record:
            raise UserError(_("This finding is not linked to a record of the new database."))
        record = self.env[self.res_model].browse(self.res_id).exists()
        if not record:
            raise UserError(_("Record %(model)s #%(id)s no longer exists.",
                              model=self.res_model, id=self.res_id))
        if self.check_type == "references":
            # Odoo cannot show the form of a record pointing to a missing one:
            # show it in a list, where it can be exported or archived
            return {
                "type": "ir.actions.act_window",
                "name": self.message,
                "res_model": self.res_model,
                "domain": [("id", "=", self.res_id)],
                "views": [(False, "list"), (False, "form")],
                "target": "current",
                "context": {"active_test": False},
            }
        return {
            "type": "ir.actions.act_window",
            "res_model": self.res_model,
            "res_id": self.res_id,
            "views": [(False, "form")],
            "target": "current",
            "context": {"active_test": False},
        }
