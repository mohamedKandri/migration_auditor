"""Differences between the two databases are found (checklist A and G)."""
from odoo.tests import tagged

from .common import PREFIX, AuditCase, FakeConnector


@tagged("post_install", "-at_install")
class TestChecks(AuditCase):

    def test_01_missing_and_extra_records(self):
        self.partner("KEPT")
        old = FakeConnector(self.env, [self.old("KEPT"), self.old("LOST")])
        run = self.audit(old, self.line(check_count=True, check_missing=True))
        self.assertEqual(self.findings(run, "missing"), [
            ("error", PREFIX + "LOST", "Record missing in the new database")])
        self.assertEqual(self.findings(run, "count")[0][0], "error")

        self.partner("LOST")
        self.partner("EXTRA")
        run = self.audit(old, self.line(check_count=True, check_missing=True))
        self.assertFalse(self.findings(run, "missing"))
        self.assertEqual(self.findings(run, "count"), [
            ("warning", "", "1 more records in the new database (2 -> 3)")])

    def test_02_changed_and_lost_values(self):
        self.partner("A", function="Buyer", email=False)
        self.partner("B", function="Same", email="b@example.com")
        old = FakeConnector(self.env, [
            self.old("A", function="Seller", email="a@example.com"),
            self.old("B", function="Same", email="b@example.com")])
        run = self.audit(old, self.line(check_fields=True, compare_fields="function, email"))
        self.assertCountEqual(self.findings(run, "fields"), [
            ("warning", PREFIX + "A", "Value changed: function"),
            ("error", PREFIX + "A", "Value lost: email was set and is now empty")])
        changed = run.result_ids.filtered(lambda r: r.field_name == "function")
        self.assertEqual((changed.old_value, changed.new_value), ("Seller", "Buyer"))

    def test_03_archived_record(self):
        self.partner("A", active=False)
        self.partner("B")
        old = FakeConnector(self.env, [self.old("A"), self.old("B")])
        run = self.audit(old, self.line(check_active=True))
        self.assertEqual(self.findings(run), [
            ("warning", PREFIX + "A", "Archived in the new database")])

    def _total_line(self, group_by=False):
        rule = {"name": "Sum", "sum_field": "partner_latitude", "group_by": group_by,
                "domain": "[('ref', '=like', '%s%%')]" % PREFIX}
        return self.line(check_totals=True, total_rule_ids=[(0, 0, rule)])

    def test_04_totals_per_group(self):
        self.partner("A", function="North", partner_latitude=10)
        self.partner("B", function="South", partner_latitude=18)
        old = FakeConnector(self.env)
        old.sums = {"North": 10.0, "South": 20.0}
        run = self.audit(old, self._total_line("function"))
        self.assertEqual(self.findings(run, "totals"), [
            ("error", "South", "Sum: South differs (20.00 -> 18.00, delta -2.00)")])

        old.sums = {"North": 10.0, "South": 18.0}
        run = self.audit(old, self._total_line("function"))
        self.assertEqual([f[0] for f in self.findings(run, "totals")], ["info"])

    def test_05_total_of_no_record(self):
        old = FakeConnector(self.env)
        for group_by, sums in ((False, {None: 0.0}), ("function", {})):
            old.sums = sums
            run = self.audit(old, self._total_line(group_by))
            self.assertEqual([f[0] for f in self.findings(run)], ["info"])

    def test_06_broken_link(self):
        partner = self.partner("A")
        self.env.flush_all()
        self.env.cr.execute("ALTER TABLE res_partner DROP CONSTRAINT res_partner_title_fkey")
        self.env.cr.execute("UPDATE res_partner SET title = 99999999 WHERE id = %s",
                            [partner.id])
        run = self.audit(FakeConnector(self.env), self.line(check_references=True))
        broken = run.result_ids.filtered(lambda r: r.res_id == partner.id)
        self.assertEqual((broken.check_type, broken.severity, broken.field_name),
                         ("references", "error", "title"))
        self.assertIn("res.partner.title points to res.partner.title #99999999",
                      broken.message)
        self.assertEqual(broken.record_key, "#%d" % partner.id)
        action = broken.action_open_record()
        self.assertEqual(action["domain"], [("id", "=", partner.id)])
        self.assertEqual(action["views"][0][1], "list")

    def test_07_removed_field(self):
        old = FakeConnector(self.env)
        for name in ("gone_mapped", "gone_unmapped", "x_custom"):
            old.info[name] = {"type": "char", "store": True, "string": name}
        self.env["migration.audit.mapping"].create({
            "version": "17.0", "model": "res.partner", "change_type": "field_removed",
            "field": "gone_mapped"})
        run = self.audit(old, self.line(check_schema=True))
        found = {r.field_name: r.severity for r in run.result_ids}
        self.assertEqual(found, {
            "gone_mapped": "info", "gone_unmapped": "warning", "x_custom": "error"})

    def test_28_same_findings_in_french(self):
        self.env["res.lang"]._activate_lang("fr_FR")
        country = self.env.ref("base.de")
        country.with_context(lang="en_US").name = "Germany"
        country.with_context(lang="fr_FR").name = "Allemagne"
        self.partner("A", country_id=country.id)
        self.partner("B", country_id=country.id)
        old = FakeConnector(self.env, [
            self.old("A", country_id=(country.id, "Germany")),
            self.old("B", country_id=(1, "France")), self.old("LOST")])
        line = self.line(check_missing=True, check_count=True, check_fields=True,
                         compare_fields="country_id")
        expected = [
            ("error", "", "1 fewer records in the new database (3 -> 2)"),
            ("error", PREFIX + "LOST", "Record missing in the new database"),
            ("warning", PREFIX + "B", "Value changed: country_id")]
        for lang in ("en_US", "fr_FR"):
            run = self.new_run(line).with_context(lang=lang)
            with self.use(old):
                run.action_run_now()
            self.assertCountEqual(self.findings(run), expected, lang)
