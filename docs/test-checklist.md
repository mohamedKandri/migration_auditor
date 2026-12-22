# First install: test checklist

Runs only on the local Docker stack (Odoo 16 → Odoo 17, fictional data). No Horizon
server is touched. Approved and run on 2026-12-21 and 2026-12-22.

Each item has an expected result. Mark ✅ / ❌ and add a note when it fails. The "Fix" column
points to the review fix that the item proves.

## 0. Test data (prepared before the tests)

These tests used `scripts/seed_test_data.py` alone, which fills both databases with the same data,
then plants these defects in Odoo 17 only. `docker compose up` now also runs
`scripts/demo_init.py`, which adds 190 contacts and more defects (see the README):

| # | Data in both databases | Planted defect in Odoo 17 |
|---|---|---|
| D1 | 2 companies (A, B); reader user in both | — |
| D2 | 10 contacts, incl. company "Acme" with child "Acme, Jane" | contact "Bob Martin" deleted |
| D3 | Contact named `=1+1` | — |
| D4 | Contact "Claire Dubois" with an email | email emptied |
| D5 | 5 products with French translations, one with code `ABC-1 ` (trailing space) | price of "Desk" changed 100 → 120 |
| D6 | Product "Lamp" active | "Lamp" archived |
| D7 | 3 confirmed sale orders in company A, 2 in company B | — |
| D8 | 3 draft invoices (all named `/`), 4 posted invoices | — |
| D9 | Stock: 5 quants in WH/Stock | "Chair" quantity 10 → 8 |

Expected findings: exactly the planted defects (D2, D4, D5, D6, D9 + the counts and totals
they change), nothing else.

## 1. Stack and install

| # | Step | Expected | Fix | Result |
|---|---|---|---|---|
| 1.1 | `cp .env.example .env`, then `docker compose up -d db odoo16 odoo17` | Both start; 16 on :8016, 17 on :8017; no traceback in `docker compose logs odoo17` | — | ✅ |
| 1.2 | Log in to Odoo 17 as admin | *Migration Auditor* app installed; menus Dashboard, Audits, Findings, Configuration | #15 | ✅ |
| 1.3 | Configuration → Audit Profiles | "Full audit (all areas)" exists with the preset lines | — | ✅ 17 lines |
| 1.4 | Configuration → Field Mapping | Shipped entries are listed | — | ✅ |
| 1.5 | Run the seed script | Data D1–D9 present on both sides | — | ✅ after fixing the seed (chart of accounts, languages, taxes, dates) |

## 2. Old database connections

| # | Step | Expected | Fix | Result |
|---|---|---|---|---|
| 2.1 | XML-RPC source with URL `odoo16:8069` (no `http://`) → Test connection | Red notification "must start with http:// or https://", no traceback | #11 | ✅ |
| 2.2 | Same source, URL `http://odoo16:8069`, reader user → Test connection | "Connected to Odoo 16.0 (N contacts readable)" | — | ✅ |
| 2.3 | Reopen the source | Password field empty, "Credential stored" ticked | — | ✅ |
| 2.4 | Create PostgreSQL role `audit_ro` (SELECT only) on `legacy_v16`; PostgreSQL source → Test | Connected, version 16.0 | — | ✅ |
| 2.5 | Put an invalid `migration_auditor_key` in `odoo17.conf`, restart, start an audit; then revert | Run goes to *Failed* with "encryption key is invalid"; cron keeps working; other runs still processed | #11 | ✅ run failed cleanly; that other runs continue was shown in 6.1 |

## 3. Audit over XML-RPC

| # | Step | Expected | Fix | Result |
|---|---|---|---|---|
| 3.1 | As the demo *auditor*, start "Full audit" | Queued → Running → Done within a few minutes; progress moves | — | ✅ after a fix (note 1) |
| 3.2 | Findings, errors and warnings only | Exactly the planted defects: Bob missing, Claire's email "Value lost", Desk price changed, Lamp archived, Chair quantity and stock total changed | — | ✅ all five found; other differences explained in note 5 |
| 3.3 | Contacts and sale order counts | Counts match, **including company B** (no "more records in the new database") | #3 | ✅ |
| 3.4 | Product `ABC-1 ` | Not reported missing | #10 | ✅ |
| 3.5 | Draft invoices `/` | One info line "not compared: natural key is not unique"; no error or warning on them | #12 | ✅ 3 drafts in one info line |
| 3.6 | Profile line on `res.partner` with strategy "External ID only" | One info line "no external ID"; no flood of "Record missing" | #13 | ✅ after a fix (note 2) |
| 3.7 | Switch the manager user to French, "Run now (wait)" on a copy of the run | Same findings as 3.2; no "Value changed" on translated names | #2 | ✅ 74 = 74 identical findings |
| 3.8 | Start a run, then call "Run now" on it while it is queued | Refused with "already queued or running" | #14 | ✅ |
| 3.9 | "Run now (wait)" on a draft run | Ends on the Dashboard, showing that audit, no "no action registered" error | #15 | ✅ |

