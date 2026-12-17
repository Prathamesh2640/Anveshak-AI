#!/bin/bash
# The integration tests' own database, so they never read or change development data. Development and CI only.
# Safe to run again: Postgres runs it on an empty data volume, and `dev.ps1 up` runs it on an existing one.
set -euo pipefail

name="${POSTGRES_DB}_test"
run=(psql -v ON_ERROR_STOP=1 --username "${POSTGRES_USER:-postgres}") # docker exec has no POSTGRES_USER

if [ -z "$("${run[@]}" --dbname "$POSTGRES_DB" -tAc "SELECT 1 FROM pg_database WHERE datname = '$name'")" ]; then
  "${run[@]}" --dbname "$POSTGRES_DB" -c "CREATE DATABASE $name OWNER anv_owner"
fi

"${run[@]}" --dbname "$name" <<-EOSQL
  CREATE EXTENSION IF NOT EXISTS vector;
  CREATE EXTENSION IF NOT EXISTS pgcrypto;
  CREATE EXTENSION IF NOT EXISTS pg_trgm;

  REVOKE ALL ON DATABASE $name FROM PUBLIC;
  GRANT CONNECT ON DATABASE $name TO anv_owner, anv_app, anv_pub_ro, anv_maint, anv_monitor;
  ALTER SCHEMA public OWNER TO anv_owner;
  REVOKE CREATE ON SCHEMA public FROM PUBLIC;
  GRANT USAGE ON SCHEMA public TO anv_app, anv_maint;

  ALTER DEFAULT PRIVILEGES FOR ROLE anv_owner IN SCHEMA public
    GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO anv_app, anv_maint;
  ALTER DEFAULT PRIVILEGES FOR ROLE anv_owner IN SCHEMA public
    GRANT USAGE, SELECT ON SEQUENCES TO anv_app, anv_maint;
EOSQL
