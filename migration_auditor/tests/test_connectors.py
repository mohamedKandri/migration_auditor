"""The old database is only ever read, and errors are clear (checklist C)."""
import psycopg2

from odoo import tools
from odoo.tests import tagged
from odoo.tools import mute_logger

from ..services.connectors import READ_METHODS, PostgresConnector, SourceError, XmlRpcConnector
from .common import PREFIX, AuditCase, LoopbackServer


@tagged("post_install", "-at_install")
class TestXmlRpc(AuditCase):

    def _full_line(self, **values):
        checks = dict.fromkeys(("check_count", "check_schema", "check_missing", "check_fields",
                                "check_totals", "check_active"), True)
        rule = {"name": "Sum", "sum_field": "partner_latitude", "group_by": "country_id"}
        return self.line(**dict(checks, match_strategy="xmlid_then_key", total_rule_ids=[
            (0, 0, rule)], compare_fields="name, country_id, partner_latitude", **values))

    def test_05_total_of_no_record(self):
        connector = LoopbackServer(self.env).connector()
        nothing = [("ref", "=", PREFIX + "NOTHING")]
        self.assertEqual(connector.sum_group("res.partner", "partner_latitude", None, nothing),
                         {None: 0.0})
        self.assertEqual(
            connector.sum_group("res.partner", "partner_latitude", "country_id", nothing), {})

    def test_13_never_asks_for_every_field(self):
        partner = self.partner("A")
        server = LoopbackServer(self.env)
        rows = server.connector().search_read("res.partner", [], [("id", "=", partner.id)])
        self.assertEqual(rows, [{"id": partner.id}])
        self.audit(server.connector(), self.line(check_missing=True, match_strategy="xmlid"))
        reads = [kwargs for _model, method, _args, kwargs in server.calls
                 if method in ("read", "search_read")]
        self.assertTrue(reads)
        for kwargs in reads:
            self.assertTrue(kwargs.get("fields"), "A read without fields computes every field")

    def test_14_only_read_methods(self):
        self.partner("A", country_id=self.env.ref("base.fr").id, partner_latitude=12.5)
        server = LoopbackServer(self.env)
        run = self.audit(server.connector(), self._full_line())
        # The old and the new database are the same one here: nothing to report
        self.assertFalse(run.error_count + run.warning_count, self.findings(run))
        methods = {method for _model, method, _args, _kwargs in server.calls}
        self.assertLessEqual({"search_read", "read_group", "search_count", "fields_get"},
                             methods)
        self.assertLessEqual(methods, READ_METHODS)
        connector = server.connector()
        before = len(server.calls)
        for method in ("write", "create", "unlink", "action_archive", "message_post"):
            with self.assertRaises(SourceError):
                connector.execute("res.partner", method, [[1]])
        self.assertEqual(len(server.calls), before, "A refused method reached the server")

    def test_15_user_without_access_rights(self):
        self.partner("A")
        server = LoopbackServer(self.env, access_rights=False)
        run = self.audit(server.connector(), self._full_line())
        self.assertEqual(set(run.line_ids.mapped("state")), {"done"})
        self.assertFalse(run.error_count, self.findings(run))
        self.assertEqual(run.warning_count, 1)
        self.assertIn("External IDs of the old database cannot be read",
                      self.findings(run, severity="warning")[0][2])

    def test_16_clear_connection_errors(self):
        with self.assertRaisesRegex(SourceError, "must start with http"):
            XmlRpcConnector("old.example.com", "old", "reader", "secret")
        with self.assertRaisesRegex(SourceError, "Authentication failed for user 'reader'"):
            LoopbackServer(self.env).connector(password="wrong").version()
        with self.assertRaisesRegex(SourceError, "Cannot reach http://127.0.0.1:1"):
            XmlRpcConnector("http://127.0.0.1:1", "old", "reader", "secret", timeout=3).version()
        self.source.url = "http://127.0.0.1:1"
        self.source.action_test_connection()
        self.assertEqual(self.source.state, "error")
        self.assertIn("Cannot reach", self.source.last_test_message)


@tagged("post_install", "-at_install")
class TestPostgres(AuditCase):
    """The test database plays the old one. Only committed data is visible to
    the second connection, so these tests use the data Odoo ships."""

    def setUp(self):
        super().setUp()
        config = tools.config
        self.connector = PostgresConnector(
            config["db_host"] or None, config["db_port"] or None, self.env.cr.dbname,
            config["db_user"] or None, config["db_password"] or None)
        self.addCleanup(self.connector.close)

    @mute_logger("odoo.sql_db")
    def test_17_writes_are_refused(self):
        for query in ("UPDATE res_country SET code = code",
                      "DELETE FROM res_country",
                      "CREATE TABLE matest (id integer)"):
            with self.assertRaises(psycopg2.errors.ReadOnlySqlTransaction):
                with self.connector._conn.cursor() as cr:
                    cr.execute(query)

    def test_18_same_empty_values_as_odoo(self):
        env = self.env(context={"lang": "en_US", "active_test": False})
        country = env["res.country"]
        view = country.search([("address_view_id", "!=", False)], limit=1).address_view_id.id
        domains = [
            [("vat_label", "=", False)], [("vat_label", "!=", False)],
            [("vat_label", "=", "VAT")], [("vat_label", "!=", "VAT")],
            [("vat_label", "in", ["VAT", "GST"])], [("vat_label", "in", ["VAT", False])],
            [("vat_label", "not in", ["VAT"])], [("vat_label", "not in", ["VAT", False])],
            [("vat_label", "ilike", "vat")], [("vat_label", "not ilike", "vat")],
            [("phone_code", "!=", 33)], [("phone_code", ">", 300)],
            [("state_required", "=", False)], [("state_required", "=", True)],
            [("state_required", "!=", True)],
            [("address_view_id", "=", False)], [("address_view_id", "!=", view)],
            [("currency_id.name", "=", "EUR")],
            [("vat_label", "!=", "VAT"), ("state_required", "=", False)],
        ]
        for domain in domains:
            with self.subTest(domain=domain):
                self.assertEqual(self.connector.count("res.country", domain),
                                 country.search_count(domain))
        self.assertLess(country.search_count([("vat_label", "!=", False)]),
                        country.search_count([]), "No empty value: this test proves nothing")
