"""The audit checks.

:class:`LineAuditor` audits one model of one run. Model-level checks
(schema, counts, totals, broken references) run once; record-level checks
(missing records, field values, archived state) run batch by batch so that a
large model never blocks a worker for long.

Findings are plain dictionaries; the run model turns them into
``migration.audit.result`` records.
"""
import ast
import logging

from odoo.exceptions import AccessError, MissingError
from odoo.tools import SQL

from . import normalize as norm
from .connectors import SourceError

_logger = logging.getLogger(__name__)

#: At most this many findings are stored per check and model; the rest are
#: only counted, so a badly broken model cannot flood the database.
FINDINGS_CAP = 500

#: Key index of the new database per run line, kept between the batches of
#: one worker process. Indexing on a many2one key reads the whole audited
#: domain, which must not happen again for every batch.
_KEY_INDEX_CACHE = {}
_KEY_INDEX_CACHE_SIZE = 4

#: Marks a natural key shared by several records (cannot be matched).
AMBIGUOUS = -1


def parse_domain(text):
    """Safely parse a domain written as a Python literal."""
    if not text or not text.strip():
        return []
    try:
        domain = ast.literal_eval(text.strip())
    except (ValueError, SyntaxError) as exc:
        raise ValueError("Invalid domain %r: %s" % (text, exc)) from exc
    if not isinstance(domain, list):
        raise ValueError("A domain must be a list: %r" % text)
    return domain


