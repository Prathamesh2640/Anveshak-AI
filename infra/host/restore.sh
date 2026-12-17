#!/usr/bin/env bash
# Restore the newest backup at the remote into TARGET_DB, replacing that database.
#
#   AGE_KEY_FILE=/path/to/private.key restore.sh [--replace-live] [--drop-sessions] TARGET_DB
#
# The backup is restored into TARGET_DB_incoming first. TARGET_DB is dropped only after that has fully succeeded,
# and the live database only with --replace-live (stop the api and the worker first).
# --drop-sessions empties principals and everything that hangs off them, for seeding from a development index.
#
# Drill: restore.sh anveshak_restore, read the row counts, then
#   docker exec -u postgres <postgres> psql -U postgres -c 'DROP DATABASE anveshak_restore'
set -euo pipefail
umask 077

live=${BACKUP_DB:-anveshak}
project=${BACKUP_COMPOSE_PROJECT:-anveshak}
usage="usage: AGE_KEY_FILE=FILE restore.sh [--replace-live] [--drop-sessions] TARGET_DB"

die() {
  echo "restore: $1" >&2
  exit 1
}

replace_live=
drop_sessions=
target=
for arg in "$@"; do
  case $arg in
    --replace-live) replace_live=1 ;;
    --drop-sessions) drop_sessions=1 ;;
    -*) die "$usage" ;;
    *)
      [[ -z $target ]] || die "$usage"
      target=$arg
      ;;
  esac
done

# The name is put into SQL below, so nothing but a plain lower-case identifier gets past this line.
[[ $target =~ ^[a-z_][a-z0-9_]{0,53}$ ]] || die "$usage (TARGET_DB: lower-case letters, digits and _)"
case $target in
  postgres | template0 | template1) die "$target belongs to Postgres" ;;
esac
if [[ ($target == anveshak || $target == "$live") && -z $replace_live ]]; then
  die "$target is the live database. Add --replace-live to replace it with the backup."
fi
[[ -r ${AGE_KEY_FILE:-} ]] || die "AGE_KEY_FILE must name the age private key file"
remote=${BACKUP_RCLONE_REMOTE:-}
[[ -n $remote ]] || die "BACKUP_RCLONE_REMOTE is not set"

pg=$(docker ps -q --filter "label=com.docker.compose.project=$project" --filter label=com.docker.compose.service=postgres)
[[ -n $pg && $pg != *$'\n'* ]] || die "expected one running postgres in the compose project $project"

sql() { # database, then psql arguments
  local database=$1
  shift
  docker exec -i -u postgres "$pg" psql -U postgres -X -q -v ON_ERROR_STOP=1 -d "$database" "$@"
}

work=$(mktemp -d)
staging=${target}_incoming
discard=
finish() {
  status=$?
  rm -rf -- "$work"
  if [[ -n $discard ]]; then sql postgres -c "DROP DATABASE IF EXISTS $staging" < /dev/null || true; fi
  exit "$status"
}
trap finish EXIT

started=$SECONDS
newest=$(rclone lsf --contimeout 15s --timeout 120s --files-only --max-depth 1 --include 'anveshak-*.dump.age' "$remote" | sort | tail -n 1)
[[ $newest =~ ^anveshak-[0-9]{8}T[0-9]{6}Z\.dump\.age$ ]] || die "no backup found at the remote"
file="$work/$newest"
rclone copyto --contimeout 15s --timeout 120s "${remote%/}/$newest" "$file"

# age authenticates the whole file. A wrong key or a damaged download stops here, before any database is touched.
age -d -i "$AGE_KEY_FILE" "$file" > /dev/null || die "$newest does not decrypt with this key"

sql postgres -c "CREATE DATABASE $staging OWNER anv_owner TEMPLATE template0" < /dev/null ||
  die "cannot create $staging. If an earlier restore left it behind, look at it, then drop it."
discard=1
# Database-level grants are not part of a dump; these are the ones infra/postgres/init/00-init.sh makes.
sql postgres \
  -c "REVOKE ALL ON DATABASE $staging FROM PUBLIC" \
  -c "GRANT CONNECT ON DATABASE $staging TO anv_owner, anv_app, anv_pub_ro, anv_maint, anv_monitor" < /dev/null
age -d -i "$AGE_KEY_FILE" "$file" | docker exec -i -u postgres "$pg" pg_restore -U postgres -d "$staging" --exit-on-error

if [[ -n $drop_sessions ]]; then
  sql "$staging" -c "TRUNCATE principals CASCADE" < /dev/null
fi

echo "restore: rows per table"
sql "$staging" -At -F ' ' <<'SQL'
SELECT format('SELECT %L, count(*) FROM %I.%I', tablename, schemaname, tablename)
FROM pg_tables WHERE schemaname = 'public' ORDER BY tablename \gexec
SQL

# From here the restored copy is the data worth keeping, whatever fails.
discard=
sql postgres -c "DROP DATABASE IF EXISTS $target WITH (FORCE)" < /dev/null ||
  die "$target was not replaced. The restored copy is in $staging."
sql postgres -c "ALTER DATABASE $staging RENAME TO $target" < /dev/null ||
  die "$target is dropped but the rename failed. The restored copy is in $staging: rename it to $target."

echo "restore: $target restored from $newest in $((SECONDS - started)) s"
