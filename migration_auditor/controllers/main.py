from odoo import http
from odoo.http import content_disposition, request


class MigrationAuditorController(http.Controller):

    @http.route("/migration_auditor/run/<int:run_id>/xlsx", type="http", auth="user")
    def export_run_xlsx(self, run_id, **kwargs):
        run = request.env["migration.audit.run"].browse(run_id).exists()
        if not run:
            raise request.not_found()
        run.check_access_rights("read")
        run.check_access_rule("read")
        content = run._xlsx_content()
        filename = "migration-audit-%s.xlsx" % run.id
        return request.make_response(content, headers=[
            ("Content-Type",
             "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"),
            ("Content-Disposition", content_disposition(filename)),
        ])

    @http.route("/migration_auditor/mapping.json", type="http", auth="user")
    def export_mapping(self, **kwargs):
        mapping = request.env["migration.audit.mapping"]
        mapping.check_access_rights("read")
        return request.make_response(mapping._export_json(), headers=[
            ("Content-Type", "application/json"),
            ("Content-Disposition", content_disposition("field_mappings.json")),
        ])
