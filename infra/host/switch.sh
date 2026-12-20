#!/usr/bin/env bash
# Stop or start the production containers and the deploy timer. Run as root; `scripts/live.ps1` does.
# It does not touch the public address: live.ps1 opens and closes Funnel.
set -euo pipefail

running() { docker ps "$1" --filter label=com.docker.compose.project=anveshak; }

case "${1-}" in
  off)
    # the timer first, or a deploy could start the containers again
    systemctl disable --now anveshak-deploy.timer
    systemctl stop anveshak-deploy.service
    ids=$(running -q)
    # shellcheck disable=SC2086 # one word for each container
    [[ -z $ids ]] || docker stop $ids
    ;;
  on)
    ids=$(running -aq)
    # shellcheck disable=SC2086
    [[ -z $ids ]] || docker start $ids
    systemctl enable --now anveshak-deploy.timer
    ;;
  status)
    docker ps -a --filter label=com.docker.compose.project=anveshak --format '{{.Names}}: {{.Status}}'
    systemctl is-active anveshak-deploy.timer || true
    ;;
  *)
    echo "usage: switch.sh on | off | status" >&2
    exit 2
    ;;
esac
