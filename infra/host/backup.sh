#!/usr/bin/env bash
# Dump the database, encrypt it on its way to the disk and copy it off the machine.
# Run daily by anveshak-backup.timer. Only the age public key is needed; the private key is never on the host.
#
# Reads: BACKUP_AGE_PUBLIC_KEY, BACKUP_RCLONE_REMOTE, and optionally BACKUP_DIR, BACKUP_DB, BACKUP_COMPOSE_PROJECT,
# TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID.
set -euo pipefail
umask 077

dir=${BACKUP_DIR:-/srv/anveshak/backups}
db=${BACKUP_DB:-anveshak}
project=${BACKUP_COMPOSE_PROJECT:-anveshak}
partial=

die() {
  echo "backup: $1" >&2
  exit 1
}

alert() {
  [[ -n ${TELEGRAM_BOT_TOKEN:-} && -n ${TELEGRAM_CHAT_ID:-} ]] || return 0
  # The token is part of the URL, so the URL goes in on stdin: arguments are visible in `ps`.
  printf 'url = "https://api.telegram.org/bot%s/sendMessage"\n' "$TELEGRAM_BOT_TOKEN" |
    curl --silent --max-time 15 --output /dev/null --config - \
      --data-urlencode "chat_id=$TELEGRAM_CHAT_ID" --data-urlencode "text=$1" || true
}

finish() {
  status=$?
  if [[ -n $partial ]]; then rm -f -- "$partial"; fi
  if [[ $status -ne 0 ]]; then alert "anveshak backup failed (exit $status); see journalctl -u anveshak-backup"; fi
  exit "$status"
}
trap finish EXIT

key=${BACKUP_AGE_PUBLIC_KEY:-}
remote=${BACKUP_RCLONE_REMOTE:-}
[[ $key =~ ^age1[0-9a-z]+$ ]] || die "BACKUP_AGE_PUBLIC_KEY is not an age public key"
[[ -n $remote ]] || die "BACKUP_RCLONE_REMOTE is not set"
[[ -d $dir ]] || die "$dir is not a directory"

pg=$(docker ps -q --filter "label=com.docker.compose.project=$project" --filter label=com.docker.compose.service=postgres)
[[ -n $pg && $pg != *$'\n'* ]] || die "expected one running postgres in the compose project $project"

name="anveshak-$(date -u +%Y%m%dT%H%M%SZ).dump.age"
partial="$dir/$name.partial"
# One pipe: the plain dump never exists as a file. With pipefail, a dump that breaks off fails the line.
docker exec -u postgres "$pg" pg_dump -U postgres -Fc "$db" | age -r "$key" -o "$partial"
mv -- "$partial" "$dir/$name"
partial=

rclone copy --contimeout 15s --timeout 120s "$dir/$name" "$remote"
# Not to Drive's trash, which would keep the file 30 more days: the privacy page promises about 30 in all.
rclone delete --contimeout 15s --timeout 120s --max-depth 1 --drive-use-trash=false --include 'anveshak-*.dump.age' --min-age 30d "$remote"
find "$dir" -maxdepth 1 -type f -name 'anveshak-*.dump.age' -mtime +6 -delete

echo "backup: $name is on the disk and at the remote"
