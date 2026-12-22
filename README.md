# Migration Auditor for Odoo 17

> **Status: work in progress.** The core engine, models, views, security, PDF report and
> XLSX export are written, and passed a first manual test on Odoo 16 → 17 with fictional data
> ([results](docs/test-checklist.md)). Automated tests run on every
> pull request. The unticked items under [Roadmap](#roadmap) are not built.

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
├── views/                       # backend views and menus
└── wizard/                      # mapping import
```

## Quick start (demo stack, once the roadmap is done)

```bash
cp .env.example .env
docker compose up
```

- Odoo 16 ("old" database): http://localhost:8016
- Odoo 17 with the module: http://localhost:8017

All demo credentials live in `.env.example`. Never commit `.env`.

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

## Roadmap

- [x] OWL dashboard (`static/src/dashboard/`): verdict, first findings, score per area,
  drill-down, "Open record"
- [ ] `static/description/` (icon, banner, `index.html` for the Apps Store)
- [x] Odoo tests (`TransactionCase`) for each check, the mapping logic and access rights
- [ ] Demo scripts: seed Odoo 16 with fictional data, simulate the migration with planted
      defects (~2 % missing partners, changed prices, wrong stock in one location, broken
      many2one links, a renamed field), then create demo users and run an audit
- [ ] French translation (`i18n/fr.po`)
- [x] GitHub Actions CI: `flake8`, `pylint-odoo`, Odoo tests in Docker
- [ ] Install on the Docker stack, run the demo audit, check every planted defect is found
- [ ] Screenshots (dashboard, findings, drill-down, PDF report) and a "what I learned" section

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
- The shipped mapping is a starter list. Check it against your own modules.

## License

LGPL-3. All demo data is fictional.
