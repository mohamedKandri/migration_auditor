"""Who can see and do what (checklist E)."""
from odoo.exceptions import AccessError
from odoo.tests import new_test_user, tagged

from ..services import crypto
from .common import AuditCase


@tagged("post_install", "-at_install")
class TestAccess(AuditCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.auditor = new_test_user(
            cls.env, "matest_auditor", "base.group_user,migration_auditor.group_auditor")
        cls.manager = new_test_user(
            cls.env, "matest_manager", "base.group_user,migration_auditor.group_manager")

    def test_23_auditor_limits(self):
        source = self.source.with_user(self.auditor)
        self.assertEqual(source.name, "Old database")
        for fname in ("secret", "secret_encrypted"):
            with self.assertRaises(AccessError):
                source.read([fname])
        with self.assertRaises(AccessError):
            source.write({"url": "http://elsewhere.test"})
        with self.assertRaises(AccessError):
            source.action_test_connection()

        run = self.new_run(self.line(check_count=True))
        run.user_id = self.manager
        with self.assertRaises(AccessError):
            run.with_user(self.auditor).action_start()
        own = self.env["migration.audit.run"].with_user(self.auditor).create({
            "profile_id": run.profile_id.id, "source_id": self.source.id})
        own.action_start()
        self.assertEqual((run.state, own.state), ("draft", "queued"))

    def test_24_password_is_write_only(self):
        source = self.source.with_user(self.manager)
        source.secret = "s3cret-value"
        self.env.flush_all()
        self.env.invalidate_all()
        self.assertFalse(source.secret)
        self.assertTrue(source.has_secret)
        with self.assertRaises(AccessError):
            source.read(["secret_encrypted"])
        self.env.cr.execute("SELECT secret_encrypted FROM migration_audit_source WHERE id = %s",
                            [source.id])
        stored = self.env.cr.fetchone()[0]
        self.assertNotIn("s3cret-value", stored)
        self.assertEqual(crypto.decrypt(self.env, stored), "s3cret-value")
