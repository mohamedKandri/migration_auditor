import json

from odoo import _, api, fields, models
from odoo.exceptions import ValidationError
from odoo.tools.misc import file_open

from ..services import mapping as mapping_service

SHIPPED_FILE = "migration_auditor/data/field_mappings.json"


class MigrationAuditMapping(models.Model):
    _name = "migration.audit.mapping"
    _description = "Renamed / Removed Field or Model Between Versions"
    _order = "version_major, model, field, id"
    _rec_name = "model"

    version = fields.Char(required=True, help="Odoo version where the change happened, "
                                               "e.g. 17.0")
    version_major = fields.Integer(compute="_compute_version_major", store=True)
    model = fields.Char(string="Model (old name)", required=True)
    change_type = fields.Selection(
        [("field_renamed", "Field renamed"), ("field_removed", "Field removed"),
         ("model_renamed", "Model renamed"), ("model_removed", "Model removed")],
        required=True, default="field_renamed")
    field = fields.Char(string="Field (old name)")
    new_field = fields.Char()
    new_model = fields.Char()
    note = fields.Char()
    origin = fields.Selection([("shipped", "Shipped with the module"), ("user", "User")],
                              default="user", required=True)
    active = fields.Boolean(default=True)

    _sql_constraints = [
        ("mapping_unique", "unique(version, model, change_type, field)",
         "This change is already mapped."),
    ]

    @api.depends("version")
    def _compute_version_major(self):
        for entry in self:
            head = (entry.version or "").split(".", 1)[0]
            entry.version_major = int(head) if head.isdigit() else 0

    @api.constrains("change_type", "field", "new_field", "new_model", "version")
    def _check_entry(self):
        for entry in self:
            if not entry.version_major:
                raise ValidationError(_("The version must look like 17.0."))
            if entry.change_type.startswith("field") and not entry.field:
                raise ValidationError(_("A field change needs the old field name."))
            if entry.change_type == "field_renamed" and not entry.new_field:
                raise ValidationError(_("A field rename needs the new field name."))
            if entry.change_type == "model_renamed" and not entry.new_model:
                raise ValidationError(_("A model rename needs the new model name."))

    def _entries(self):
        """Active entries as plain dicts for :mod:`services.mapping`."""
        return [{
            "version": entry.version_major, "model": entry.model,
            "change_type": entry.change_type, "field": entry.field,
            "new_field": entry.new_field, "new_model": entry.new_model,
            "note": entry.note,
        } for entry in self.search([])]

    @api.model
    def _import_entries(self, entries, origin):
        """Create or update mapping records from parsed entries."""
        count = 0
        for values in entries:
            existing = self.with_context(active_test=False).search([
                ("version", "=", "%s.0" % values["version"]),
                ("model", "=", values["model"]),
                ("change_type", "=", values["change_type"]),
                ("field", "=", values["field"] or False),
            ], limit=1)
            vals = dict(values, version="%s.0" % values["version"], origin=origin)
            if existing:
                if existing.origin == "user" and origin == "shipped":
                    continue  # never override a user's own entry
                existing.write(vals)
            else:
                self.create(vals)
            count += 1
        return count

    @api.model
    def _load_shipped_mappings(self):
        with file_open(SHIPPED_FILE, "r") as handle:
            entries = mapping_service.load_json(handle.read())
        return self._import_entries(entries, "shipped")

    def action_reload_shipped(self):
        count = self._load_shipped_mappings()
        return {
            "type": "ir.actions.client", "tag": "display_notification",
            "params": {"title": _("Mapping reloaded"),
                       "message": _("%(count)s entries loaded from the shipped file.", count=count),
                       "type": "success",
                       "next": {"type": "ir.actions.client", "tag": "soft_reload"}},
        }

    @api.model
    def _export_json(self):
        rows = [{
            "version": entry.version, "model": entry.model,
            "change_type": entry.change_type, "field": entry.field or None,
            "new_field": entry.new_field or None, "new_model": entry.new_model or None,
            "note": entry.note or None,
        } for entry in self.search([])]
        return json.dumps({"mappings": rows}, indent=2)
