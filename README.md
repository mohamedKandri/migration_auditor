# Migration Auditor for Odoo 17

[![Tests](https://github.com/mohamedKandri/migration_auditor/actions/workflows/tests.yml/badge.svg)](https://github.com/mohamedKandri/migration_auditor/actions/workflows/tests.yml)

**[Get it on the Odoo Apps Store](https://apps.odoo.com/apps/modules/17.0/migration_auditor)** (free, for Odoo 17)

![Dashboard of an audit that found 9 errors](migration_auditor/static/description/dashboard.png)

**Migration Auditor** (`migration_auditor`) is an open-source Odoo 17 module that checks a
database after a version upgrade (for example 16 → 17 or 13 → 17). It compares the new
database with the old one and reports what is missing, changed or broken. After a migration,
teams usually answer "did all our data come across correctly?" by hand, with SQL queries. This
module automates those checks and puts a scored report inside Odoo: per area, per model and
per record, with links to the affected records.

## Architecture

```mermaid
flowchart LR
    subgraph OLD["Old database (Odoo 13–16)"]
        O1[(PostgreSQL)]
        O2[Odoo XML-RPC]
    end
    subgraph NEW["New database (Odoo 17)"]
        S[migration.audit.source<br/>encrypted credentials]
        P[migration.audit.profile<br/>presets, keys, totals]
        M[migration.audit.mapping<br/>renamed / removed fields]
        R[migration.audit.run<br/>queued, batched by cron]
        E[LineAuditor<br/>services/checks.py]
        F[migration.audit.result<br/>findings]
        D[Dashboard · PDF · XLSX]
    end
    O2 -- read-only methods only --> S
    O1 -- read-only session --> S
    S --> R
    P --> R
    M --> E
    R --> E
    E --> F --> D
```

## Features

| Check | What it finds |
|---|---|
| Record counts | Old vs new count per model (within a domain), differences highlighted |
| Missing records | Matched by XML ID, natural key (`default_code`, `name, company_id`…) or database ID |
| Field values | Changed values, and values that were set and are now empty (sample or all records) |
| Totals | Sums that must match: invoiced amount and open balance per partner, stock per location… |
| Broken references | many2one values pointing to records that don't exist, orphan lines |
| Schema | Fields and models renamed or removed between versions, driven by an editable mapping |
| Archived records | Records archived or re-activated during the migration |

- **Two source connectors.** Odoo XML-RPC, where only `search`/`read`/`read_group`/`fields_get`-style
  methods can be called, or a direct PostgreSQL connection opened with
  `default_transaction_read_only=on`.
- **Credentials are write-only.** Passwords and API keys are encrypted with Fernet. The key
  comes from `migration_auditor_key` in `odoo.conf`, or is generated once. They are never
  displayed again, and only the *Manager* group can set or use them.
- **Audit profiles with presets:** Contacts, Products, Sales, Purchases, Inventory,
  Accounting and Point of Sale.
- **Background processing.** Each run is split into per-model steps and record batches,
  processed by a cron job that commits after each batch. Progress shows in the UI.
- **Field mapping.** A starter list of real Odoo renames ships in
  `data/field_mappings.json`. Users can edit it in the UI, import or export it as JSON, and
  renames chain across versions (13 → 14 → … → 17).
- **Exports.** A PDF summary (QWeb) and an XLSX file with every finding.
- **Security.** Two groups: *Auditor* runs audits and reads results; *Manager* configures
  sources, profiles and mappings. Multi-company record rules apply, and auditors can only
  change their own runs.

## Module layout

```
migration_auditor/
├── __manifest__.py
├── controllers/main.py          # XLSX + mapping JSON downloads
├── data/                        # presets, cron, shipped field mapping
├── i18n/                        # French translation
├── models/                      # source, profile, mapping, run, result
├── report/audit_report.xml      # QWeb PDF summary
├── security/                    # groups, record rules, access rights
├── services/
│   ├── connectors.py            # XML-RPC and PostgreSQL read-only connectors
│   ├── checks.py                # all checks (LineAuditor)
│   ├── mapping.py               # rename/removal resolution across versions
│   ├── normalize.py             # value normalisation for comparison
│   ├── presets.py               # per-area audit presets
│   ├── crypto.py                # credential encryption
│   └── xlsx.py                  # XLSX export
├── static/src/dashboard/        # OWL dashboard
├── tests/                       # automated tests
├── views/                       # backend views and menus
└── wizard/                      # mapping import
```

## Quick start

You only need Docker. The first start takes a few minutes, because it installs two Odoo servers.

```bash
cp .env.example .env
docker compose up
```

Wait for `Every planted defect was found by both audits.`, then open http://localhost:8017, log in
with the manager account of `.env` and open *Migration Auditor*. The old database is at
http://localhost:8016. To start again from nothing, run `docker compose down -v`.

Both databases hold the same fictional data. These defects exist only in the new one, and the
demo setup fails if an audit misses any of them:

| Planted defect | Found as |
|---|---|
| 4 of 200 contacts deleted (2 %) | Missing records, record counts |
| Email of a contact emptied | Lost value |
| Contact pointing to a title that does not exist | Broken reference |
| Custom field renamed without a mapping | Removed field |
| 2 product prices changed | Changed values |
| 1 product archived | Archived record |
| 2 chairs missing from the stock | Total per location |

An audit also shows differences nobody planted. For example, Odoo 16 and Odoo 17 do not install
the same chart of accounts, which gives most of the warnings.

All demo credentials live in `.env.example`. Never commit `.env`.

## Screenshots

| Findings of one area | PDF report |
|---|---|
| ![List of findings](migration_auditor/static/description/findings.png) | ![Audit report](migration_auditor/static/description/report.png) |

## Extending the field mapping

Each entry describes one change in the version where it happened:

```json
{"version": "17.0", "model": "stock.move", "change_type": "field_renamed",
 "field": "quantity_done", "new_field": "quantity", "note": "Done and reserved quantities merged"}
```

`change_type` is one of `field_renamed`, `field_removed`, `model_renamed` or `model_removed`.
Add entries in *Migration Auditor → Configuration → Field Mapping*, import a JSON file, or
edit `data/field_mappings.json` and run *Reload shipped mapping*.

## Tests

The tests need no old database: they use stand-ins for it (`migration_auditor/tests/common.py`).
With the Docker stack's `db` service running:

```bash
docker compose run --rm --no-deps --entrypoint /entrypoint.sh odoo17 odoo \
  -d auditor_test -i migration_auditor --without-demo=all \
  --test-tags /migration_auditor --stop-after-init
```

A real 16 to 17 audit is still checked by hand before a release: see
[docs/test-checklist.md](docs/test-checklist.md).

## What I learned

- **"Read-only" has to be enforced.** Reading a record over XML-RPC without naming the fields
  computes every field, and some of those computations write to the database. The connector now
  always names its fields and only accepts a short list of read methods.
- **Matching records is harder than comparing them.** Empty, duplicate or space-padded keys all
  look like missing records. Saying "not compared" is more useful than a false alarm.
- **Two ways to read the same data do not agree by default.** SQL and Odoo treat empty values
  differently, and labels change with the user's language. The tests pin both.
- **A test must be seen failing.** Putting the old bugs back showed that one of them went
  unnoticed by the test written for it.
- **Plant the defects yourself.** Without known errors to find, a clean report proves nothing.

## Known limitations

- PostgreSQL mode supports simple domains only (implicit AND, one-level many2one paths) and
  assumes the usual table names (`sale.order` → `sale_order`).
- Matching on a many2one natural key indexes all new records of the audited domain. The index
  is built once per model and kept in memory by the worker, so very large models need RAM.
- Records whose natural key is not unique (for example draft invoices named `/`) are not
  compared; the audit counts them in one info finding per batch.
- In XML-RPC mode, the old database is read with the companies of the source user. Give that
  user every company, or the counts and totals of the others are missing.
- Totals grouped by a date are compared per month.
- Over XML-RPC, reading external IDs needs the *Administration / Access Rights* group on the old
  database (Odoo 16). Without it, records are matched by natural key only.
- The screens are translated into French, but the text of each finding is always in English, so
  that two audits can be compared whatever the language of the user.
- The shipped mapping is a starter list. Check it against your own modules.

## License

LGPL-3. All demo data is fictional.
