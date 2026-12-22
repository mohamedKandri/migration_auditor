"""PDF and XLSX reports (checklist F)."""
import io
import re
import zipfile

from odoo.tests import tagged

from .common import PREFIX, AuditCase, FakeConnector


@tagged("post_install", "-at_install")
class TestExport(AuditCase):

    def test_25_pdf_report(self):
        old = FakeConnector(self.env, [self.old("LOST")])
        with_findings = self.audit(old, self.line(check_missing=True))
        empty = self.new_run(self.line(check_missing=True))
        for run, expected in ((with_findings, PREFIX + "LOST"), (empty, "New audit")):
            # The PDF is this page printed by wkhtmltopdf
            html, kind = self.env["ir.actions.report"]._render_qweb_html(
                "migration_auditor.report_audit_run", run.ids)
            self.assertEqual(kind, "html")
            self.assertIn(expected, html.decode())
        self.assertIn("0.0 %", self.env["ir.actions.report"]._render_qweb_html(
            "migration_auditor.report_audit_run", with_findings.ids)[0].decode())

    def test_26_xlsx_has_no_formula_or_link(self):
        self.partner("A", function="new")
        self.partner("B", function="new")
        old = FakeConnector(self.env, [
            self.old("A", function="=1+1"), self.old("B", function="http://link.example")])
        run = self.audit(old, self.line(check_fields=True, compare_fields="function"))
        with zipfile.ZipFile(io.BytesIO(run._xlsx_content())) as book:
            sheets = "".join(book.read(name).decode() for name in book.namelist()
                             if name.endswith(".xml"))
        self.assertFalse(re.findall(r"<f[ >]", sheets), "The file contains a formula")
        self.assertNotIn("<hyperlink", sheets)
        self.assertIn(">=1+1<", sheets)
        self.assertIn(">http://link.example<", sheets)
