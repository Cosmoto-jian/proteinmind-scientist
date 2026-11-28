#!/usr/bin/env bash
set -euo pipefail

env_file="/etc/pi-proxy/env"

log() { printf '[set-autodl-key] %s\n' "$*"; }
die() { printf '[set-autodl-key] error: %s\n' "$*" >&2; exit 1; }

[ "$(id -u)" -eq 0 ] || die "run as root"

if [ ! -f "$env_file" ]; then
  die "missing $env_file; create it with AUTODL_API_KEY before running this script"
fi

if ! grep -Eq '^AUTODL_API_KEY=.+$' "$env_file"; then
  die "$env_file has no non-empty AUTODL_API_KEY; refusing to overwrite or guess"
fi

chown root:root "$env_file"
chmod 600 "$env_file"
chmod 700 "$(dirname -- "$env_file")"

log "AUTODL_API_KEY is already configured; $env_file was not changed"
log "permissions are root:root 0600"