## 4. Audit over PostgreSQL

| # | Step | Expected | Fix | Result |
|---|---|---|---|---|
| 4.1 | Same profile, PostgreSQL source | Same findings as 3.2 | #1 | ✅ |
| 4.2 | Inventory: `stock.quant` | Only Chair is flagged; the other quants are **not** "missing" | #1 | ✅ |
| 4.3 | Contact "Acme, Jane" on sale orders | No "Value changed" on `partner_id` | #1 | ✅ |
| 4.4 | Extra line, domain `[('partner_id', '!=', <Acme id>)]` | Old and new counts match | #5 | ✅ also on fields that are really empty |
| 4.5 | Extra line on `stock.quant`, domain `[('location_id.company_id', '=', False)]` | Runs, no SQL error | #6 | ✅ runs (0 = 0 records) |
| 4.6 | Extra line on `product.template`, domain `[('name', 'ilike', 'desk')]` | Runs, no jsonb error, count 1 = 1 | #7 | ✅ 1 = 1 |
| 4.7 | Total rule `amount_total` grouped by `invoice_date` on `account.move` | All months match | #8 | ✅ 3 months |
| 4.8 | Compare `max(write_date)` of a few tables in `legacy_v16` before and after | Unchanged: nothing written to the old database | — | ✅ whole database compared by write counters; only Odoo's login log changed |

## 5. Exports and access rights

| # | Step | Expected | Fix | Result |
|---|---|---|---|---|
| 5.1 | Export XLSX, open in Excel | Contact `=1+1` shows as text, not `2`; no live links | #4 | ✅ checked in the file: no formulas, no links |
| 5.2 | Print the PDF report | Renders with scores per area | — | ✅ after a fix (note 3) |
| 5.3 | As *auditor* | No *Old Databases* menu; cannot see credentials; cannot edit or restart a run started by *manager* | — | ✅ |

## 6. Robustness

| # | Step | Expected | Fix | Result |
|---|---|---|---|---|
| 6.1 | Stop `odoo16` during an XML-RPC run | The models being read go to *Failed* with a clear message; the run ends; the next runs are still processed | #11 | ✅ |
| 6.2 | (Optional) Seed 20,000 quants, audit Inventory | Finishes; no worker timeout in the logs | #9 | ✅ 20,010 quants in 6 s (PostgreSQL mode) |

## Notes: bugs found by these tests, all fixed

1. **A read-only user could not run an audit over XML-RPC.** Odoo 16 only lets the *Access Rights*
   group read `ir.model*`. Models and fields now come from `fields_get`. External IDs still need
   that group: without it, the audit says so and matches by natural key.
2. **An audit could write to the old database.** With no field to compare, an empty field list was
   sent, so Odoo read every field, and computing the signup fields of contacts modifies users. Only
   `id` is requested now. Retested with an admin login: nothing written except Odoo's login log.
3. **The PDF report never printed** (field tags on table cells, then the score format).
4. **Smaller ones:** a total over zero records crashed the model (`pos.order`); records with an empty
   natural key were reported missing; 17 mapping entries for Odoo 17 were missing.
5. **Differences that remain in 3.2 and 4.1 are real**, not false alarms: the generic chart of
   accounts differs between 16 and 17; `account_edi` is only installed in 16; the Chair correction
   adds one stock move. With the read-only user, two warnings also say external IDs are unreadable.

The tests above called the buttons through the API. The screens were then checked in a browser on
2026-12-22, as manager and as auditor. That led to these changes: the Findings menu groups by audit,
long messages wrap instead of being cut, a model whose audit failed is reported as "Audit stopped",
and the company of a started audit can no longer be edited. An open audit page does not refresh by
itself while the audit runs: reload it to see the progress.
