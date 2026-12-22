"""Resolve renamed / removed models and fields between two Odoo versions.

A mapping entry describes one change made in one version, for example
``stock.move.quantity_done`` became ``quantity`` in 17.0. For an audit from
13 to 17, all the entries of versions 14 to 17 are applied in order, so a
field renamed twice ends up with its latest name.
"""
import json

CHANGE_TYPES = ("field_renamed", "field_removed", "model_renamed", "model_removed")


class MappingResult:
    """Where the fields of one old model live in the new database."""

    def __init__(self, model):
        self.old_model = model
        self.model = model          # model name in the new database
        self.model_removed = None   # note, when the model was dropped
        self.fields = {}            # old field -> new field (None = removed)
        self.notes = {}             # old field -> note
        self.model_note = None

    def new_field(self, field):
        """Name of ``field`` in the new database (None when removed)."""
        return self.fields.get(field, field)

    def is_mapped(self, field):
        return field in self.fields

    def old_field(self, new_field):
        for old, new in self.fields.items():
            if new == new_field:
                return old
        return new_field


def applicable(entries, source_major, target_major):
    """Entries whose version lies in (source, target], oldest first."""
    selected = [e for e in entries if source_major < int(e["version"]) <= target_major]
    return sorted(selected, key=lambda e: (int(e["version"]), e.get("sequence", 10)))


def resolve(entries, model, source_major, target_major):
    """Apply the mapping entries to ``model`` and return a :class:`MappingResult`."""
    result = MappingResult(model)
    for entry in applicable(entries, source_major, target_major):
        if entry["model"] != result.model:
            continue
        change = entry["change_type"]
        note = entry.get("note") or ""
        if change == "model_renamed":
            result.model = entry["new_model"]
            result.model_note = note
        elif change == "model_removed":
            result.model_removed = note or "removed"
        elif change in ("field_renamed", "field_removed"):
            new_name = entry.get("new_field") if change == "field_renamed" else None
            original = next((old for old, cur in result.fields.items()
                             if cur == entry["field"]), entry["field"])
            result.fields[original] = new_name
            result.notes[original] = note
    return result


def load_json(content):
    """Parse a mapping file and return a list of validated entries.

    Expected format::

        {"mappings": [{"version": "17.0", "model": "stock.move",
                       "change_type": "field_renamed", "field": "quantity_done",
                       "new_field": "quantity", "note": "..."}]}
    """
    data = json.loads(content)
    rows = data.get("mappings") if isinstance(data, dict) else data
    if not isinstance(rows, list):
        raise ValueError("The mapping file must contain a list under 'mappings'")
    entries = []
    for index, row in enumerate(rows, start=1):
        if not isinstance(row, dict):
            raise ValueError("Entry %d: expected an object, got %r" % (index, row))
        change = row.get("change_type")
        if change not in CHANGE_TYPES:
            raise ValueError("Entry %d: unknown change_type %r" % (index, change))
        if not row.get("model") or not str(row.get("version", "")).split(".")[0].isdigit():
            raise ValueError("Entry %d: 'model' and a numeric 'version' are required" % index)
        if change.startswith("field") and not row.get("field"):
            raise ValueError("Entry %d: 'field' is required" % index)
        if change == "field_renamed" and not row.get("new_field"):
            raise ValueError("Entry %d: 'new_field' is required for a rename" % index)
        if change == "model_renamed" and not row.get("new_model"):
            raise ValueError("Entry %d: 'new_model' is required for a model rename" % index)
        entries.append({
            "version": str(row["version"]).split(".", maxsplit=1)[0],
            "model": row["model"],
            "change_type": change,
            "field": row.get("field") or False,
            "new_field": row.get("new_field") or False,
            "new_model": row.get("new_model") or False,
            "note": row.get("note") or False,
        })
    return entries
