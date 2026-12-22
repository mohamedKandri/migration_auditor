"""Old and new records are paired correctly (checklist B)."""
from odoo.tests import tagged

from .common import PREFIX, AuditCase, FakeConnector


@tagged("post_install", "-at_install")
class TestMatching(AuditCase):

    def _missing(self, old, **values):
        return self.findings(self.audit(old, self.line(check_missing=True, **values)), "missing")

    def test_08_external_id_then_key(self):
        renamed = self.partner("NEW-CODE")
        by_key = self.partner("KEY")
        self.env["ir.model.data"].create({
            "module": "matest", "name": "partner_a", "model": "res.partner",
            "res_id": renamed.id})
        old = FakeConnector(self.env, [
            self.old("OLD-CODE", id=901, function="1"), self.old("KEY", id=902, function="2"),
            self.old("LOST", id=903)])
        old.external_ids = {901: "matest.partner_a", 902: "matest.unknown"}
        run = self.audit(old, self.line(match_strategy="xmlid_then_key", check_missing=True,
                                        check_fields=True, compare_fields="function"))
        self.assertEqual(self.findings(run, "missing"), [
            ("error", PREFIX + "LOST", "Record missing in the new database")])
        matched = run.result_ids.filtered(lambda r: r.check_type == "fields")
        self.assertEqual({r.old_res_id: r.res_id for r in matched},
                         {901: renamed.id, 902: by_key.id})

    def test_09_empty_key_is_not_missing(self):
        old = FakeConnector(self.env, [{"id": 901, "name": "No ref", "ref": False}])
        found = self._missing(old)
        self.assertEqual([f[0] for f in found], ["info"])
        self.assertIn("1 record(s) not compared: their natural key (ref) is empty", found[0][2])

    def test_10_duplicate_key_is_not_missing(self):
        self.partner("OLD-TWICE")
        self.partner("NEW-TWICE")
        self.partner("NEW-TWICE")
        old = FakeConnector(self.env, [
            self.old("OLD-TWICE"), self.old("OLD-TWICE"), self.old("NEW-TWICE")])
        found = self._missing(old)
        self.assertEqual([f[0] for f in found], ["info"])
        self.assertIn("3 record(s) not compared: their natural key is not unique", found[0][2])

    def test_11_key_with_spaces(self):
        partner = self.partner("SPACE ")
        self.env.flush_all()
        self.env.cr.execute("SELECT ref FROM res_partner WHERE id = %s", [partner.id])
        self.assertEqual(self.env.cr.fetchone()[0], PREFIX + "SPACE ")
        self.assertFalse(self._missing(FakeConnector(self.env, [self.old("SPACE ")])))

    def test_12_unreadable_external_ids(self):
        self.partner("A")
        old = FakeConnector(self.env, [self.old("A"), self.old("LOST")])
        old.xmlids_readable = False
        found = self._missing(old, match_strategy="xmlid_then_key")
        self.assertCountEqual([f[:2] for f in found], [
            ("warning", ""), ("error", PREFIX + "LOST")])
        self.assertIn("Records are matched by natural key only.",
                      next(f[2] for f in found if f[0] == "warning"))
