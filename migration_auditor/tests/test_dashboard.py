"""What the dashboard receives from the server."""
from unittest.mock import patch

from odoo.exceptions import AccessError
from odoo.tests import new_test_user, tagged

from ..models.audit_run import DASHBOARD_ISSUES
from ..services import checks
from .common import PREFIX, AuditCase, FakeConnector


@tagged("post_install", "-at_install")
class TestDashboard(AuditCase):

    def _data(self, run_id=False, user=None):
        runs = self.env["migration.audit.run"]
        return (runs.with_user(user) if user else runs).get_dashboard_data(run_id)

    def _run_with_differences(self):
        self.partner("A", function="new")
        old = FakeConnector(self.env, [self.old("A", function="old"), self.old("LOST")])
        return self.audit(old, self.line(check_missing=True, check_fields=True,
                                         compare_fields="function"))

    def test_numbers_and_first_findings(self):
        run = self._run_with_differences()
        data = self._data(run.id)["run"]
        self.assertEqual((data["state"], data["errors"], data["warnings"]), ("done", 1, 1))
        self.assertEqual(data["score"], run.score)
        self.assertEqual([(a["area"], a["errors"], a["warnings"]) for a in data["areas"]],
                         [("contacts", 1, 1)])
        self.assertEqual({c["check"]: (c["error"], c["warning"]) for c in data["checks"]
                          if c["error"] or c["warning"]},
                         {"missing": (1, 0), "fields": (0, 1)})
        lost, changed = data["issues"]
        self.assertEqual((lost["severity"], lost["record"], lost["has_record"]),
                         ("error", PREFIX + "LOST", False))
        self.assertEqual((changed["severity"], changed["old_value"], changed["new_value"],
                          changed["has_record"]), ("warning", "old", "new", True))

    def test_long_lists_are_cut(self):
        old = FakeConnector(self.env, [self.old("LOST%d" % i) for i in range(10)])
        with patch.object(checks, "FINDINGS_CAP", 8):
            run = self.audit(old, self.line(check_missing=True))
        data = self._data(run.id)["run"]
        self.assertEqual(data["errors"], 10)
        self.assertEqual(len(data["issues"]), DASHBOARD_ISSUES)
        self.assertEqual([(c["error"], c["hidden"]) for c in data["checks"]], [(8, 2)])

    def test_which_audit_is_shown(self):
        self.env["migration.audit.run"].search([]).unlink()
        self.assertEqual(self._data(), {"runs": [], "run": False})
        done = self._run_with_differences()
        draft = self.new_run(self.line(check_count=True))
        self.assertEqual(self._data()["run"]["id"], done.id, "Results come before drafts")
        self.assertEqual(self._data(draft.id)["run"]["state"], "draft")
        deleted = draft.id
        draft.unlink()
        self.assertEqual(self._data(deleted)["run"]["id"], done.id)

    def test_other_company_is_refused(self):
        run = self._run_with_differences()
        run.company_id = self.env["res.company"].create({"name": "Other company"})
        auditor = new_test_user(self.env, "matest_dashboard",
                                "base.group_user,migration_auditor.group_auditor")
        with self.assertRaises(AccessError):
            self._data(run.id, auditor)
        self.assertNotIn(run.id, [r["id"] for r in self._data(user=auditor)["runs"]])

    def test_run_now_opens_the_dashboard(self):
        self.partner("A")
        run = self.new_run(self.line(check_count=True))
        with self.use(FakeConnector(self.env, [self.old("A")])):
            action = run.action_run_now()
        self.assertEqual((action["tag"], action["params"]),
                         ("migration_auditor.dashboard", {"run_id": run.id}))

    def test_labels_follow_the_language(self):
        self.env["res.lang"]._activate_lang("fr_FR")
        self.env.ref("base.module_migration_auditor")._update_translations("fr_FR")
        run = self._run_with_differences()
        run.line_ids.area = "products"
        data = run.with_context(lang="fr_FR").get_dashboard_data(run.id)["run"]
        self.assertEqual([a["label"] for a in data["areas"]], ["Produits"])
        self.assertIn("Enregistrements manquants", [c["label"] for c in data["checks"]])
