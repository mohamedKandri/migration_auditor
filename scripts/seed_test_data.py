"""Seed the local test stack (docs/test-checklist.md, section 0).

Fills the Odoo 16 ("old") and Odoo 17 ("new") databases with the same
fictional data, then plants the defects D2, D4, D5, D6 and D9 in Odoo 17 only.
Also creates the test users. Safe to run twice: a database that already holds
the data is skipped.

    python scripts/seed_test_data.py            # reads .env next to docker-compose.yml

Only for the local Docker stack: it talks to localhost and fictional data.
"""
import http.client
import os
import sys
import time
import xmlrpc.client

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MARKER = "Claire Dubois"


def load_env():
    """Settings of .env, or of the environment inside the demo-init container."""
    env = dict(os.environ)
    path = os.path.join(ROOT, ".env")
    if not os.path.exists(path):
        return env
    with open(path, encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                key, value = line.split("=", 1)
                env[key.strip()] = value.strip()
    return env


class Odoo:
    def __init__(self, url, db, passwords, login="admin"):
        self.url, self.db = url, db
        common = xmlrpc.client.ServerProxy("%s/xmlrpc/2/common" % url, allow_none=True)
        for _attempt in range(180):  # the first start installs every app
            self.uid = self._login(common, login, passwords)
            if self.uid:
                break
            time.sleep(5)
        else:
            sys.exit("Cannot log in to %s (%s)" % (url, db))
        self.version = common.version()["server_version"]
        self.obj = xmlrpc.client.ServerProxy("%s/xmlrpc/2/object" % url, allow_none=True)
        # The admin user may be in French: always write the data in English
        self.context = {"lang": "en_US"}

    def _login(self, common, login, passwords):
        for password in passwords:
            try:
                uid = common.authenticate(self.db, login, password, {})
            except (OSError, xmlrpc.client.Error, http.client.HTTPException):
                return False
            if uid:
                self.password = password
                return uid
        return False

    def call(self, model, method, *args, **kwargs):
        context = dict(self.context)
        context.update(kwargs.pop("context", None) or {})
        kwargs["context"] = context
        try:
            return self.obj.execute_kw(self.db, self.uid, self.password, model, method,
                                       list(args), kwargs)
        except xmlrpc.client.Fault as exc:
            if "cannot marshal None" in exc.faultString:
                return None  # the method worked but returned None
            raise

    def ref(self, xmlid):
        module, name = xmlid.split(".")
        rows = self.call("ir.model.data", "search_read",
                         [("module", "=", module), ("name", "=", name)], fields=["res_id"])
        return rows[0]["res_id"] if rows else False

    def find(self, model, domain):
        ids = self.call(model, "search", domain, limit=1,
                        context=dict(self.context, active_test=False))
        return ids[0] if ids else False


CONTACTS = [
    {"name": "Acme", "is_company": True, "email": "info@acme.example", "city": "Lyon"},
    {"name": "Bob Martin", "email": "bob@example.com", "city": "Paris"},
    {"name": MARKER, "email": "claire@example.com", "city": "Nantes"},
    {"name": "=1+1", "city": "Lille"},
    {"name": "David Petit", "email": "david@example.com", "city": "Lyon"},
    {"name": "Emma Roux", "email": "emma@example.com", "city": "Nice"},
    {"name": "Farid Benali", "email": "farid@example.com", "city": "Rabat"},
    {"name": "Gina Costa", "email": "gina@example.com", "city": "Porto"},
    {"name": "Hugo Blanc", "email": "hugo@example.com", "city": "Lille"},
]
PRODUCTS = [  # name, French name, code, price, stock
    ("Desk", "Bureau", "DSK-1", 100.0, 5),
    ("Chair", "Chaise", "CHR-1", 40.0, 10),
    ("Lamp", "Lampe", "LMP-1", 25.0, 7),
    ("Shelf", "Etagere", "SHF-1", 60.0, 3),
    ("Cable", "Cable", "ABC-1 ", 5.0, 50),   # trailing space on purpose (check 3.4)
]


def seed(odoo):
    if odoo.find("res.partner", [("name", "=", MARKER)]):
        print("  %s already seeded: skipped" % odoo.db)
        return False
    # With only French active, Odoo writes French text into the English slot
    # too; activate English first so that names really differ per language
    # (check 3.7)
    en_us = odoo.call("res.lang", "search", [("code", "=", "en_US")],
                      context={"active_test": False})
    odoo.call("res.lang", "write", en_us, {"active": True})
    company_a = odoo.ref("base.main_company")
    company_b = odoo.find("res.company", [("name", "=", "Company B")]) or \
        odoo.call("res.company", "create", {"name": "Company B"})
    odoo.call("res.users", "write", [odoo.uid], {
        "company_ids": [(4, company_a), (4, company_b)]})
    print("  companies: A=%s, B=%s" % (company_a, company_b))

    partners = {}
    for vals in CONTACTS:
        partners[vals["name"]] = odoo.call("res.partner", "create", vals)
    partners["Jane"] = odoo.call("res.partner", "create", {
        "name": "Jane", "parent_id": partners["Acme"], "email": "jane@acme.example"})
    print("  %d contacts" % len(partners))

    products = {}
    for name, fr_name, code, price, _qty in PRODUCTS:
        tmpl = odoo.call("product.template", "create", {
            "name": name, "default_code": code, "list_price": price,
            "detailed_type": "product",
            # No default taxes: Odoo 17's chart adds some, Odoo 16's does not
            "taxes_id": [(6, 0, [])], "supplier_taxes_id": [(6, 0, [])]})
        odoo.call("product.template", "write", [tmpl], {"name": fr_name},
                  context={"lang": "fr_FR"})
        variant = odoo.call("product.product", "search", [("product_tmpl_id", "=", tmpl)])[0]
        products[name] = variant
    print("  %d products" % len(products))

    # Stock in WH/Stock of company A
    stock = odoo.call("stock.warehouse", "search_read", [("company_id", "=", company_a)],
                      fields=["lot_stock_id"], limit=1)[0]["lot_stock_id"][0]
    for name, _fr, _code, _price, qty in PRODUCTS:
        set_quant(odoo, products[name], stock, qty)
    print("  stock set in location %s" % stock)

    # Sale orders: 3 in company A, 2 in company B, all confirmed
    orders = [(company_a, "Acme", "Desk", 2), (company_a, "David Petit", "Chair", 4),
              (company_a, "Jane", "Lamp", 1), (company_b, "Emma Roux", "Shelf", 2),
              (company_b, "Gina Costa", "Desk", 1)]
    for company, partner, product, qty in orders:
        ctx = {"allowed_company_ids": [company, company_a, company_b]}
        order = odoo.call("sale.order", "create", {
            "partner_id": partners[partner], "company_id": company,
            "date_order": "2026-11-15 10:00:00",
            "order_line": [(0, 0, {"product_id": products[product],
                                   "product_uom_qty": qty})]}, context=ctx)
        odoo.call("sale.order", "action_confirm", [order], context=ctx)
    print("  %d confirmed sale orders" % len(orders))

    ensure_chart(odoo, company_a)

    # Invoices: 4 posted (three months), 3 drafts named "/"
    invoices = [("Acme", "Desk", "2026-10-05", True), ("David Petit", "Chair", "2026-11-10", True),
                ("Emma Roux", "Lamp", "2026-11-20", True), ("Jane", "Shelf", "2026-12-01", True),
                ("Hugo Blanc", "Desk", "2026-12-02", False),
                ("Farid Benali", "Chair", "2026-12-03", False),
                ("Gina Costa", "Lamp", "2026-12-04", False)]
    for partner, product, date, post in invoices:
        move = odoo.call("account.move", "create", {
            "move_type": "out_invoice", "partner_id": partners[partner],
            "invoice_date": date,
            "invoice_line_ids": [(0, 0, {"product_id": products[product], "quantity": 1,
                                         "price_unit": 100.0, "tax_ids": [(6, 0, [])]})]})
        if post:
            odoo.call("account.move", "action_post", [move])
    print("  %d invoices (4 posted, 3 drafts)" % len(invoices))
    return {"partners": partners, "products": products, "stock": stock,
            "companies": (company_a, company_b)}


def ensure_chart(odoo, company):
    """Odoo 16 without a country installs no chart of accounts, so there is no
    sales journal to invoice with: load the generic chart."""
    if odoo.call("account.journal", "search_count", [("type", "=", "sale"),
                                                     ("company_id", "=", company)]):
        return
    if not odoo.version.startswith("16"):
        sys.exit("No sales journal in %s and no automatic fix for Odoo %s"
                 % (odoo.db, odoo.version))
    module = odoo.call("ir.module.module", "search", [("name", "=", "l10n_generic_coa")])
    if odoo.call("ir.module.module", "read", module, fields=["state"])[0]["state"] != "installed":
        odoo.call("ir.module.module", "button_immediate_install", module)
    template = odoo.ref("l10n_generic_coa.configurable_chart_template")
    odoo.call("account.chart.template", "try_loading", [template],
              context={"allowed_company_ids": [company]})
    print("  generic chart of accounts loaded")


def set_quant(odoo, product, location, qty):
    ctx = dict(odoo.context, inventory_mode=True)
    quant = odoo.call("stock.quant", "search", [("product_id", "=", product),
                                                ("location_id", "=", location)], context=ctx)
    if quant:
        odoo.call("stock.quant", "write", quant, {"inventory_quantity": qty}, context=ctx)
    else:
        quant = [odoo.call("stock.quant", "create", {
            "product_id": product, "location_id": location, "inventory_quantity": qty},
            context=ctx)]
    odoo.call("stock.quant", "action_apply_inventory", quant, context=ctx)


def align(odoo):
    """Give both databases the values Odoo filled in on its own: confirming an
    order stamps the current time, and only Odoo 17 sets a company country."""
    for order in odoo.call("sale.order", "search_read", [], fields=["picking_ids"],
                           context={"allowed_company_ids": odoo.call("res.company", "search", [])}):
        odoo.call("sale.order", "write", [order["id"]], {"date_order": "2026-11-15 10:00:00"})
        if order["picking_ids"]:
            odoo.call("stock.picking", "write", order["picking_ids"],
                      {"scheduled_date": "2026-11-16 10:00:00"})
    odoo.call("res.company", "write", [odoo.ref("base.main_company")],
              {"country_id": odoo.ref("base.us")})


def plant_defects(odoo, data):
    p, prod = data["partners"], data["products"]
    odoo.call("res.partner", "unlink", [p["Bob Martin"]])                       # D2
    odoo.call("res.partner", "write", [p[MARKER]], {"email": False})            # D4
    desk_tmpl = odoo.call("product.product", "read", [prod["Desk"]],
                          fields=["product_tmpl_id"])[0]["product_tmpl_id"][0]
    odoo.call("product.template", "write", [desk_tmpl], {"list_price": 120.0})  # D5
    lamp_tmpl = odoo.call("product.product", "read", [prod["Lamp"]],
                          fields=["product_tmpl_id"])[0]["product_tmpl_id"][0]
    odoo.call("product.template", "write", [lamp_tmpl], {"active": False})      # D6
    set_quant(odoo, prod["Chair"], data["stock"], 8)                            # D9
    print("  defects planted: Bob deleted, Claire email emptied, Desk 100 -> 120, "
          "Lamp archived, Chair 10 -> 8")


def ensure_user(odoo, login, password, groups, companies, name):
    user = odoo.find("res.users", [("login", "=", login)])
    vals = {"name": name, "login": login, "password": password,
            "groups_id": [(4, g) for g in groups if g],
            "company_ids": [(6, 0, list(companies))], "company_id": companies[0]}
    if user:
        odoo.call("res.users", "write", [user], vals)
    else:
        user = odoo.call("res.users", "create", vals)
    return user


def connect(env):
    """The old and the new Odoo. "admin" is the password of a new database;
    demo_init.py replaces it by ODOO_ADMIN_PASSWORD."""
    passwords = ["admin", env["ODOO_ADMIN_PASSWORD"]]
    return (
        Odoo(env.get("ODOO16_URL") or "http://localhost:%s" % env.get("ODOO16_PORT", "8016"),
             env["ODOO16_DB"], passwords),
        Odoo(env.get("ODOO17_URL") or "http://localhost:%s" % env.get("ODOO17_PORT", "8017"),
             env["ODOO17_DB"], passwords))


def seed_both(env, old, new):
    print("Old: Odoo %s / %s" % (old.version, old.db))
    old_data = seed(old)
    print("New: Odoo %s / %s" % (new.version, new.db))
    new_data = seed(new)
    if new_data:
        plant_defects(new, new_data)
    align(old)
    align(new)

    companies = old.call("res.company", "search", [])
    reader_groups = [old.ref(x) for x in (
        "base.group_user", "sales_team.group_sale_salesman_all_leads",
        "purchase.group_purchase_user", "stock.group_stock_user",
        "account.group_account_readonly", "point_of_sale.group_pos_user")]
    ensure_user(old, env["ODOO16_READER_LOGIN"], env["ODOO16_READER_PASSWORD"], reader_groups,
                [old.ref("base.main_company")] + [c for c in companies
                                                  if c != old.ref("base.main_company")],
                "Migration reader")
    new_companies = [new.ref("base.main_company")] + [
        c for c in new.call("res.company", "search", []) if c != new.ref("base.main_company")]
    ensure_user(new, env["DEMO_AUDITOR_LOGIN"], env["DEMO_AUDITOR_PASSWORD"],
                [new.ref("base.group_user"), new.ref("migration_auditor.group_auditor")],
                new_companies, "Demo auditor")
    ensure_user(new, env["DEMO_MANAGER_LOGIN"], env["DEMO_MANAGER_PASSWORD"],
                [new.ref("base.group_user"), new.ref("migration_auditor.group_manager")],
                new_companies, "Demo manager")
    print("Users ready: %s (Odoo 16), %s and %s (Odoo 17)" % (
        env["ODOO16_READER_LOGIN"], env["DEMO_AUDITOR_LOGIN"], env["DEMO_MANAGER_LOGIN"]))
    if old_data is False and new_data is False:
        print("Nothing seeded: both databases already hold the test data.")


def main():
    env = load_env()
    seed_both(env, *connect(env))


if __name__ == "__main__":
    main()
