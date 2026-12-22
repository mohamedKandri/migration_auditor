"""An audit runs from start to end, whatever happens (checklist D)."""
from unittest.mock import patch

from odoo import tools
from odoo.exceptions import UserError
from odoo.tests import tagged
from odoo.tools import mute_logger

from ..models.audit_run import score
from ..services.crypto import CONFIG_KEY
from .common import DOMAIN, AuditCase, FakeConnector

RUN_LOGGER = "odoo.addons.migration_auditor.models.audit_run"


@tagged("post_install", "-at_install")
class TestRun(AuditCase):

    def test_19_batches_and_score(self):
        for code in "ABCD":
            self.partner(code)
        old = FakeConnector(self.env, [self.old(code) for code in "ABCDE"])
        run = self.new_run(self.line(check_missing=True), batch_size=2)
        self.assertEqual(run.state, "draft")
        run.action_start()
        self.assertEqual(run.state, "queued")
        with self.use(old):
            self.env["migration.audit.run"]._cron_process_runs()
        self.assertEqual(run.state, "done", run.log)
        self.assertEqual(old.batches, [(0, 2), (2, 2), (4, 1)])
        self.assertEqual((run.checked_count, run.error_count, run.progress), (5, 1, 100.0))
        self.assertEqual(run.score, 80.0)
        self.assertEqual((run.source_version, bool(run.date_end)), ("16.0", True))

        self.assertIsNone(score(0, 0, 0))
        self.assertEqual(score(10, 1, 2), 80.0)
        self.assertEqual(score(1, 5, 0), 0.0)

    @mute_logger(RUN_LOGGER)
    def test_20_one_failing_model(self):
        self.partner("A")
        old = FakeConnector(self.env, [self.old("A")])
        old.fail_on = "res.users"
        run = self.audit(
            old, self.line(model_name="res.users", check_count=True, sequence=1),
            self.line(check_count=True, sequence=2))
        self.assertEqual(run.line_ids.sorted("sequence").mapped("state"), ["failed", "done"])
        self.assertEqual(self.findings(run, "stopped"), [
            ("error", "", "Audit of res.users stopped: planted failure")])
        self.assertEqual([f[0] for f in self.findings(run, "count")], ["info"])

    @mute_logger(RUN_LOGGER)
    def test_failed_step_is_not_counted(self):
        """Items checked before a crash must not inflate the score."""
        self.partner("A")
        old = FakeConnector(self.env, [self.old("A")])
        rule = {"name": "Sum", "sum_field": "partner_latitude"}
        line = self.line(check_count=True, check_totals=True, total_rule_ids=[(0, 0, rule)])
        with patch.object(old, "sum_group", side_effect=ValueError("planted failure")):
            run = self.audit(old, line)
        self.assertEqual((run.line_ids.state, run.checked_count, run.error_count),
                         ("failed", 0, 1))

    def test_started_audit_ignores_profile_edits(self):
        self.partner("A", partner_latitude=5)
        old = FakeConnector(self.env)
        old.sums = {None: 7.0}
        rule = {"name": "Sum", "sum_field": "partner_latitude", "domain": DOMAIN}
        run = self.new_run(self.line(check_totals=True, total_rule_ids=[(0, 0, rule)]))
        run.action_start()
        run.profile_id.line_ids.unlink()
        with self.use(old):
            self.env["migration.audit.run"]._cron_process_runs()
        self.assertEqual(self.findings(run, "totals"), [
            ("error", "", "Sum: (all) differs (7.00 -> 5.00, delta -2.00)")])

    def test_21_run_now_and_cancel(self):
        old = FakeConnector(self.env, [self.old("A")])
        run = self.new_run(self.line(check_count=True))
        run.action_start()
        with self.use(old):
            with self.assertRaises(UserError):
                run.action_run_now()
            run.action_cancel()
            self.assertEqual(run.state, "cancelled")
            self.env["migration.audit.run"]._cron_process_runs()
            self.assertEqual(run.state, "cancelled")
            self.assertFalse(run.result_ids)
            run.action_run_now()
        self.assertEqual(run.state, "done")

    def test_22_bad_key_fails_one_audit(self):
        self.partner("A")
        good_source = self.source.copy({"name": "Good"})
        original = type(self.source)._get_connector
        old = FakeConnector(self.env, [self.old("A")])
        first = self.new_run(self.line(check_count=True))
        second = self.new_run(self.line(check_count=True))
        second.source_id = good_source
        (first + second).action_start()
        with patch.object(type(self.source), "_get_connector",
                          lambda s: old if s == good_source else original(s)), \
                patch.dict(tools.config.options, {CONFIG_KEY: "not-a-key"}):
            self.env["migration.audit.run"]._cron_process_runs()
        self.assertEqual((first.state, second.state), ("failed", "done"))
        self.assertIn("encryption key is invalid", first.log)
