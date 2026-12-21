from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError

from ..services import crypto
from ..services.connectors import PostgresConnector, SourceError, XmlRpcConnector

MANAGER_GROUP = "migration_auditor.group_manager"


class MigrationAuditSource(models.Model):
    _name = "migration.audit.source"
    _description = "Migration Audit Source Database"
    _order = "name"

    name = fields.Char(required=True)
    active = fields.Boolean(default=True)
    company_id = fields.Many2one("res.company", default=lambda self: self.env.company)
    connection_type = fields.Selection(
        [("xmlrpc", "Odoo XML-RPC"), ("postgres", "PostgreSQL (direct, read-only)")],
        required=True, default="xmlrpc",
        help="XML-RPC goes through the old Odoo server and its access rights. "
             "PostgreSQL reads the old database directly in a read-only session.")
    url = fields.Char(string="Server URL", help="e.g. https://old-erp.example.com")
    database = fields.Char(required=True)
    login = fields.Char(string="User",
                        help="Odoo login (XML-RPC) or PostgreSQL role. Use a read-only "
                             "account.")
    pg_host = fields.Char(string="Host")
    pg_port = fields.Integer(string="Port", default=5432)
    pg_sslmode = fields.Selection(
        [("disable", "disable"), ("prefer", "prefer"), ("require", "require"),
         ("verify-full", "verify-full")], string="SSL mode", default="prefer")
    secret = fields.Char(
        string="Password / API key", compute="_compute_secret", inverse="_inverse_secret",
        groups=MANAGER_GROUP,
        help="Write-only: the value is encrypted when saved and never displayed again.")
    secret_encrypted = fields.Char(groups="base.group_system", copy=False)
    has_secret = fields.Boolean(string="Credential stored", compute="_compute_has_secret",
                                store=True)
    state = fields.Selection(
        [("untested", "Not tested"), ("ok", "Connected"), ("error", "Failed")],
        default="untested", readonly=True, copy=False)
    source_version = fields.Char(string="Detected version", readonly=True, copy=False)
    last_test_date = fields.Datetime(readonly=True, copy=False)
    last_test_message = fields.Text(readonly=True, copy=False)

    @api.depends()
    def _compute_secret(self):
        for source in self:
            source.secret = False

    def _inverse_secret(self):
        for source in self:
            if source.secret:
                source.sudo().secret_encrypted = crypto.encrypt(self.env, source.secret)

    @api.depends("secret_encrypted")
    def _compute_has_secret(self):
        for source in self:
            source.has_secret = bool(source.sudo().secret_encrypted)

    @api.onchange("connection_type")
    def _onchange_connection_type(self):
        if self.connection_type == "postgres" and not self.pg_port:
            self.pg_port = 5432

    def _check_manager(self):
        if not self.env.su and not self.env.user.has_group(MANAGER_GROUP):
            raise AccessError(_("Only Migration Auditor managers can use the source "
                                "database credentials directly."))

    def _get_connector(self):
        """Return a connector to the old database. Called by the audit engine
        (with superuser rights) and by managers testing the connection."""
        self.ensure_one()
        self._check_manager()
        password = crypto.decrypt(self.env, self.sudo().secret_encrypted)
        if self.connection_type == "xmlrpc":
            if not (self.url and self.login):
                raise UserError(_("Server URL and user are required for XML-RPC."))
            return XmlRpcConnector(self.url, self.database, self.login, password)
        if not (self.pg_host and self.login):
            raise UserError(_("Host and user are required for PostgreSQL."))
        return PostgresConnector(self.pg_host, self.pg_port, self.database, self.login,
                                 password, sslmode=self.pg_sslmode)

    def action_test_connection(self):
        self.ensure_one()
        self._check_manager()
        try:
            with self._get_connector() as connector:
                version = connector.version()
                partners = connector.count("res.partner")
        except (SourceError, UserError, OSError, ValueError) as exc:
            self.write({"state": "error", "last_test_date": fields.Datetime.now(),
                        "last_test_message": str(exc)})
            return self._notify(_("Connection failed"), str(exc), "danger")
        message = _("Connected to Odoo %(version)s (%(count)s contacts readable).",
                    version=version, count=partners)
        self.write({"state": "ok", "source_version": version,
                    "last_test_date": fields.Datetime.now(), "last_test_message": message})
        return self._notify(_("Connection successful"), message, "success")

    def action_clear_secret(self):
        self._check_manager()
        self.sudo().write({"secret_encrypted": False, "state": "untested"})

    @staticmethod
    def _notify(title, message, kind):
        return {
            "type": "ir.actions.client",
            "tag": "display_notification",
            "params": {"title": title, "message": message, "type": kind, "sticky": False,
                       "next": {"type": "ir.actions.client", "tag": "soft_reload"}},
        }
