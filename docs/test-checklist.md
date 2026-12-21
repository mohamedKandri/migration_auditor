# First install: test checklist (draft, to approve)

Runs only on the local Docker stack (Odoo 16 → Odoo 17, fictional data). No Horizon
server is touched. Nothing here starts until this list is approved.

Each item has an expected result. Mark ✅ / ❌ and add a note when it fails. The "Fix" column
points to the review fix that the item proves.

## 0. Test data (prepared before the tests)

`scripts/demo_init.py` does not exist yet, so the `demo-init` service is left out and a small
seed script (XML-RPC, to be written once this list is approved) fills both databases with the
same data, then plants these defects in Odoo 17 only:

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
| 1.1 | `cp .env.example .env`, then `docker compose up -d db odoo16 odoo17` | Both start; 16 on :8016, 17 on :8017; no traceback in `docker compose logs odoo17` | — | |
| 1.2 | Log in to Odoo 17 as admin | *Migration Auditor* app installed; menus Audits, Findings, Configuration; **no** Dashboard menu | #15 | |
| 1.3 | Configuration → Audit Profiles | "Full audit (all areas)" exists with the preset lines | — | |
| 1.4 | Configuration → Field Mapping | Shipped entries are listed | — | |
| 1.5 | Run the seed script | Data D1–D9 present on both sides | — | |

## 2. Old database connections

| # | Step | Expected | Fix | Result |
|---|---|---|---|---|
| 2.1 | XML-RPC source with URL `odoo16:8069` (no `http://`) → Test connection | Red notification "must start with http:// or https://", no traceback | #11 | |
| 2.2 | Same source, URL `http://odoo16:8069`, reader user → Test connection | "Connected to Odoo 16.0 (N contacts readable)" | — | |
| 2.3 | Reopen the source | Password field empty, "Credential stored" ticked | — | |
| 2.4 | Create PostgreSQL role `audit_ro` (SELECT only) on `legacy_v16`; PostgreSQL source → Test | Connected, version 16.0 | — | |
| 2.5 | Put an invalid `migration_auditor_key` in `odoo17.conf`, restart, start an audit; then revert | Run goes to *Failed* with "encryption key is invalid"; cron keeps working; other runs still processed | #11 | |

## 3. Audit over XML-RPC

| # | Step | Expected | Fix | Result |
|---|---|---|---|---|
| 3.1 | As the demo *auditor*, start "Full audit" | Queued → Running → Done within a few minutes; progress moves | — | |
| 3.2 | Findings, errors and warnings only | Exactly the planted defects: Bob missing, Claire's email "Value lost", Desk price changed, Lamp archived, Chair quantity and stock total changed | — | |
| 3.3 | Contacts and sale order counts | Counts match, **including company B** (no "more records in the new database") | #3 | |
| 3.4 | Product `ABC-1 ` | Not reported missing | #10 | |
| 3.5 | Draft invoices `/` | One info line "not compared: natural key is not unique"; no error or warning on them | #12 | |
| 3.6 | Profile line on `res.partner` with strategy "External ID only" | One info line "no external ID"; no flood of "Record missing" | #13 | |
| 3.7 | Switch the manager user to French, "Run now (wait)" on a copy of the run | Same findings as 3.2; no "Value changed" on translated names | #2 | |
| 3.8 | Start a run, then call "Run now" on it while it is queued | Refused with "already queued or running" | #14 | |
| 3.9 | "Run now (wait)" on a draft run | Ends on the Findings list, no "no action registered" error | #15 | |

## 4. Audit over PostgreSQL

| # | Step | Expected | Fix | Result |
|---|---|---|---|---|
| 4.1 | Same profile, PostgreSQL source | Same findings as 3.2 | #1 | |
| 4.2 | Inventory: `stock.quant` | Only Chair is flagged; the other quants are **not** "missing" | #1 | |
| 4.3 | Contact "Acme, Jane" on sale orders | No "Value changed" on `partner_id` | #1 | |
| 4.4 | Extra line, domain `[('partner_id', '!=', <Acme id>)]` | Old and new counts match | #5 | |
| 4.5 | Extra line on `stock.quant`, domain `[('location_id.company_id', '=', False)]` | Runs, no SQL error | #6 | |
| 4.6 | Extra line on `product.template`, domain `[('name', 'ilike', 'desk')]` | Runs, no jsonb error, count 1 = 1 | #7 | |
| 4.7 | Total rule `amount_total` grouped by `invoice_date` on `account.move` | All months match | #8 | |
| 4.8 | Compare `max(write_date)` of a few tables in `legacy_v16` before and after | Unchanged: nothing written to the old database | — | |

## 5. Exports and access rights

| # | Step | Expected | Fix | Result |
|---|---|---|---|---|
| 5.1 | Export XLSX, open in Excel | Contact `=1+1` shows as text, not `2`; no live links | #4 | |
| 5.2 | Print the PDF report | Renders with scores per area | — | |
| 5.3 | As *auditor* | No *Old Databases* menu; cannot see credentials; cannot edit or restart a run started by *manager* | — | |

## 6. Robustness

| # | Step | Expected | Fix | Result |
|---|---|---|---|---|
| 6.1 | Stop `odoo16` during an XML-RPC run | The models being read go to *Failed* with a clear message; the run ends; the next runs are still processed | #11 | |
| 6.2 | (Optional) Seed 20,000 quants, audit Inventory | Finishes; no worker timeout in the logs | #9 | |

## Open questions

- Who writes the seed script for section 0? (Claude can write it after approval.)
- Keep 6.2 (big data volume) for this round, or later?
