#!/bin/sh
# The application role (security review of M1 slice 5): not the owner of any table, not a
# superuser, so the evidence table's append-only triggers bind it. Migrations run as the owner
# (FAULTLINE_MIGRATION_DATABASE_URL) and grant this role SELECT and INSERT on `evidence`.
# Runs once on an empty data volume (docker-entrypoint-initdb.d), and again with `make db-roles`
# on an existing one; creating the role is skipped when it exists.
set -eu
psql -v ON_ERROR_STOP=1 -v app_password="${FAULTLINE_APP_POSTGRES_PASSWORD:-faultline_app}" \
  --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" <<'SQL'
SELECT format(
  'CREATE ROLE faultline_app LOGIN PASSWORD %L NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION',
  :'app_password'
) WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'faultline_app') \gexec
SQL
