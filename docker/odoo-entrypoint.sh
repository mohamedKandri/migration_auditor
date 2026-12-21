#!/bin/bash
# Start Odoo on a single database. On the first start the database does not
# exist yet, so the modules listed in ODOO_INIT_MODULES are installed.
set -euo pipefail
: "${ODOO_DB:?ODOO_DB is required}"

EXTRA_ARGS=()
db_ready=$(PGPASSWORD="$PASSWORD" psql -h "$HOST" -p "${PORT:-5432}" -U "$USER" -d "$ODOO_DB" -tAc \
  "SELECT 1 FROM ir_module_module WHERE name = 'base' AND state = 'installed'" 2>/dev/null || true)

if [ "$db_ready" != "1" ]; then
  echo "[demo] database $ODOO_DB not initialised: installing $ODOO_INIT_MODULES"
  EXTRA_ARGS+=(-i "$ODOO_INIT_MODULES" --without-demo=all --load-language=fr_FR)
elif [ -n "${ODOO_UPDATE_MODULES:-}" ]; then
  echo "[demo] upgrading $ODOO_UPDATE_MODULES"
  EXTRA_ARGS+=(-u "$ODOO_UPDATE_MODULES")
fi

exec /entrypoint.sh odoo -d "$ODOO_DB" --db-filter="^${ODOO_DB}\$" "${EXTRA_ARGS[@]}" "$@"
