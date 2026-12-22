"""One-shot demo setup, run by the ``demo-init`` service of docker-compose.yml.

1. fills the Odoo 16 ("old") and Odoo 17 ("new") databases with the same
   fictional data: seed_test_data.py plus 190 contacts;
2. plants defects in Odoo 17, as a bad migration would;
3. creates the demo users and the read-only accounts of the old database;
4. audits Odoo 16 over XML-RPC, then over PostgreSQL;
5. checks that both audits found every planted defect, and fails otherwise.

Safe to run again: data that already exists is kept, and a new pair of audits
is run. To start from nothing: docker compose down -v
"""
import sys
import time

import psycopg2
from psycopg2 import sql
from seed_test_data import connect, load_env, seed_both

FIRST_NAMES = ["Adam", "Alice", "Amine", "Bruno", "Chloe", "Daniel", "Elena", "Fatima",
               "Hana", "Ines", "Jonas", "Karim", "Laura", "Marc", "Nadia", "Omar", "Paula",
               "Rita", "Samir"]
LAST_NAMES = ["Alami", "Bernard", "Costa", "Durand", "Faure", "Garcia", "Haddad", "Lambert",
              "Moreau", "Rossi"]
CITIES = ["Lyon", "Paris", "Rabat", "Porto", "Lille", "Nantes"]
LOST_CONTACTS = ["Alice Durand", "Karim Rossi", "Nadia Garcia"]  # with Bob Martin: 2 %
BROKEN_CONTACT = "Hugo Blanc"
MISSING_TITLE_ID = 999999
OLD_FIELD, NEW_FIELD = "x_loyalty_code", "x_loyalty_card"
RUN_TIMEOUT = 300  # seconds

# (check, severity, model, record, field): None accepts any value
EXPECTED = [
    ("count", "error", "res.partner", None, None),
    ("missing", "error", "res.partner", "Bob Martin", None),
] + [("missing", "error", "res.partner", name, None) for name in LOST_CONTACTS] + [
    ("fields", "error", "res.partner", "Claire Dubois", "email"),
    ("references", "error", "res.partner", None, "title"),
    ("schema", "error", "res.partner", None, OLD_FIELD),
    ("fields", "warning", "product.template", "DSK-1", "list_price"),
    ("fields", "warning", "product.template", "SHF-1", "list_price"),
    ("active", "warning", "product.template", "LMP-1", None),
    ("totals", "error", "stock.quant", "WH/Stock", "quantity"),
]


def contacts():
    names = ["%s %s" % (first, last) for first in FIRST_NAMES for last in LAST_NAMES]
    return [{"name": name, "email": "%s@example.com" % name.lower().replace(" ", "."),
             "city": CITIES[i % len(CITIES)]} for i, name in enumerate(names)]


def seed_contacts(odoo):
    """True when the contacts were created now, False when they already exist."""
    rows = contacts()
    if odoo.find("res.partner", [("name", "=", rows[0]["name"])]):
        return False
    odoo.call("res.partner", "create", rows)
    print("  %d more contacts in %s" % (len(rows), odoo.db))
    return True


def custom_field(odoo, name):
    """The same custom field, under the name it has in this version."""
    if odoo.find("ir.model.fields", [("model", "=", "res.partner"), ("name", "=", name)]):
        return
    odoo.call("ir.model.fields", "create", {
        "name": name, "field_description": "Loyalty code", "ttype": "char",
        "model_id": odoo.find("ir.model", [("model", "=", "res.partner")])})


def plant_more_defects(new, pg):
    lost = new.call("res.partner", "search", [("name", "in", LOST_CONTACTS)])
    new.call("res.partner", "unlink", lost)
    shelf = new.find("product.template", [("default_code", "=", "SHF-1")])
    new.call("product.template", "write", [shelf], {"list_price": 54.0})
    # A link to a record that does not exist: PostgreSQL normally refuses it,
    # but a migration that loads tables without constraints does not notice
    with pg.cursor() as cr:
        cr.execute("ALTER TABLE res_partner DROP CONSTRAINT IF EXISTS res_partner_title_fkey")
        cr.execute("UPDATE res_partner SET title = %s WHERE name = %s",
                   (MISSING_TITLE_ID, BROKEN_CONTACT))
    print("  more defects planted: %d contacts deleted, Shelf 60 -> 54, broken title of %s, "
          "%s renamed to %s" % (len(lost), BROKEN_CONTACT, OLD_FIELD, NEW_FIELD))


