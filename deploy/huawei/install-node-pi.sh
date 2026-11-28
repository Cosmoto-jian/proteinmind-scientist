#!/usr/bin/env bash
set -euo pipefail

NODE_VERSION="22.23.5"
NODE_DIR="/opt/node-v${NODE_VERSION}"
PI_VERSION="1.6.1"
NODE_BASE="${NODE_DIST_BASE:-https://nodejs.org/dist}"
SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd -- "$SCRIPT_DIR/../.." && pwd)"

log() { printf '[install-node-pi] %s\n' "$*"; }
die() { printf '[install-node-pi] error: %s\n' "$*" >&2; exit 1; }

[ "$(id -u)" -eq 0 ] || die "run as root"
[ "$(uname -s)" = "Linux" ] || die "this script must run on Linux"

case "$(uname -m)" in
  x86_64) node_arch="linux-x64" ;;
  aarch64|arm64) node_arch="linux-arm64" ;;
  *) die "unsupported architecture: $(uname -m)" ;;
esac

for command in curl tar xz sha256sum; do
  command -v "$command" >/dev/null 2>&1 || die "missing required command: $command"
done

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

log "creating service users"
for user in piagent pibridge piproxy tunnel; do
  ensure_user "$user"
done

log "creating directories"
if [ ! -d /etc/pi-proxy ]; then
  install -d -m 0700 -o root -g root /etc/pi-proxy
fi
install -d -m 0711 -o root -g root /etc/pi-bridge
install -d -m 0711 -o root -g root /var/lib/pi-bridge
install -d -m 0750 -o piagent -g pibridge /var/lib/pi-bridge/sessions
install -d -m 0700 -o piproxy -g piproxy /var/lib/pi-proxy
install -d -m 0755 -o root -g root /srv/pi-workspace
install -d -m 0700 -o piagent -g piagent /srv/pi-workspace/tmp

tarball="node-v${NODE_VERSION}-${node_arch}.tar.xz"
tmp_dir="$(mktemp -d)"
trap 'rm -rf "$tmp_dir"' EXIT

if [ -d "$NODE_DIR" ]; then
  [ -x "$NODE_DIR/bin/node" ] || die "$NODE_DIR exists but has no bin/node; remove it and rerun"
  installed_node="$("$NODE_DIR/bin/node" --version 2>/dev/null || true)"
  [ "$installed_node" = "v$NODE_VERSION" ] || die "$NODE_DIR has $installed_node, expected v$NODE_VERSION"
  log "Node $NODE_VERSION already installed at $NODE_DIR"
else
  log "downloading Node $NODE_VERSION ($node_arch)"
  curl --fail --silent --show-error --location --retry 3 \
    --output "$tmp_dir/SHASUMS256.txt" \
    "$NODE_BASE/v$NODE_VERSION/SHASUMS256.txt"
  curl --fail --silent --show-error --location --retry 3 \
    --output "$tmp_dir/$tarball" \
    "$NODE_BASE/v$NODE_VERSION/$tarball"

  expected="$(awk -v file="$tarball" '$2 == file { print $1 }' "$tmp_dir/SHASUMS256.txt")"
  [ -n "$expected" ] || die "no checksum for $tarball"
  actual="$(sha256sum "$tmp_dir/$tarball" | awk '{ print $1 }')"
  [ "$actual" = "$expected" ] || die "checksum mismatch for $tarball"

  log "extracting Node"
  tar -xJf "$tmp_dir/$tarball" -C "$tmp_dir"
  extracted="$tmp_dir/node-v${NODE_VERSION}-${node_arch}"
  [ -d "$extracted" ] || die "unexpected archive layout"
  mv "$extracted" "$NODE_DIR"
fi

chown -R root:root "$NODE_DIR"
chmod -R u=rwX,go=rX "$NODE_DIR"
export PATH="$NODE_DIR/bin:/usr/local/bin:/usr/bin:/bin"
log "installing Pi $PI_VERSION globally"
PATH="$NODE_DIR/bin:/usr/local/bin:/usr/bin:/bin" \
  "$NODE_DIR/bin/npm" install --global --prefix "$NODE_DIR" --no-fund --no-audit \
  "@earendil-works/pi-coding-agent@$PI_VERSION"

pi_version="$("$NODE_DIR/bin/pi" --version 2>/dev/null || true)"
case "$pi_version" in
  *"$PI_VERSION"*) ;;
  *) die "Pi version check failed (got: ${pi_version:-nothing})" ;;
esac

ln -sfn "$NODE_DIR/bin/pi" /usr/local/bin/pi

log "installing Pi configuration"
install -d -m 0750 -o root -g piagent /home/piagent
install -d -m 0755 -o root -g root /home/piagent/.pi
install -d -m 0755 -o root -g root /home/piagent/.pi/agent

settings_tmp="$tmp_dir/settings.json"
cat >"$settings_tmp" <<'JSON'
{
  "$schema": "https://pi.dev/schemas/settings.schema.json",
  "defaultProvider": "local",
  "defaultModel": "DeepSeek-V4.1-Flash-1017",
  "defaultThinkingLevel": "off",
  "defaultTools": [],
  "defaultProjectTrust": "never",
  "sessionDir": "/var/lib/pi-bridge/sessions"
}
JSON
install -m 0644 -o root -g root "$settings_tmp" /home/piagent/.pi/agent/settings.json

models_tmp="$tmp_dir/models.json"
cat >"$models_tmp" <<'JSON'
{
  "$schema": "https://pi.dev/schemas/models.schema.json",
  "providers": {
    "local": {
      "name": "Local proxy",
      "baseUrl": "http://127.0.0.1:9200/v1",
      "api": "openai-completions",
      "apiKey": "__DUMMY_KEY__",
      "models": [
        {
          "id": "DeepSeek-V4.1-Flash-1017",
          "name": "DeepSeek-V4.1-Flash-1017",
          "contextWindow": 1000000,
          "maxTokens": 8192,
          "input": ["text"]
        }
      ]
    }
  }
}
JSON
dummy_key="pi-""local-""client-key"
sed -i "s/__DUMMY_KEY__/$dummy_key/" "$models_tmp"
install -m 0644 -o root -g root "$models_tmp" /home/piagent/.pi/agent/models.json

install -m 0644 -o root -g root "$REPO_ROOT/agent/web-tools.mjs" /etc/pi-bridge/web-tools.mjs
[ -f "$REPO_ROOT/agent/pi-web-run" ] || die "missing agent/pi-web-run"
[ -f "$REPO_ROOT/agent/ppb-api" ] || die "missing agent/ppb-api"
[ -f "$REPO_ROOT/agent/system-prompt.md" ] || die "missing agent/system-prompt.md"

install -m 0755 -o root -g root "$REPO_ROOT/agent/pi-web-run" /usr/local/bin/pi-web-run
install -m 0755 -o root -g root "$REPO_ROOT/agent/ppb-api" /usr/local/bin/ppb-api
install -m 0644 -o root -g root "$REPO_ROOT/agent/system-prompt.md" /etc/pi-bridge/system-prompt.md

node_version="$("$NODE_DIR/bin/node" --version)"
log "Node $node_version and Pi $PI_VERSION ready"
log "done; /etc/pi-proxy/env was not modified"