class LineAuditor:
    """Run the checks of one ``migration.audit.run.line``."""

    def __init__(self, env, connector, line, mapping):
        # Read the new database like the connectors read the old one: in
        # en_US and UTC, whatever the language of the user running the audit
        self.env = env(context=dict(env.context, lang="en_US", tz="UTC"))
        self.conn = connector
        self.line = line
        self.mapping = mapping
        self.old_model = line.model_name
        self.new_model = mapping.model
        self.findings = []
        self.checked = 0
        self.counts = {"error": 0, "warning": 0, "info": 0}
        self._stored = {}       # check -> findings stored
        self._stored_before = {}
        self._overflow = {}     # check -> findings not stored
        self._old_fields = None
        self._new_label_cache = {}

    # ------------------------------------------------------------------
    # helpers
    # ------------------------------------------------------------------
    def add(self, check, severity, message, **values):
        self.counts[severity] += 1
        if severity != "info":
            stored = self._stored.get(check, 0)
            if stored >= FINDINGS_CAP:
                self._overflow[check] = self._overflow.get(check, 0) + 1
                return
            self._stored[check] = stored + 1
        finding = {
            "check_type": check,
            "severity": severity,
            "message": message,
            "model_name": self.old_model,
        }
        finding.update(values)
        self.findings.append(finding)

    def load_stored(self, counts):
        """Findings per check that the earlier steps of this line stored."""
        self._stored_before = dict(counts)
        self._stored = dict(counts)

    def reset(self):
        """Forget what a step that failed half-way found and counted."""
        self.findings = []
        self.checked = 0
        self._stored = dict(self._stored_before)
        self.counts = {"error": 0, "warning": 0, "info": 0}
        self._overflow = {}

    def flush_overflow(self):
        for check, count in self._overflow.items():
            self.findings.append({
                "check_type": check, "severity": "info", "model_name": self.old_model,
                "message": "%d more findings of this check were counted but not stored "
                           "(limit %d per model)" % (count, FINDINGS_CAP),
                "overflow_count": count,
            })
        self._overflow = {}

    @property
    def old_fields(self):
        if self._old_fields is None:
            self._old_fields = self.conn.fields_info(self.old_model)
        return self._old_fields

    @property
    def model(self):
        return self.env[self.new_model].with_context(active_test=False, prefetch_fields=False)

    @property
    def new_fields(self):
        return self.model._fields

    def domain(self):
        return parse_domain(self.line.domain)

    def new_domain(self, domain):
        """Rename the fields of a domain written with old names."""
        result = []
        for leaf in domain:
            if isinstance(leaf, (list, tuple)) and len(leaf) == 3:
                head, _sep, tail = leaf[0].partition(".")
                head = self.mapping.new_field(head) or head
                result.append((head + ("." + tail if tail else ""), leaf[1], leaf[2]))
            else:
                result.append(leaf)
        return result

    def new_m2o_labels(self, relation, ids):
        """{id: label} for many2one values of the new database, built the same
        way as the connector builds them for the old database."""
        ids = [i for i in set(ids) if i]
        if not ids:
            return {}
        records = self.env[relation].with_context(active_test=False).browse(ids)
        existing = records.exists()
        labels = {i: "#%s" % i for i in ids}
        if self.conn.m2o_mode == "label":
            # Use the field the old side used (name, complete_name, or a
            # delegated name such as product.product.name), stored or not
            fname = self.conn.label_field(relation)
            if not fname:
                return labels
            if fname not in self.env[relation]._fields:
                fname = None
            for record in existing:
                labels[record.id] = (record[fname] if fname else record.display_name) \
                    or "#%s" % record.id
        else:
            for record in existing:
                labels[record.id] = record.display_name
        return labels

    def read_new(self, records, fnames):
        """{id: {field: normalized value}} for new records."""
        fnames = [f for f in fnames if f in self.new_fields]
        plain = [f for f in fnames if self.new_fields[f].type != "many2one"]
        many2one = [f for f in fnames if self.new_fields[f].type == "many2one"]
        rows = {}
        try:
            data = records.read(plain + many2one, load=None) if fnames else \
                [{"id": rid} for rid in records.ids]
        except (MissingError, AccessError):
            data = []
            for record in records:
                try:
                    data.extend(record.read(plain + many2one, load=None))
                except (MissingError, AccessError):
                    continue
        for fname in many2one:
            relation = self.new_fields[fname].comodel_name
            labels = self.new_m2o_labels(relation, [row[fname] for row in data])
            for row in data:
                row[fname] = (row[fname], labels.get(row[fname])) if row[fname] else False
        for row in data:
            rows[row["id"]] = {
                f: norm.normalize(row.get(f), self.new_fields[f].type) for f in fnames}
        return rows

    # ------------------------------------------------------------------
    # model level
    # ------------------------------------------------------------------
    def run_model_checks(self):
        """Return the number of old records to audit record by record, or
        ``None`` when the model cannot be audited further."""
        line = self.line
        if not self.conn.model_exists(self.old_model):
            self.add("schema", "info",
                     "Model %s does not exist in the old database: skipped" % self.old_model)
            return None
        if self.new_model not in self.env:
            if self.mapping.model_removed:
                self.add("schema", "info", "Model %s was removed upstream (%s)"
                         % (self.old_model, self.mapping.model_removed))
            else:
                self.add("schema", "error",
                         "Model %s exists in the old database but not in the new one "
                         "(module not installed, or model renamed without a mapping entry)"
                         % self.new_model)
            self.checked += 1
            return None
        if self.new_model != self.old_model:
            self.add("schema", "info", "Model renamed: %s -> %s %s" % (
                self.old_model, self.new_model, self.mapping.model_note or ""))

        if line.check_schema:
            self.check_schema()
        old_total = self.check_count(store=line.check_count)
        if line.check_totals:
            self.check_totals()
        if line.check_references:
            self.check_references()
        if not (line.check_missing or line.check_fields or line.check_active):
            return None
        if line.match_strategy in ("xmlid", "xmlid_then_key") and \
                not self.conn.can_read_xmlids():
            self.add("missing", "warning",
                     "External IDs of the old database cannot be read: the source user "
                     "needs the 'Administration / Access Rights' group for that. %s" % (
                         "Records are matched by natural key only."
                         if line.match_strategy == "xmlid_then_key" and line.natural_key
                         else "Records cannot be matched."))
        return old_total

    def check_schema(self):
        self.checked += 1
        for fname, info in sorted(self.old_fields.items()):
            if fname in norm.MAGIC_FIELDS:
                continue
            new_name = self.mapping.new_field(fname)
            note = self.mapping.notes.get(fname) or ""
            if self.mapping.is_mapped(fname):
                if new_name is None:
                    self.add("schema", "info", "Field %s removed upstream. %s" % (fname, note),
                             field_name=fname)
                elif new_name in self.new_fields:
                    self.add("schema", "info", "Field %s renamed to %s. %s"
                             % (fname, new_name, note), field_name=fname,
                             old_value=fname, new_value=new_name)
                else:
                    self.add("schema", "warning",
                             "Mapping renames %s to %s, but %s does not exist in the new "
                             "database" % (fname, new_name, new_name), field_name=fname)
                continue
            if fname not in self.new_fields:
                custom = fname.startswith("x_")
                if info.get("store"):
                    self.add("schema", "error" if custom else "warning",
                             "Field %s (%s) no longer exists: removed or renamed, and no "
                             "mapping entry explains it%s" % (
                                 fname, info.get("string") or "", " (custom field: its data "
                                 "was not migrated)" if custom else ""),
                             field_name=fname, old_value=info.get("type"))
                continue
            new_type = self.new_fields[fname].type
            if info.get("type") and new_type != info["type"]:
                self.add("schema", "info", "Field %s changed type: %s -> %s"
                         % (fname, info["type"], new_type), field_name=fname,
                         old_value=info["type"], new_value=new_type)

    def check_count(self, store=True):
        domain = self.domain()
        old = self.conn.count(self.old_model, domain)
        new = self.model.search_count(self.new_domain(domain))
        if not store:
            return old
        self.checked += 1
        values = {"old_value": str(old), "new_value": str(new)}
        if new < old:
            self.add("count", "error", "%d fewer records in the new database (%d -> %d)"
                     % (old - new, old, new), **values)
        elif new > old:
            self.add("count", "warning", "%d more records in the new database (%d -> %d)"
                     % (new - old, old, new), **values)
        else:
            self.add("count", "info", "Record counts match (%d)" % old, **values)
        return old

    def check_totals(self):
        for rule in self.line.total_rules or []:
            self._check_total(rule)

    def _check_total(self, rule):
        domain = parse_domain(rule["domain"])
        field_new = self.mapping.new_field(rule["sum_field"])
        group_new = self.mapping.new_field(rule["group_by"]) if rule["group_by"] else False
        if not field_new or field_new not in self.new_fields or \
                (group_new and group_new not in self.new_fields):
            self.add("totals", "warning", "Total '%s' skipped: field missing in the new "
                     "database" % rule["name"])
            return
        old = self.conn.sum_group(self.old_model, rule["sum_field"],
                                  rule["group_by"] or None, domain)
        groupby = [group_new] if group_new else []
        rows = self.model.read_group(self.new_domain(domain), [field_new + ":sum"], groupby,
                                     lazy=False)
        new = {}
        if group_new and self.new_fields[group_new].type == "many2one":
            relation = self.new_fields[group_new].comodel_name
            labels = self.new_m2o_labels(relation, [r[group_new][0] for r in rows
                                                    if r[group_new]])
            for row in rows:
                label = labels.get(row[group_new][0]) if row[group_new] else None
                new[label] = new.get(label, 0.0) + (row[field_new] or 0.0)
        else:
            for row in rows:
                key = row.get(group_new) if group_new else None
                key = None if key is False or key is None else str(key)
                new[key] = new.get(key, 0.0) + (row[field_new] or 0.0)

        mismatches = 0
        for label in sorted(set(old) | set(new), key=lambda x: (x is None, str(x))):
            self.checked += 1
            old_v, new_v = round(old.get(label, 0.0), 2), round(new.get(label, 0.0), 2)
            if abs(old_v - new_v) > norm.FLOAT_TOLERANCE:
                mismatches += 1
                self.add("totals", "error", "%s: %s differs (%.2f -> %.2f, delta %+.2f)" % (
                    rule["name"], label or "(all)", old_v, new_v, new_v - old_v),
                    record_key=label or "", field_name=rule["sum_field"],
                    old_value="%.2f" % old_v, new_value="%.2f" % new_v)
        if not mismatches:
            self.add("totals", "info", "%s: all %d group(s) match (total %.2f)" % (
                rule["name"], len(old) or 1, sum(old.values())), field_name=rule["sum_field"])

    def check_references(self):
        """Many2one values pointing to records that do not exist, and lines
        whose required parent is empty (orphans), in the new database."""
        model = self.model
        if model._abstract or not model._auto or model._table_query:
            return
        for fname, field in sorted(model._fields.items()):
            if field.type != "many2one" or not field.store or not field.column_type \
                    or fname in norm.MAGIC_FIELDS:
                continue
            comodel = self.env[field.comodel_name]
            if comodel._abstract or not comodel._auto:
                continue
            self.checked += 1
            self.env.cr.execute(SQL(
                "SELECT t.id, t.%s FROM %s t WHERE t.%s IS NOT NULL AND NOT EXISTS "
                "(SELECT 1 FROM %s r WHERE r.id = t.%s) ORDER BY t.id LIMIT %s",
                SQL.identifier(fname), SQL.identifier(model._table), SQL.identifier(fname),
                SQL.identifier(comodel._table), SQL.identifier(fname), FINDINGS_CAP + 1))
            for res_id, target in self.env.cr.fetchall():
                orphan = field.required
                self.add("references", "error",
                         "%s %s.%s points to %s #%d, which does not exist" % (
                             "Orphan record:" if orphan else "Broken link:",
                             self.new_model, fname, field.comodel_name, target),
                         field_name=fname, new_value="%s,%d" % (field.comodel_name, target),
                         record_key="#%d" % res_id, res_model=self.new_model, res_id=res_id)
            if field.required:
                self.env.cr.execute(SQL(
                    "SELECT id FROM %s WHERE %s IS NULL ORDER BY id LIMIT %s",
                    SQL.identifier(model._table), SQL.identifier(fname), FINDINGS_CAP + 1))
                for (res_id,) in self.env.cr.fetchall():
                    self.add("references", "error",
                             "Orphan record: required field %s.%s is empty"
                             % (self.new_model, fname),
                             field_name=fname, record_key="#%d" % res_id,
                             res_model=self.new_model, res_id=res_id)

    # ------------------------------------------------------------------
    # record level
    # ------------------------------------------------------------------
    def key_fields(self):
        return norm.split_names(self.line.natural_key)

    def compare_fields(self):
        """[(old name, new name, type)] of the fields compared value by value."""
        result = []
        for fname in norm.split_names(self.line.compare_fields):
            info = self.old_fields.get(fname)
            new_name = self.mapping.new_field(fname)
            if not info or not new_name or new_name not in self.new_fields:
                continue
            ftype = self.new_fields[new_name].type
            if ftype in norm.SKIPPED_TYPES:
                continue
            if self.conn.kind == "postgres" and not info.get("store"):
                continue
            result.append((fname, new_name, ftype))
        return result

    def report_skipped_fields(self):
        """Explain, once per line, why some requested fields are not compared."""
        compared = {old for old, _new, _type in self.compare_fields()}
        for fname in norm.split_names(self.line.compare_fields):
            if fname in compared:
                continue
            if fname not in self.old_fields:
                reason = "it does not exist in the old database"
            elif not self.mapping.new_field(fname):
                reason = "it was removed upstream"
            elif self.mapping.new_field(fname) not in self.new_fields:
                reason = "it does not exist in the new database (add a mapping entry " \
                         "if it was renamed)"
            else:
                reason = "its type cannot be compared value by value"
            self.add("fields", "info", "Field %s not compared: %s" % (fname, reason),
                     field_name=fname)

    def run_batch(self, offset, limit):
        """Audit ``limit`` old records starting at ``offset``; return how many
        records were read."""
        line = self.line
        compare = self.compare_fields() if line.check_fields else []
        keys = self.key_fields()
        strategy = line.match_strategy
        has_active = "active" in self.old_fields and "active" in self.new_fields
        old_fnames = set(keys) | {old for old, _new, _t in compare}
        if line.check_active and has_active:
            old_fnames.add("active")
        old_fnames = [f for f in old_fnames if f in self.old_fields]
        old_rows = self.conn.search_read(self.old_model, old_fnames, self.domain(),
                                         offset=offset, limit=limit,
                                         order="id desc" if line.sample_size else "id")
        if not old_rows:
            return 0
        self.checked += len(old_rows)

        matches = self._match(old_rows, strategy, keys)
        self._report_unmatchable(matches)

        new_fnames = [new for _old, new, _t in compare]
        if line.check_active and has_active:
            new_fnames.append("active")
        new_ids = [new_id for new_id, _label in matches.values() if new_id and new_id > 0]
        new_values = self.read_new(self.model.browse(new_ids), new_fnames) if new_ids else {}

        for row in old_rows:
            new_id, label = matches[row["id"]]
            if new_id in (AMBIGUOUS, None):
                continue  # counted by _report_unmatchable
            if not new_id:
                if line.check_missing:
                    self.add("missing", "error", "Record missing in the new database",
                             record_key=label, old_res_id=row["id"], old_value=label)
                continue
            values = new_values.get(new_id)
            if values is None:
                continue
            common = {"record_key": label, "old_res_id": row["id"],
                      "res_model": self.new_model, "res_id": new_id}
            for old_f, new_f, ftype in compare:
                old_type = (self.old_fields.get(old_f) or {}).get("type") or ftype
                old_v = norm.normalize(row.get(old_f), old_type)
                new_v = values.get(new_f)
                if not norm.differs(old_v, new_v, ftype):
                    continue
                vals = dict(common, field_name=new_f, old_value=norm.display(old_v),
                            new_value=norm.display(new_v))
                if old_v is not None and new_v is None and ftype != "boolean":
                    self.add("fields", "error", "Value lost: %s was set and is now empty"
                             % new_f, **vals)
                else:
                    self.add("fields", "warning", "Value changed: %s" % new_f, **vals)
            if line.check_active and has_active:
                old_active, new_active = bool(row.get("active")), values.get("active")
                if old_active != new_active:
                    self.add("active", "warning",
                             "Archived in the new database" if old_active
                             else "Active in the new database but archived in the old one",
                             field_name="active", old_value=norm.display(old_active),
                             new_value=norm.display(new_active), **common)
        return len(old_rows)

    def _old_key(self, row, keys):
        values = []
        for fname in keys:
            ftype = (self.old_fields.get(fname) or {}).get("type")
            values.append(norm.normalize(row.get(fname), ftype))
        if all(v is None or v is False for v in values):
            return None
        return tuple(values)

    def _report_unmatchable(self, matches):
        """One info finding per batch for the records that cannot be matched
        at all, instead of reporting each of them as missing."""
        ambiguous = [label for new_id, label in matches.values() if new_id == AMBIGUOUS]
        unmatched = [label for new_id, label in matches.values() if new_id is None]
        if ambiguous:
            examples = ", ".join(sorted(set(ambiguous))[:5])
            self.add("missing", "info",
                     "%d record(s) not compared: their natural key is not unique "
                     "(e.g. %s). Use a more precise key or narrow the domain."
                     % (len(ambiguous), examples))
        if unmatched:
            reason = ("they have no external ID, and the match strategy is 'External ID only'"
                      if self.line.match_strategy == "xmlid"
                      else "their natural key (%s) is empty" % (self.line.natural_key or "not set"))
            self.add("missing", "info", "%d record(s) not compared: %s (old IDs: %s)" % (
                len(unmatched), reason, ", ".join(unmatched[:5])))

    def _match(self, old_rows, strategy, keys):
        """{old id: (new id, human readable key)}. The new id is ``False``
        when the record is missing, :data:`AMBIGUOUS` when its key is not
        unique and ``None`` when it has nothing to match on (no external ID,
        or an empty natural key)."""
        result = {}
        pending = list(old_rows)
        if strategy in ("xmlid", "xmlid_then_key"):
            xmlids = self.conn.xmlids(self.old_model, [r["id"] for r in old_rows])
            found = self._find_by_xmlid(xmlids.values())
            still = []
            for row in pending:
                xmlid = xmlids.get(row["id"])
                if xmlid and found.get(xmlid):
                    result[row["id"]] = (found[xmlid], xmlid)
                elif xmlid and strategy == "xmlid":
                    result[row["id"]] = (False, xmlid)
                elif strategy == "xmlid_then_key" and keys:
                    still.append(row)
                elif xmlid:
                    result[row["id"]] = (False, xmlid)
                else:
                    result[row["id"]] = (None, "#%s" % row["id"])
            pending = still
        if strategy == "id":
            existing = set(self.model.browse([r["id"] for r in pending]).exists().ids)
            for row in pending:
                result[row["id"]] = (row["id"] if row["id"] in existing else False,
                                     "#%s" % row["id"])
            return result
        if pending:
            old_keys = {row["id"]: self._old_key(row, keys) for row in pending}
            # Raw first-key values too, so that values with surrounding
            # spaces are still found by the exact-match search
            raw_first = {row.get(keys[0]) for row in pending if keys}
            index = self._find_by_key(keys, [k for k in old_keys.values() if k], raw_first)
            seen = {}
            for key in old_keys.values():
                if key:
                    seen[key] = seen.get(key, 0) + 1
            for row in pending:
                key = old_keys[row["id"]]
                label = " / ".join(norm.display(v) for v in key) if key else "#%s" % row["id"]
                if not key:
                    new_id = None  # nothing to match on: not proof of a loss
                elif seen[key] > 1:
                    new_id = AMBIGUOUS  # several old records share this key
                else:
                    new_id = index.get(key, False)
                result[row["id"]] = (new_id, label)
        return result

    def _find_by_xmlid(self, xmlids):
        pairs = {tuple(x.split(".", 1)) for x in xmlids if x and "." in x}
        if not pairs:
            return {}
        rows = self.env["ir.model.data"].sudo().search_read([
            ("model", "=", self.new_model),
            ("module", "in", list({p[0] for p in pairs})),
            ("name", "in", list({p[1] for p in pairs})),
        ], ["module", "name", "res_id"])
        existing = set(self.model.browse([r["res_id"] for r in rows]).exists().ids)
        return {"%s.%s" % (r["module"], r["name"]): r["res_id"] for r in rows
                if (r["module"], r["name"]) in pairs and r["res_id"] in existing}

    def _find_by_key(self, keys, old_keys, raw_first=()):
        """{normalized key tuple: new id, or AMBIGUOUS when several new
        records share the key} for the given old keys."""
        if not old_keys or not keys:
            return {}
        new_keys = [self.mapping.new_field(k) for k in keys]
        if not all(k in self.new_fields for k in new_keys):
            raise SourceError("Natural key %s cannot be used: a key field is missing in the "
                              "new database" % ", ".join(keys))
        first, first_type = new_keys[0], self.new_fields[new_keys[0]].type
        if first_type in ("char", "text", "selection", "integer", "date") and \
                self.new_fields[first].store:
            values = {k[0] for k in old_keys if k[0] is not None}
            values |= {v for v in raw_first if isinstance(v, str) and v}
            domain = [(first, "in", list(values))]
            # The new side is searched for these values only. A key shared by
            # several records can only be seen if all of them are read, so
            # search by value and not by batch-local records.
            return self._build_index(domain, new_keys)
        # Composite labels (e.g. "[CODE] Product") cannot be searched
        # reliably: index every new record within the audited domain, once
        # per line rather than once per batch.
        cache_key = (self.env.cr.dbname, self.line.id, tuple(new_keys), self.line.domain)
        index = _KEY_INDEX_CACHE.get(cache_key)
        if index is None:
            index = self._build_index(self.new_domain(self.domain()), new_keys)
            while len(_KEY_INDEX_CACHE) >= _KEY_INDEX_CACHE_SIZE:
                _KEY_INDEX_CACHE.pop(next(iter(_KEY_INDEX_CACHE)))
            _KEY_INDEX_CACHE[cache_key] = index
        return index

    def _build_index(self, domain, new_keys):
        records = self.model.search(domain, order="id")
        rows = self.read_new(records, new_keys)
        index = {}
        for rid in records.ids:
            values = rows.get(rid)
            if values is None:
                continue
            key = tuple(values.get(k) for k in new_keys)
            index[key] = AMBIGUOUS if key in index else rid
        return index
