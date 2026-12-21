"""Turn raw field values (from XML-RPC, SQL or the ORM) into comparable ones."""
from .connectors import translated

FLOAT_TYPES = frozenset({"float", "monetary"})
#: Field types that are never compared value by value
SKIPPED_TYPES = frozenset({
    "one2many", "many2many", "binary", "html", "properties",
    "properties_definition", "json", "reference", "many2one_reference",
})
#: Technical fields that exist on every model and are not worth comparing
MAGIC_FIELDS = frozenset({
    "id", "create_uid", "create_date", "write_uid", "write_date",
    "display_name", "__last_update",
})

FLOAT_TOLERANCE = 0.005


def normalize(value, ftype):
    """Return a hashable, comparable value; ``None`` means "empty"."""
    if ftype == "boolean":
        return bool(value)
    if value is False or value is None or value == "":
        return None
    if ftype == "many2one":
        if isinstance(value, (list, tuple)):
            return (str(value[1]).strip() if value[1] else "#%s" % value[0]) or None
        return "#%s" % value
    if ftype in FLOAT_TYPES:
        return round(float(value), 2)
    if ftype == "integer":
        return int(value)
    if ftype == "datetime":
        return str(value)[:19]
    if ftype == "date":
        return str(value)[:10]
    value = translated(value)
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def differs(old, new, ftype):
    if ftype in FLOAT_TYPES and old is not None and new is not None:
        return abs(old - new) > FLOAT_TOLERANCE
    return old != new


def display(value):
    """Text shown in reports for a normalized value."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "Yes" if value else "No"
    if isinstance(value, float):
        return "%.2f" % value
    return str(value)


def split_names(text):
    """'name, company_id' -> ['name', 'company_id']"""
    return [part.strip() for part in (text or "").replace(";", ",").split(",") if part.strip()]