def pg_connect(env, database):
    connection = psycopg2.connect(host=env.get("PGHOST", "db"), dbname=database,
                                  user=env["POSTGRES_USER"], password=env["POSTGRES_PASSWORD"])
    connection.autocommit = True
    return connection


def ensure_readonly_role(env, pg):
    """The PostgreSQL role the auditor reads the old database with."""
    role = sql.Identifier(env["AUDIT_RO_DB_USER"])
    with pg.cursor() as cr:
        cr.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (env["AUDIT_RO_DB_USER"],))
        if not cr.fetchone():
            cr.execute(sql.SQL("CREATE ROLE {} LOGIN").format(role))
        cr.execute(sql.SQL("ALTER ROLE {} PASSWORD {}").format(
            role, sql.Literal(env["AUDIT_RO_DB_PASSWORD"])))
        cr.execute(sql.SQL("GRANT USAGE ON SCHEMA public TO {}").format(role))
        cr.execute(sql.SQL("GRANT SELECT ON ALL TABLES IN SCHEMA public TO {}").format(role))


def ensure_sources(env, new):
    sources = [
        {"name": "Old v16 (XML-RPC)", "connection_type": "xmlrpc",
         "url": env["ODOO16_URL"], "login": env["ODOO16_READER_LOGIN"],
         "secret": env["ODOO16_READER_PASSWORD"]},
        {"name": "Old v16 (PostgreSQL)", "connection_type": "postgres",
         "pg_host": env.get("PGHOST", "db"), "login": env["AUDIT_RO_DB_USER"],
         "secret": env["AUDIT_RO_DB_PASSWORD"]},
    ]
    ids = []
    for values in sources:
        values["database"] = env["ODOO16_DB"]
        source = new.find("migration.audit.source", [("name", "=", values["name"])])
        if source:
            new.call("migration.audit.source", "write", [source], values)
        else:
            source = new.call("migration.audit.source", "create", values)
        ids.append(source)
    return ids


def audit(new, profile, source):
    run = new.call("migration.audit.run", "create",
                   {"profile_id": profile, "source_id": source})
    new.call("migration.audit.run", "action_start", [run])
    deadline = time.monotonic() + RUN_TIMEOUT
    while True:
        data = new.call("migration.audit.run", "read", [run], fields=[
            "name", "state", "source_id", "error_count", "warning_count", "score", "log"])[0]
        if data["state"] not in ("queued", "running"):
            break
        if time.monotonic() > deadline:
            sys.exit("The audit did not finish in %d s" % RUN_TIMEOUT)
        time.sleep(2)
    if data["state"] != "done":
        sys.exit("The audit ended as %s:\n%s" % (data["state"], data["log"]))
    print("  %s: %d errors, %d warnings, score %.1f %%" % (
        data["source_id"][1], data["error_count"], data["warning_count"], data["score"]))
    return run


def missed_defects(new, run):
    found = new.call("migration.audit.result", "search_read", [("run_id", "=", run)], fields=[
        "check_type", "severity", "model_name", "record_key", "field_name"])
    keys = ("check_type", "severity", "model_name", "record_key", "field_name")
    return [expected for expected in EXPECTED if not any(
        all(value is None or row[key] == value for key, value in zip(keys, expected))
        for row in found)]


def main():
    env = load_env()
    print("Waiting for both Odoo servers (the first start takes a few minutes)…", flush=True)
    old, new = connect(env)
    seed_both(env, old, new)

    custom_field(old, OLD_FIELD)
    custom_field(new, NEW_FIELD)
    seed_contacts(old)
    with_new_contacts = seed_contacts(new)
    old_pg, new_pg = pg_connect(env, env["ODOO16_DB"]), pg_connect(env, env["ODOO17_DB"])
    if with_new_contacts:
        plant_more_defects(new, new_pg)
    ensure_readonly_role(env, old_pg)
    sources = ensure_sources(env, new)

    profile = new.find("migration.audit.profile", [])
    print("Auditing…", flush=True)
    missed = []
    for source in sources:
        missed += missed_defects(new, audit(new, profile, source))
    if missed:
        sys.exit("Planted defects that were NOT found:\n  %s" % "\n  ".join(map(str, missed)))
    print("Every planted defect was found by both audits.")

    for odoo in (old, new):
        odoo.call("res.users", "write", [odoo.uid], {"password": env["ODOO_ADMIN_PASSWORD"]})
    print("\nReady: http://localhost:%s, log in as %s (password in .env)" % (
        env.get("ODOO17_PORT", "8017"), env["DEMO_MANAGER_LOGIN"]))


if __name__ == "__main__":
    main()
