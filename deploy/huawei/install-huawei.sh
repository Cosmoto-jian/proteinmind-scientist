#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd -- "$SCRIPT_DIR/../.." && pwd)"
BRIDGE_SRC="$REPO_ROOT/agent/pi-bridge"
PROXY_SRC="$REPO_ROOT/agent/pi-model-proxy"
BRIDGE_DST="/opt/pi-bridge"
PROXY_DST="/opt/pi-proxy"

log() { printf '[install-huawei] %s\n' "$*"; }
die() { printf '[install-huawei] error: %s\n' "$*" >&2; exit 1; }

[ "$(id -u)" -eq 0 ] || die "run as root"
[ "$(uname -s)" = "Linux" ] || die "this script must run on Linux"
command -v systemctl >/dev/null 2>&1 || die "systemd is required"
command -v python3 >/dev/null 2>&1 || die "python3 is required"
command -v visudo >/dev/null 2>&1 || die "visudo is required"

python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' \
  || die "Python 3.10 or newer is required"

[ -d "$BRIDGE_SRC" ] || die "missing $BRIDGE_SRC"
[ -d "$PROXY_SRC" ] || die "missing $PROXY_SRC"
[ -f "$BRIDGE_SRC/requirements.txt" ] || die "missing bridge requirements.txt"
[ -f "$PROXY_SRC/requirements.txt" ] || die "missing proxy requirements.txt"

env_file="/etc/pi-proxy/env"
[ -f "$env_file" ] || die "missing $env_file; create it with AUTODL_API_KEY first, then rerun"
grep -Eq '^AUTODL_API_KEY=.+$' "$env_file" \
  || die "$env_file has no non-empty AUTODL_API_KEY; refusing to overwrite or guess"
grep -Fxq 'PROXY_CLIENT_KEY=pi-local-client-key' "$env_file" \
  || die "configure the local Pi client key in $env_file to match models.json"
owner_mode="$(stat -c '%U:%a' "$env_file")"
[ "$owner_mode" = "root:600" ] \
  || die "$env_file must be owned by root with mode 600 (found $owner_mode)"

nologin_path="$(command -v nologin || true)"
[ -n "$nologin_path" ] || nologin_path="/usr/sbin/nologin"
ensure_user() {
  local user="$1"
  if ! getent group "$user" >/dev/null 2>&1; then
    groupadd "$user"
  fi
  if ! id "$user" >/dev/null 2>&1; then
    useradd --create-home --shell "$nologin_path" --gid "$user" "$user"
  fi
  if [ "$user" = piagent ]; then
    install -d -m 0750 -o root -g piagent /home/piagent
  else
    install -d -m 0700 -o "$user" -g "$user" "/home/$user"
  fi
}

log "ensuring service users and directories"
for user in piagent pibridge piproxy tunnel; do
  ensure_user "$user"
done
install -d -m 0711 -o root -g root /etc/pi-bridge
install -d -m 0711 -o root -g root /var/lib/pi-bridge
install -d -m 0700 -o pibridge -g pibridge /var/lib/pi-bridge/accounts
install -d -m 0750 -o piagent -g pibridge /var/lib/pi-bridge/sessions
install -d -m 0700 -o piproxy -g piproxy /var/lib/pi-proxy

copy_tree() {
  local src="$1" dst="$2"
  install -d -m 0755 -o root -g root "$dst"
  if command -v rsync >/dev/null 2>&1; then
    rsync -a --delete \
      --exclude 'venv' --exclude '__pycache__' --exclude '.pytest_cache' \
      "$src/" "$dst/"
  else
    cp -a "$src/." "$dst/"
    find "$dst" -type d -name '__pycache__' -prune -exec rm -rf {} + 2>/dev/null || true
    find "$dst" -type d -name '.pytest_cache' -prune -exec rm -rf {} + 2>/dev/null || true
  fi
  chown -R root:root "$dst"
}

install_venv() {
  local dir="$1"
  if [ ! -x "$dir/venv/bin/python" ]; then
    log "creating venv in $dir"
    python3 -m venv "$dir/venv" || die "python3 venv failed; install the python3-venv package"
  fi
  "$dir/venv/bin/python" -m pip install --upgrade pip
  "$dir/venv/bin/python" -m pip install -r "$dir/requirements.txt"
}

log "installing proxy code"
copy_tree "$PROXY_SRC" "$PROXY_DST"
install_venv "$PROXY_DST"

log "installing bridge code"
copy_tree "$BRIDGE_SRC" "$BRIDGE_DST"
install_venv "$BRIDGE_DST"

log "installing the public structure and MSA skills"
if [ ! -x /usr/bin/mmseqs ] || [ ! -x /usr/bin/hmmalign ]; then
  DEBIAN_FRONTEND=noninteractive NEEDRESTART_MODE=l apt-get -y --no-install-recommends install mmseqs2 hmmer
