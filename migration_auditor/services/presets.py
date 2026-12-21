"""Ready-made audit lines per functional area.

Each line names an old model, how its records are matched in the new
database, which fields are compared and which totals must match. Models that
are not installed in one of the databases are reported and skipped, so a
preset never fails because an app is missing.
"""

AREAS = [
    ("contacts", "Contacts"),
    ("products", "Products"),
    ("sales", "Sales"),
    ("purchases", "Purchases"),
    ("inventory", "Inventory"),
    ("accounting", "Accounting"),
    ("pos", "Point of Sale"),
    ("other", "Other"),
]

ALL_CHECKS = {
    "check_count": True, "check_schema": True, "check_missing": True,
    "check_fields": True, "check_totals": True, "check_references": True,
    "check_active": True,
}
STRUCTURE_ONLY = dict(ALL_CHECKS, check_missing=False, check_fields=False,
                      check_active=False)

INVOICE_TYPES = ["out_invoice", "out_refund", "in_invoice", "in_refund"]

PRESETS = {
    "contacts": [dict(
        ALL_CHECKS, model_name="res.partner", area="contacts",
        domain="[('partner_share', '=', True)]",
        match_strategy="xmlid_then_key", natural_key="name",
        compare_fields="name, email, phone, city, zip, country_id, vat",
    )],
    "products": [
        dict(ALL_CHECKS, model_name="product.template", area="products",
             match_strategy="key", natural_key="default_code",
             compare_fields="name, default_code, list_price, categ_id, sale_ok, "
                            "purchase_ok, detailed_type, barcode"),
        dict(STRUCTURE_ONLY, model_name="product.category", area="products",
             match_strategy="key", natural_key="complete_name", check_missing=True,
             compare_fields="name"),
    ],
    "sales": [
        dict(ALL_CHECKS, model_name="sale.order", area="sales",
             match_strategy="key", natural_key="name",
             compare_fields="partner_id, date_order, state, amount_untaxed, amount_total",
             totals=[("amount_total", "partner_id", "[('state', '=', 'sale')]",
                      "Confirmed sales per customer")]),
        dict(STRUCTURE_ONLY, model_name="sale.order.line", area="sales",
             totals=[("price_subtotal", False, "[]", "Sum of sale line subtotals")]),
    ],
    "purchases": [
        dict(ALL_CHECKS, model_name="purchase.order", area="purchases",
             match_strategy="key", natural_key="name",
             compare_fields="partner_id, date_order, state, amount_total",
             totals=[("amount_total", "partner_id", "[('state', 'in', ['purchase', 'done'])]",
                      "Confirmed purchases per vendor")]),
        dict(STRUCTURE_ONLY, model_name="purchase.order.line", area="purchases"),
    ],
    "inventory": [
        dict(ALL_CHECKS, model_name="stock.quant", area="inventory",
             domain="[('location_id.usage', '=', 'internal')]",
             match_strategy="key", natural_key="product_id, location_id",
             compare_fields="quantity", check_active=False,
             totals=[("quantity", "location_id", "[('location_id.usage', '=', 'internal')]",
                      "Stock quantity per location")]),
        dict(ALL_CHECKS, model_name="stock.location", area="inventory",
             match_strategy="xmlid_then_key", natural_key="complete_name",
             compare_fields="name, usage, location_id"),
        dict(STRUCTURE_ONLY, model_name="stock.move", area="inventory"),
        dict(STRUCTURE_ONLY, model_name="stock.move.line", area="inventory"),
        dict(ALL_CHECKS, model_name="stock.picking", area="inventory",
             match_strategy="key", natural_key="name",
             compare_fields="partner_id, state, origin, scheduled_date"),
    ],
    "accounting": [
        dict(ALL_CHECKS, model_name="account.move", area="accounting",
             domain="[('move_type', 'in', %r)]" % INVOICE_TYPES,
             match_strategy="key", natural_key="name",
             compare_fields="partner_id, invoice_date, state, payment_state, "
                            "amount_untaxed, amount_total, amount_residual",
             totals=[
                 ("amount_total", "partner_id",
                  "[('move_type', '=', 'out_invoice'), ('state', '=', 'posted')]",
                  "Invoiced amount per customer"),
                 ("amount_residual", "partner_id",
                  "[('move_type', 'in', %r), ('state', '=', 'posted')]" % INVOICE_TYPES,
                  "Open balance per partner"),
             ]),
        dict(STRUCTURE_ONLY, model_name="account.move.line", area="accounting",
             totals=[("balance", False, "[('parent_state', '=', 'posted')]",
                      "Posted journal items balance (must be 0)")]),
        dict(ALL_CHECKS, model_name="account.account", area="accounting",
             match_strategy="key", natural_key="code",
             compare_fields="name, account_type, reconcile"),
    ],
    "pos": [
        dict(ALL_CHECKS, model_name="pos.order", area="pos",
             match_strategy="key", natural_key="pos_reference",
             compare_fields="partner_id, date_order, state, amount_total",
             totals=[("amount_total", False, "[]", "Total of POS orders")]),
        dict(STRUCTURE_ONLY, model_name="pos.order.line", area="pos"),
    ],
}
