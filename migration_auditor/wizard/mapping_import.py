import base64

from odoo import _, fields, models
from odoo.exceptions import UserError

from ..services import mapping as mapping_service


class MigrationAuditMappingImport(models.TransientModel):
    _name = "migration.audit.mapping.import"
    _description = "Import a Field Mapping File"

    file = fields.Binary(required=True)
    filename = fields.Char()

    def action_import(self):
        self.ensure_one()
        try:
            content = base64.b64decode(self.file).decode("utf-8")
            entries = mapping_service.load_json(content)
        except (ValueError, UnicodeDecodeError) as exc:
            raise UserError(_("This is not a valid mapping file: %(error)s",
                              error=exc)) from exc
        count = self.env["migration.audit.mapping"]._import_entries(entries, "user")
        return {
            "type": "ir.actions.client", "tag": "display_notification",
            "params": {"title": _("Mapping imported"),
                       "message": _("%(count)s entries imported.", count=count),
                       "type": "success",
                       "next": {"type": "ir.actions.act_window_close"}},
        }