fi
install -d -m 0755 /etc/pi-bridge/{skills,structures}
cp -a "$REPO_ROOT/agent/skills/." /etc/pi-bridge/skills/
chown -R root:root /etc/pi-bridge/skills
chmod -R u=rwX,go=rX /etc/pi-bridge/skills
piezo_file=/etc/pi-bridge/structures/6B3R.cif.gz
piezo_sha=2a10fbe7e68440a99d8781834555d122471f3dde783e4adfb0abea52497ce2ce
if ! printf '%s  %s\n' "$piezo_sha" "$piezo_file" | sha256sum -c --status; then
  piezo_stage="$(mktemp /etc/pi-bridge/structures/.6B3R.XXXXXX)"
  trap 'rm -f "$piezo_stage"' EXIT
  curl --fail --silent --show-error --max-time 40 --retry 2 --max-filesize 2000000 \
    --output "$piezo_stage" https://files.rcsb.org/download/6B3R.cif.gz
  printf '%s  %s\n' "$piezo_sha" "$piezo_stage" | sha256sum -c --status \
    || die "public 6B3R entry does not match the approved snapshot"
  chmod 0644 "$piezo_stage"
  mv -T "$piezo_stage" "$piezo_file"
  trap - EXIT
fi

bridge_env="/etc/pi-bridge/bridge.env"
if [ -f "$bridge_env" ]; then
  grep -Eq '^BRIDGE_TOKEN=.+$' "$bridge_env" \
    || die "$bridge_env exists but has no non-empty BRIDGE_TOKEN; refusing to overwrite"
  chown root:root "$bridge_env"
  chmod 600 "$bridge_env"
  log "keeping existing bridge token"
else
  log "generating bridge token"
  umask 077
  token_tmp="$(mktemp /etc/pi-bridge/.bridge.env.XXXXXX)"
  trap 'rm -f "$token_tmp"' EXIT
  if command -v openssl >/dev/null 2>&1; then
    token="$(openssl rand -hex 32)"
  else
    token="$(python3 -c 'import secrets; print(secrets.token_hex(32))')"
  fi
  printf 'BRIDGE_TOKEN=%s\n' "$token" >"$token_tmp"
  unset token
  chown root:root "$token_tmp"
  chmod 600 "$token_tmp"
  mv "$token_tmp" "$bridge_env"
  trap - EXIT
fi

install -d -m 0755 -o root -g root /usr/local/libexec
install -m 0644 "$REPO_ROOT/agent/ppb-broker.py" /usr/local/libexec/pm-ppb-broker.py

log "installing systemd units"
for unit in pi-model-proxy.service pi-bridge.service pi-tunnel.service pm-ppb.service pm-ppb.socket pi-cleanup.service pi-cleanup.timer; do
  [ -f "$SCRIPT_DIR/$unit" ] || die "missing unit file: $SCRIPT_DIR/$unit"
  install -m 0644 -o root -g root "$SCRIPT_DIR/$unit" "/etc/systemd/system/$unit"
done

log "installing narrow sudo rule"
check_sudoers="$(mktemp /etc/sudoers.d/.pi-bridge.check.XXXXXX)"
install -m 0440 -o root -g root "$SCRIPT_DIR/sudoers.pi-bridge" "$check_sudoers"
if ! visudo -cf "$check_sudoers" >/dev/null; then
  rm -f "$check_sudoers"
  die "sudoers.pi-bridge failed syntax validation"
fi
rm -f "$check_sudoers"
install -m 0440 -o root -g root "$SCRIPT_DIR/sudoers.pi-bridge" /etc/sudoers.d/pi-bridge
visudo -cf /etc/sudoers.d/pi-bridge >/dev/null \
  || die "installed sudoers file failed validation"

systemctl daemon-reload
systemctl enable pi-model-proxy.service
systemctl restart pi-model-proxy.service
systemctl is-active --quiet pi-model-proxy.service \
  || die "pi-model-proxy failed to start; inspect: journalctl -u pi-model-proxy"

log "configuring the bridge's private endpoint filter"
proxy_pid="$(systemctl show -p MainPID --value pi-model-proxy.service)"
PYTHONPATH="$PROXY_DST" "$PROXY_DST/venv/bin/python" - "$proxy_pid" <<'PY'
import os
import re
import sys
from pathlib import Path
from urllib.parse import urlsplit

from app import Settings

prefix = b"AUTODL_BASE_URL="
for entry in Path(f"/proc/{int(sys.argv[1])}/environ").read_bytes().split(b"\0"):
    if entry.startswith(prefix):
        os.environ["AUTODL_BASE_URL"] = entry[len(prefix):].decode()
        break
hostname = urlsplit(Settings.from_env().autodl_base_url).hostname or ""
if not re.fullmatch(r"[a-z0-9.-]+", hostname):
    raise SystemExit("invalid private provider hostname")
os.umask(0o077)
stage = Path("/etc/pi-bridge/.provider.env.new")
stage.write_text(f"PROVIDER_HOSTNAME={hostname}\n")
stage.replace("/etc/pi-bridge/provider.env")
PY
systemctl enable pi-bridge.service
systemctl enable pi-cleanup.timer pm-ppb.socket
if [ -s /etc/pi-bridge/ppb.basic ]; then systemctl start pm-ppb.socket; fi

if command -v autossh >/dev/null 2>&1; then
  log "autossh is installed"
else
  log "warning: autossh is not installed; pi-tunnel needs it before Task 11"
fi

log "done"
log "pi-model-proxy is running on 127.0.0.1:9200"
log "pi-bridge is enabled but not started; start it after the tunnel key is ready"
log "run install-node-pi.sh next if it has not been run"
