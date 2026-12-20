#!/usr/bin/env bash
# Prepare a Linux host, or WSL2 Ubuntu with systemd, for the production stack. Safe to run again.
#
#   sudo bash infra/host/setup.sh       # from a checkout of the repository
#   bash infra/host/setup.sh --dry-run  # print every step, change nothing
#   sudo bash infra/host/setup.sh --firewall  # only the firewall rules; anveshak-firewall.service runs this
#   sudo bash infra/host/setup.sh --models    # only check and copy the search models
#
# It installs the systemd units and enables only the firewall's, so that the rules are back after a reboot. Turning
# on the deploy and backup timers is a separate decision.
set -euo pipefail

dry=
firewall_only=
models_only=
case "$#:${1-}" in
  0:) ;;
  1:--dry-run) dry=1 ;;
  1:--firewall) firewall_only=1 ;;
  1:--models) models_only=1 ;;
  *)
    echo "usage: setup.sh [--dry-run | --firewall | --models]" >&2
    exit 2
    ;;
esac

die() {
  echo "setup: $1" >&2
  exit 1
}
step() { printf '\n== %s\n' "$1"; }
run() {
  printf '+ %s\n' "$*"
  if [[ -z $dry ]]; then "$@"; fi
}

if [[ -z $dry && $(id -u) != 0 ]]; then die "run this with sudo (or with --dry-run)"; fi

# Every network of the production compose project lives in this range.
containers=172.31.0.0/16

firewall() {
  step "Keep the containers off the home network and cloud metadata (iptables chain ANVESHAK)"
  # ponytail: IPv4 only. The compose networks have no IPv6; the app's own SSRF guard stays on.
  if [[ -n $dry ]] || ! iptables -n -L ANVESHAK > /dev/null 2>&1; then run iptables -N ANVESHAK; fi
  run iptables -F ANVESHAK
  local ours=(iptables -A ANVESHAK -s "$containers")
  run "${ours[@]}" -m conntrack --ctstate ESTABLISHED,RELATED -j RETURN
  # only onto a Docker bridge: a WSL NAT subnet, and the Windows host, can fall inside this range after a reboot
  run "${ours[@]}" -o br-+ -d "$containers" -j RETURN
  run "${ours[@]}" -p udp --dport 53 -j RETURN
  run "${ours[@]}" -p tcp --dport 53 -j RETURN
  local net
  for net in 10.0.0.0/8 172.16.0.0/12 192.168.0.0/16 169.254.0.0/16 100.64.0.0/10; do
    run "${ours[@]}" -d "$net" -j DROP
  done
  if [[ -n $dry ]] || ! iptables -C DOCKER-USER -j ANVESHAK 2> /dev/null; then run iptables -I DOCKER-USER -j ANVESHAK; fi

  # DOCKER-USER sees forwarded traffic only. The host's own addresses (bridge gateway, eth0, tailnet) arrive on INPUT.
  # DNS stays open: in WSL the resolver is one of those addresses.
  if [[ -n $dry ]] || ! iptables -n -L ANVESHAK-IN > /dev/null 2>&1; then run iptables -N ANVESHAK-IN; fi
  run iptables -F ANVESHAK-IN
  run iptables -A ANVESHAK-IN -p udp --dport 53 -j RETURN
  run iptables -A ANVESHAK-IN -p tcp --dport 53 -j RETURN
  run iptables -A ANVESHAK-IN -m conntrack --ctstate NEW -j DROP
  if [[ -n $dry ]] || ! iptables -C INPUT -s "$containers" -j ANVESHAK-IN 2> /dev/null; then
    run iptables -I INPUT -s "$containers" -j ANVESHAK-IN
  fi
}

if [[ -n $firewall_only ]]; then
  firewall
  exit
fi

here=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
repo=$(cd -- "$here/../.." && pwd)

