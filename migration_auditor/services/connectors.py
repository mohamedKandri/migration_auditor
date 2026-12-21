"""Read-only access to the old ("source") database.

Two connectors share one small interface so that the checks never care how
the old data is fetched:

* :class:`XmlRpcConnector` talks to a running Odoo through its external API.
  Only read methods can be called: anything else raises before a request is
  sent.
* :class:`PostgresConnector` reads the old database directly. The session is
  opened read-only (``default_transaction_read_only``) so even a role with
  write privileges cannot modify data through it.

Values are returned "raw but uniform": many2one values are ``(id, label)``
tuples, everything else as Odoo returns it.
"""
import re
import socket
import xmlrpc.client
from collections import defaultdict

try:
    import psycopg2
    from psycopg2 import sql
except ImportError:  # pragma: no cover - psycopg2 is an Odoo requirement
    psycopg2 = sql = None

READ_METHODS = frozenset({
    "search", "search_count", "search_read", "read", "read_group",
    "fields_get",
})

# Columns tried, in order, to give a many2one a human label in SQL mode.
LABEL_COLUMNS = ("complete_name", "name")

_VERSION_RE = re.compile(r"(\d+)\.(\d+)")


class SourceError(Exception):
    """The old database cannot be reached or cannot answer a query."""


def parse_major(version):
    """'16.0', 'saas~16.4', '16.0.1.3' -> 16 (0 if unknown)."""
    match = _VERSION_RE.search(version or "")
    return int(match.group(1)) if match else 0


def translated(value, lang="en_US"):
    """Odoo >= 16 stores translatable fields as JSON: pick one language."""
    if isinstance(value, dict):
        return value.get(lang) or next(iter(value.values()), None)
    return value


class BaseConnector:
    """Interface every connector implements."""

    kind = "base"
    #: How many2one labels are built: ``display_name`` (XML-RPC) or
    #: ``label`` (first of complete_name/name, used by SQL mode).
    m2o_mode = "display_name"

    def version(self):
        raise NotImplementedError

    def major(self):
        return parse_major(self.version())

    def model_exists(self, model):
        raise NotImplementedError

    def fields_info(self, model):
        """{field: {type, relation, store, required, string}}"""
        raise NotImplementedError

    def count(self, model, domain=None):
        raise NotImplementedError

    def search_read(self, model, fields, domain=None, offset=0, limit=None,
                    order="id"):
        raise NotImplementedError

    def xmlids(self, model, ids):
        """{res_id: 'module.name'}"""
        raise NotImplementedError

    def sum_group(self, model, field, groupby=None, domain=None):
        """{group label (or None): sum}"""
        raise NotImplementedError

    def close(self):
        """Release resources (connections)."""

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


