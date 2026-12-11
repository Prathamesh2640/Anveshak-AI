#!/bin/bash
# Extensions and least-privilege roles. Postgres runs this only on an empty data volume.
set -euo pipefail

psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" <<-EOSQL
  CREATE EXTENSION IF NOT EXISTS vector;
  CREATE EXTENSION IF NOT EXISTS pgcrypto;
  CREATE EXTENSION IF NOT EXISTS pg_trgm;

  CREATE ROLE anv_owner   LOGIN PASSWORD '${ANV_OWNER_PASSWORD}';
  CREATE ROLE anv_app     LOGIN PASSWORD '${ANV_APP_PASSWORD}';
  CREATE ROLE anv_pub_ro  LOGIN PASSWORD '${ANV_PUB_RO_PASSWORD}';
  CREATE ROLE anv_maint   LOGIN BYPASSRLS PASSWORD '${ANV_MAINT_PASSWORD}';
  CREATE ROLE anv_monitor LOGIN PASSWORD '${ANV_MONITOR_PASSWORD}';
  GRANT pg_monitor TO anv_monitor;

  ALTER DATABASE ${POSTGRES_DB} OWNER TO anv_owner;
  REVOKE ALL ON DATABASE ${POSTGRES_DB} FROM PUBLIC;
  GRANT CONNECT ON DATABASE ${POSTGRES_DB} TO anv_owner, anv_app, anv_pub_ro, anv_maint, anv_monitor;
  ALTER SCHEMA public OWNER TO anv_owner;
  REVOKE CREATE ON SCHEMA public FROM PUBLIC;
  GRANT USAGE ON SCHEMA public TO anv_app, anv_maint;

  ALTER DEFAULT PRIVILEGES FOR ROLE anv_owner IN SCHEMA public
    GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO anv_app, anv_maint;
  ALTER DEFAULT PRIVILEGES FOR ROLE anv_owner IN SCHEMA public
    GRANT USAGE, SELECT ON SEQUENCES TO anv_app, anv_maint;

  ALTER ROLE anv_pub_ro SET default_transaction_read_only = on;
  ALTER ROLE anv_pub_ro SET statement_timeout = '2s';
  ALTER ROLE anv_pub_ro SET idle_in_transaction_session_timeout = '3s';
  ALTER ROLE anv_pub_ro SET search_path = pub;
  ALTER ROLE anv_app SET statement_timeout = '15s';
  ALTER ROLE anv_app SET idle_in_transaction_session_timeout = '30s';
EOSQL