# The host has no uv: the models come from the checkout, fetched there, and only the pinned bytes are copied.
models() {
  step "Copy the search models to /srv/anveshak/models, once their sha256 matches models/manifest.json"
  if [[ -n $dry ]]; then
    echo "would check every file in models/manifest.json against its sha256"
  else
    local sums
    sums=$(python3 -I -c 'import json, sys
for key, model in json.load(open(sys.argv[1])).items():
    for entry in model["files"]:
        print(entry["sha256"] + "  " + key + "/" + entry["path"])' "$repo/models/manifest.json" | tr -d '\r')
    (cd -- "$repo/models" && sha256sum --check --quiet <<< "$sums") ||
      die "a model is missing or changed: run \`uv run python -m scripts.models fetch\` in the checkout first"
  fi
  run cp -R "$repo/models/." /srv/anveshak/models/
}

if [[ -n $models_only ]]; then
  models
  exit
fi

step "Check for systemd and Docker"
if [[ -z $dry ]]; then
  [[ -d /run/systemd/system ]] || die "systemd is not running. In WSL: [boot] systemd=true in /etc/wsl.conf, then wsl --shutdown"
  docker compose version > /dev/null 2>&1 || die "Docker Engine with the compose plugin is not available"
  docker info > /dev/null 2>&1 || die "the Docker daemon does not answer"
else
  echo "would check that systemd runs and that Docker and its compose plugin answer"
fi

step "Install age rclone and tailscale, where missing"
missing=()
for package in age rclone; do
  if [[ -n $dry ]] || ! command -v "$package" > /dev/null; then missing+=("$package"); fi
done
if [[ ${#missing[@]} -gt 0 ]]; then
  run apt-get update
  run apt-get install -y "${missing[@]}"
fi
if [[ -n $dry ]] || ! command -v tailscale > /dev/null; then
  # From Tailscale's signed apt repository, not by piping their install script into a root shell.
  codename=noble
  if [[ -r /etc/os-release ]]; then
    # shellcheck source=/dev/null
    codename=$(. /etc/os-release && echo "${VERSION_CODENAME:-noble}")
  fi
  run curl --fail --silent --show-error --location --max-time 60 \
    -o /usr/share/keyrings/tailscale-archive-keyring.gpg "https://pkgs.tailscale.com/stable/ubuntu/$codename.noarmor.gpg"
  run curl --fail --silent --show-error --location --max-time 60 \
    -o /etc/apt/sources.list.d/tailscale.list "https://pkgs.tailscale.com/stable/ubuntu/$codename.tailscale-keyring.list"
  run apt-get update
  run apt-get install -y tailscale
fi

step "Create the directories"
run install -d -m 755 /srv/anveshak /srv/anveshak/models
run install -d -m 700 /srv/anveshak/backups /srv/anveshak/state
run install -d -m 700 /etc/anveshak

step "Copy the host scripts to /opt/anveshak, owned by root: the timers never run code from the checkout"
run install -d -m 755 /opt/anveshak /opt/anveshak/infra
run cp -R "$repo/infra/." /opt/anveshak/infra/

firewall

step "Production secrets in /etc/anveshak"
if [[ -z $dry ]] && compgen -G '/etc/anveshak/*.env' > /dev/null; then
  echo "env files are there already; none is changed"
elif [[ -n $dry ]]; then
  echo "if /etc/anveshak has no env files: python3 -I scripts/gen_env.py --prod <new directory>, then move them in, mode 600"
else
  # Without this check an older gen_env.py would do its development job here instead.
  grep -q -- '--prod' "$repo/scripts/gen_env.py" || die "scripts/gen_env.py in this checkout has no --prod option yet"
  fresh=$(mktemp -d /etc/anveshak.new.XXXXXX)
  trap 'rm -rf -- "$fresh"' EXIT
  (cd -- "$repo" && python3 -I scripts/gen_env.py --prod "$fresh/env")
  install -m 600 "$fresh"/env/*.env /etc/anveshak/
  rm -rf -- "$fresh"
  trap - EXIT
fi

step "The backup's age public key"
backup_env=/etc/anveshak/backup.env
if [[ -n $dry ]]; then
  echo "if backup.env has none yet: ask for the age public key (age1...) and write it there"
elif grep -Eqs '^BACKUP_AGE_PUBLIC_KEY=age1[0-9a-z]+$' "$backup_env"; then
  echo "backup.env has a public key already"
elif [[ -t 0 ]]; then
  read -r -p "age public key for the backups (age1..., never the private key): " key
  [[ $key =~ ^age1[0-9a-z]+$ ]] || die "that is not an age public key; nothing was written"
  (
    umask 077
    { grep -v '^BACKUP_AGE_PUBLIC_KEY=' "$backup_env" 2> /dev/null || true; echo "BACKUP_AGE_PUBLIC_KEY=$key"; } > "$backup_env.new"
  )
  mv -- "$backup_env.new" "$backup_env"
else
  echo "no terminal to ask on: put BACKUP_AGE_PUBLIC_KEY=age1... into $backup_env"
fi

step "Install the systemd units. Only the firewall's is enabled"
run cp "$here"/systemd/anveshak-*.service "$here"/systemd/anveshak-*.timer /etc/systemd/system/
run systemctl daemon-reload
run systemctl enable --now anveshak-firewall.service

models

step "Done. Only the firewall unit was enabled, and nothing is public."