class _TimeoutTransport(xmlrpc.client.Transport):
    def __init__(self, timeout, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._timeout = timeout

    def make_connection(self, host):
        conn = super().make_connection(host)
        conn.timeout = self._timeout
        return conn


class _TimeoutSafeTransport(xmlrpc.client.SafeTransport):
    def __init__(self, timeout, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._timeout = timeout

    def make_connection(self, host):
        conn = super().make_connection(host)
        conn.timeout = self._timeout
        return conn


class XmlRpcConnector(BaseConnector):
    kind = "xmlrpc"
    m2o_mode = "display_name"

    def __init__(self, url, database, login, password, timeout=60):
        self.url = (url or "").rstrip("/")
        self.database = database
        self.login = login
        self._password = password
        transport_cls = (_TimeoutSafeTransport if self.url.startswith("https")
                         else _TimeoutTransport)
        self._common = xmlrpc.client.ServerProxy(
            "%s/xmlrpc/2/common" % self.url, transport=transport_cls(timeout),
            allow_none=True)
        self._object = xmlrpc.client.ServerProxy(
            "%s/xmlrpc/2/object" % self.url, transport=transport_cls(timeout),
            allow_none=True)
        self._uid = None
        self._version = None

    # -- low level -----------------------------------------------------
    def _call(self, func, *args):
        try:
            return func(*args)
        except xmlrpc.client.Fault as exc:
            raise SourceError(exc.faultString.strip().splitlines()[-1]) from exc
        except (OSError, socket.timeout, xmlrpc.client.ProtocolError) as exc:
            raise SourceError("Cannot reach %s: %s" % (self.url, exc)) from exc

    @property
    def uid(self):
        if self._uid is None:
            uid = self._call(self._common.authenticate, self.database,
                             self.login, self._password, {})
            if not uid:
                raise SourceError("Authentication failed for user %r on database %r"
                                  % (self.login, self.database))
            self._uid = uid
        return self._uid

    def execute(self, model, method, args=None, kwargs=None):
        if method not in READ_METHODS:
            raise SourceError("Method %r is not allowed: the source is read-only" % method)
        kwargs = dict(kwargs or {})
        context = dict(kwargs.pop("context", None) or {})
        context.setdefault("active_test", False)
        context.setdefault("lang", "en_US")
        kwargs["context"] = context
        return self._call(self._object.execute_kw, self.database, self.uid,
                          self._password, model, method, args or [], kwargs)

    # -- interface -----------------------------------------------------
    def version(self):
        if self._version is None:
            info = self._call(self._common.version)
            self._version = str(info.get("server_version") or "")
            # Authenticate now, so that "Test connection" checks credentials too
            self.uid  # pylint: disable=pointless-statement
        return self._version

    def model_exists(self, model):
        return bool(self.execute("ir.model", "search_count", [[("model", "=", model)]]))

    def fields_info(self, model):
        rows = self.execute("ir.model.fields", "search_read", [[("model", "=", model)]], {
            "fields": ["name", "ttype", "relation", "store", "required",
                       "field_description"]})
        return {
            row["name"]: {
                "type": row["ttype"],
                "relation": row["relation"] or False,
                "store": row["store"],
                "required": row["required"],
                "string": row["field_description"],
            }
            for row in rows
        }

    def count(self, model, domain=None):
        return self.execute(model, "search_count", [domain or []])

    def search_read(self, model, fields, domain=None, offset=0, limit=None,
                    order="id"):
        kwargs = {"fields": list(fields), "offset": offset, "order": order}
        if limit:
            kwargs["limit"] = limit
        rows = self.execute(model, "search_read", [domain or []], kwargs)
        for row in rows:
            for key, value in row.items():
                if isinstance(value, list) and len(value) == 2 and isinstance(value[0], int) \
                        and isinstance(value[1], str):
                    row[key] = (value[0], value[1])
        return rows

    def xmlids(self, model, ids):
        if not ids:
            return {}
        rows = self.execute("ir.model.data", "search_read", [[
            ("model", "=", model), ("res_id", "in", list(ids))]], {
            "fields": ["module", "name", "res_id"], "order": "id"})
        result = {}
        for row in rows:
            result.setdefault(row["res_id"], "%s.%s" % (row["module"], row["name"]))
        return result

    def sum_group(self, model, field, groupby=None, domain=None):
        groupbys = [groupby] if groupby else []
        rows = self.execute(model, "read_group", [domain or [], [field], groupbys], {
            "lazy": False})
        result = {}
        for row in rows:
            label = None
            if groupby:
                value = row.get(groupby)
                if isinstance(value, (list, tuple)):
                    label = value[1]
                elif value is not False:
                    label = str(value)
            result[label] = (result.get(label) or 0.0) + (row.get(field) or 0.0)
        return result


class PostgresConnector(BaseConnector):
    """Direct, read-only SQL access to an Odoo database."""

    kind = "postgres"
    m2o_mode = "label"

    def __init__(self, host, port, database, user, password, sslmode="prefer",
                 timeout=30):
        if psycopg2 is None:
            raise SourceError("psycopg2 is not installed")
        try:
            self._conn = psycopg2.connect(
                host=host, port=port or 5432, dbname=database, user=user,
                password=password, sslmode=sslmode or "prefer",
                connect_timeout=timeout, application_name="migration_auditor",
                options="-c default_transaction_read_only=on")
            self._conn.set_session(readonly=True, autocommit=True)
        except psycopg2.Error as exc:
            raise SourceError(str(exc).strip()) from exc
        self._columns = {}
        self._fields = {}
        self._labels = {}
        self._version = None

    def close(self):
        if getattr(self, "_conn", None) is not None:
            self._conn.close()
            self._conn = None

    # -- low level -----------------------------------------------------
    def _fetch(self, query, params=None):
        try:
            with self._conn.cursor() as cr:
                cr.execute(query, params)
                return cr.fetchall()
        except psycopg2.Error as exc:
            raise SourceError(str(exc).strip()) from exc

    @staticmethod
    def table(model):
        return model.replace(".", "_")

    def _table_columns(self, table):
        if table not in self._columns:
            rows = self._fetch(
                "SELECT column_name FROM information_schema.columns "
                "WHERE table_schema = current_schema() AND table_name = %s", (table,))
            self._columns[table] = {row[0] for row in rows}
        return self._columns[table]

    def _label_column(self, table):
        if table not in self._labels:
            columns = self._table_columns(table)
            self._labels[table] = next((c for c in LABEL_COLUMNS if c in columns), None)
        return self._labels[table]

    def _where(self, model, domain):
        """Translate a simple domain (implicit AND, one-level dotted paths)."""
        clauses, params = [], []
        fields = self.fields_info(model)
        columns = self._table_columns(self.table(model))
        for leaf in domain or []:
            if leaf == "&":
                continue
            if not isinstance(leaf, (list, tuple)) or len(leaf) != 3:
                raise SourceError("Domain operator %r is not supported in PostgreSQL mode; "
                                  "use XML-RPC mode or a simpler domain" % (leaf,))
            path, operator, value = leaf
            column, closing = self._column_for(model, path, fields, columns)
            clause, clause_params = self._leaf_sql(column, closing, operator, value)
            clauses.append(clause)
            params.extend(clause_params)
        if not clauses:
            return sql.SQL("TRUE"), []
        return sql.SQL(" AND ").join(clauses), params

    def _column_for(self, model, path, fields, columns):
        """Return (column expression, closing SQL) for a domain path."""
        if "." not in path:
            if path not in columns:
                raise SourceError("Field %s.%s is not stored in the old database" % (model, path))
            return sql.Identifier(path), sql.SQL("")
        head, tail = path.split(".", 1)
        info = fields.get(head) or {}
        if info.get("type") != "many2one" or "." in tail:
            raise SourceError("Only one-level many2one paths are supported in "
                              "PostgreSQL mode (got %r)" % path)
        rel_table = self.table(info["relation"])
        if tail not in self._table_columns(rel_table):
            raise SourceError("Field %s.%s is not stored" % (info["relation"], tail))
        # e.g. location_id IN (SELECT id FROM stock_location WHERE usage = %s)
        column = sql.SQL("{} IN (SELECT id FROM {} WHERE {}").format(
            sql.Identifier(head), sql.Identifier(rel_table), sql.Identifier(tail))
        return column, sql.SQL(")")

    @staticmethod
    def _leaf_sql(column, closing, operator, value):
        operators = {"=": "=", "!=": "<>", "<": "<", ">": ">", "<=": "<=", ">=": ">=",
                     "like": "LIKE", "ilike": "ILIKE", "not like": "NOT LIKE",
                     "not ilike": "NOT ILIKE"}
        if operator in ("in", "not in"):
            values = list(value or [])
            if not values:
                return (sql.SQL("FALSE") if operator == "in" else sql.SQL("TRUE")), []
            sql_op = sql.SQL("= ANY(%s)") if operator == "in" else sql.SQL("<> ALL(%s)")
            return sql.SQL("{} {}{}").format(column, sql_op, closing), [values]
        if operator not in operators:
            raise SourceError("Operator %r is not supported in PostgreSQL mode" % operator)
        if value is False or value is None:
            # Booleans are stored as false, other types as NULL
            if operator == "=":
                return sql.SQL("COALESCE({}::text, 'false') = 'false'{}").format(
                    column, closing), []
            if operator == "!=":
                return sql.SQL("COALESCE({}::text, 'false') <> 'false'{}").format(
                    column, closing), []
        if operator in ("like", "ilike", "not like", "not ilike"):
            value = "%%%s%%" % value
        return sql.SQL("{} {} %s{}").format(column, sql.SQL(operators[operator]), closing), \
            [value]

    # -- interface -----------------------------------------------------
    def version(self):
        if self._version is None:
            rows = self._fetch("SELECT latest_version FROM ir_module_module "
                               "WHERE name = 'base' AND state = 'installed'")
            if not rows:
                raise SourceError("This database is not an Odoo database")
            self._version = rows[0][0] or ""
        return self._version

    def model_exists(self, model):
        return bool(self._fetch("SELECT 1 FROM ir_model WHERE model = %s", (model,)))

    def fields_info(self, model):
        if model not in self._fields:
            rows = self._fetch(
                "SELECT name, ttype, relation, store, required, field_description "
                "FROM ir_model_fields WHERE model = %s", (model,))
            self._fields[model] = {
                name: {"type": ttype, "relation": relation or False,
                       "store": bool(store), "required": bool(required),
                       "string": translated(desc)}
                for name, ttype, relation, store, required, desc in rows
            }
        return self._fields[model]

    def count(self, model, domain=None):
        where, params = self._where(model, domain)
        query = sql.SQL("SELECT count(*) FROM {} WHERE {}").format(
            sql.Identifier(self.table(model)), where)
        return self._fetch(query, params)[0][0]

    def search_read(self, model, fields, domain=None, offset=0, limit=None,
                    order="id"):
        table = self.table(model)
        columns = self._table_columns(table)
        info = self.fields_info(model)
        wanted = ["id"] + [f for f in fields if f != "id" and f in columns]
        where, params = self._where(model, domain)
        direction = sql.SQL("DESC") if "desc" in (order or "").lower() else sql.SQL("ASC")
        query = sql.SQL("SELECT {} FROM {} WHERE {} ORDER BY id {} OFFSET %s").format(
            sql.SQL(", ").join(map(sql.Identifier, wanted)), sql.Identifier(table),
            where, direction)
        params = params + [offset or 0]
        if limit:
            query = sql.SQL("{} LIMIT %s").format(query)
            params.append(limit)
        rows = [dict(zip(wanted, values)) for values in self._fetch(query, params)]
        # Resolve many2one labels in one query per field
        for fname in wanted:
            finfo = info.get(fname) or {}
            if finfo.get("type") == "many2one":
                self._resolve_labels(rows, fname, finfo["relation"])
            elif finfo.get("type") in ("char", "text", "html", "selection"):
                for row in rows:
                    row[fname] = translated(row[fname])
        return rows

    def _resolve_labels(self, rows, fname, relation):
        ids = {row[fname] for row in rows if row[fname]}
        if not ids:
            for row in rows:
                row[fname] = False
            return
        rel_table = self.table(relation)
        label_col = self._label_column(rel_table)
        labels = {}
        if label_col:
            query = sql.SQL("SELECT id, {} FROM {} WHERE id = ANY(%s)").format(
                sql.Identifier(label_col), sql.Identifier(rel_table))
            labels = {rid: translated(label) for rid, label in self._fetch(query, [list(ids)])}
        for row in rows:
            rid = row[fname]
            row[fname] = (rid, labels.get(rid) or "#%s" % rid) if rid else False

    def xmlids(self, model, ids):
        if not ids:
            return {}
        rows = self._fetch(
            "SELECT res_id, module, name FROM ir_model_data "
            "WHERE model = %s AND res_id = ANY(%s) ORDER BY id", (model, list(ids)))
        result = {}
        for res_id, module, name in rows:
            result.setdefault(res_id, "%s.%s" % (module, name))
        return result

    def sum_group(self, model, field, groupby=None, domain=None):
        table = self.table(model)
        where, params = self._where(model, domain)
        if not groupby:
            query = sql.SQL("SELECT NULL, SUM({}) FROM {} WHERE {}").format(
                sql.Identifier(field), sql.Identifier(table), where)
            return {None: (self._fetch(query, params)[0][1] or 0.0)}
        query = sql.SQL("SELECT {}, SUM({}) FROM {} WHERE {} GROUP BY 1").format(
            sql.Identifier(groupby), sql.Identifier(field), sql.Identifier(table), where)
        rows = self._fetch(query, params)
        info = self.fields_info(model).get(groupby) or {}
        result = defaultdict(float)
        if info.get("type") == "many2one":
            fake = [{groupby: key} for key, _total in rows]
            self._resolve_labels(fake, groupby, info["relation"])
            for (_key, total), item in zip(rows, fake):
                label = item[groupby][1] if item[groupby] else None
                result[label] += float(total or 0.0)
        else:
            for key, total in rows:
                result[None if key is None else str(key)] += float(total or 0.0)
        return dict(result)
