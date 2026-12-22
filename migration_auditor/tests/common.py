"""Stand-ins for the old database, so that no test needs a second Odoo."""
import xmlrpc.client
from unittest.mock import patch

from odoo.tests import TransactionCase

from ..services.connectors import FAULT_ACCESS_DENIED, BaseConnector, XmlRpcConnector

#: Every record of these tests has a reference starting with this prefix
PREFIX = "MATEST-"
DOMAIN = "[('ref', '=like', '%s%%')]" % PREFIX
FIELDS = ("name", "ref", "email", "active", "country_id", "function", "partner_latitude")


class FakeConnector(BaseConnector):
    """An old database held in memory. Domains are ignored: ``rows`` are the
    records the audited domain would return."""

    kind = "fake"

    def __init__(self, env, rows=(), fields=FIELDS, model="res.partner"):
        self.model = model
        self.rows = [dict(row, id=row.get("id", 900000 + i)) for i, row in enumerate(rows)]
        self.info = {
            name: {"type": field.type, "relation": field.comodel_name or False,
                   "store": bool(field.store), "required": bool(field.required),
                   "string": field.string}
            for name, field in env[model]._fields.items() if name in fields}
        self.external_ids = {}
        self.xmlids_readable = True
        self.sums = {}
        self.fail_on = None
        self.batches = []

    def version(self):
        return "16.0"

    def model_exists(self, model):
        return True

    def fields_info(self, model):
        return self.info

    def count(self, model, domain=None):
        if model == self.fail_on:
            raise ValueError("planted failure")
        return len(self.rows)

    def search_read(self, model, fields, domain=None, offset=0, limit=None, order="id"):
        self.batches.append((offset, limit))
        rows = self.rows[offset:offset + limit if limit else None]
        return [dict({f: row.get(f, f == "active") for f in fields}, id=row["id"])
                for row in rows]

    def can_read_xmlids(self):
        return self.xmlids_readable

    def xmlids(self, model, ids):
        if not self.xmlids_readable:
            return {}
        return {i: x for i, x in self.external_ids.items() if i in ids}

    def sum_group(self, model, field, groupby=None, domain=None):
        return self.sums


class LoopbackServer:
    """An Odoo server answering XML-RPC calls from the test database itself.
    Answers are really encoded and decoded, so a value that XML-RPC cannot
    carry (``None``) fails here as it does on a real server."""

    def __init__(self, env, access_rights=True, password="secret"):
        self.env = env(user=env.ref("base.user_admin"), su=False)
        self.access_rights = access_rights
        self.password = password
        self.calls = []

    def authenticate(self, _database, _login, password, _agent):
        return self.env.uid if password == self.password else False

    def version(self):
        return {"server_version": "16.0"}

    def execute_kw(self, _database, _uid, _password, model, method, args, kwargs):
        self.calls.append((model, method, args, kwargs))
        if model.startswith("ir.model") and not self.access_rights:
            raise xmlrpc.client.Fault(FAULT_ACCESS_DENIED, "You are not allowed to access this")
        kwargs = dict(kwargs)
        records = self.env[model].with_context(**kwargs.pop("context", {}))
        if method == "read":
            records, args = records.browse(args[0]), args[1:]
        result = getattr(records, method)(*args, **kwargs)
        if method == "read_group" and not args[2]:
            # Up to Odoo 16 the sum of no record is None; Odoo 17 answers False
            for row in result:
                row.update({f: None for f in args[1] if row.get(f) is False})
        self.env.flush_all()
        try:
            content = xmlrpc.client.dumps((result,), methodresponse=True, allow_none=False)
        except TypeError as exc:
            raise xmlrpc.client.Fault(1, "Traceback\n%s" % exc) from exc
        return xmlrpc.client.loads(content)[0][0]

    def connector(self, password="secret"):
        connector = XmlRpcConnector("http://old.test", "old", "reader", password)
        connector._common = connector._object = self
        return connector


class AuditCase(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env = cls.env(context=dict(cls.env.context, tracking_disable=True))
        cls.Partner = cls.env["res.partner"]
        cls.source = cls.env["migration.audit.source"].create({
            "name": "Old database", "url": "http://old.test", "database": "old",
            "login": "reader", "secret": "secret"})
        run_class = type(cls.env["migration.audit.run"])
        # A test never commits, not even through the cron job
        cls.startClassPatcher(patch.object(run_class, "_commit", lambda self, commit: None))

    def partner(self, code, **values):
        return self.Partner.create(dict({"name": code, "ref": PREFIX + code}, **values))

    @staticmethod
    def old(code, **values):
        return dict({"name": code, "ref": PREFIX + code, "active": True}, **values)

    def line(self, **values):
        """Values of a profile line with every check off but the given ones."""
        checks = dict.fromkeys(("check_count", "check_schema", "check_missing", "check_fields",
                                "check_totals", "check_references", "check_active"), False)
        return dict({"model_name": "res.partner", "area": "contacts", "domain": DOMAIN,
                     "match_strategy": "key", "natural_key": "ref"}, **dict(checks, **values))

    def new_run(self, *lines, **profile):
        profile = self.env["migration.audit.profile"].create(dict({
            "name": "Test", "line_ids": [(0, 0, line) for line in lines]}, **profile))
        return self.env["migration.audit.run"].create({
            "profile_id": profile.id, "source_id": self.source.id})

    def use(self, connector):
        """Make every source open ``connector``."""
        return patch.object(type(self.source), "_get_connector", lambda source: connector)

    def audit(self, connector, *lines, **profile):
        run = self.new_run(*lines, **profile)
        with self.use(connector):
            run.action_run_now()
        self.assertEqual(run.state, "done", run.log)
        return run

    def findings(self, run, check=None, severity=None):
        """[(severity, record key, message)] of the findings of a run."""
        results = run.result_ids
        if check:
            results = results.filtered(lambda r: r.check_type == check)
        if severity:
            results = results.filtered(lambda r: r.severity == severity)
        return [(r.severity, r.record_key or "", r.message) for r in results]
