#!/usr/bin/env bash
# Run as root from a complete trusted release checkout on aws-web.
# Pipe the bridge token on stdin. Set NEON_AUTH_BASE_URL for a fresh installation.
set -euo pipefail
[[ $EUID == 0 ]] || { echo 'Run this installer as root' >&2; exit 1; }
repo=$(cd -- "$(dirname -- "$0")/../.." && pwd)
units=$repo/deploy/aws
root=/srv/proteinmind
if ! id proteinmind >/dev/null 2>&1; then
    useradd --system --user-group --home-dir "$root" --no-create-home --shell /usr/sbin/nologin proteinmind
fi
install -d -o root -g root -m 0755 "$root" "$root/src/app" "$root/src/deploy/aws" "$root/static"
install -d -o proteinmind -g proteinmind -m 0700 "$root/data"
install -d -o root -g root -m 0700 "$root/backups"
rsync -rt --chown=root:root --chmod=D755,F644 --exclude __pycache__ --exclude .pytest_cache \
    "$repo/app/" "$root/src/app/"
install -m 0644 "$units/backup.py" "$root/src/deploy/aws/backup.py"
install -m 0644 "$units/setup-waffo.py" "$root/src/deploy/aws/setup-waffo.py"
runtime="$root/python312/bin/python"
if [[ ! -x "$runtime" ]]; then bash "$units/install-python312.sh"; fi
if [[ ! -x "$root/.venv/bin/python" ]]; then "$runtime" -m venv "$root/.venv"; fi
"$root/.venv/bin/python" -c 'import sys; assert sys.version_info[:3] == (3, 12, 15)'
"$root/.venv/bin/python" -m pip install --disable-pip-version-check --quiet -r "$root/src/app/requirements.txt" pytest pytest-asyncio
/usr/bin/python3 "$units/create-env.py"
chmod 600 "$root/.env"
(cd "$root/src" && sudo -u proteinmind env PYTHONDONTWRITEBYTECODE=1 \
    "$root/.venv/bin/python" -m pytest -p no:cacheprovider app/tests -q)
for unit in "$units"/*.service "$units"/*.timer; do install -m 0644 "$unit" /etc/systemd/system/; done
systemctl daemon-reload
systemctl enable proteinmind-api
systemctl restart proteinmind-api
# A deployment can start with the private bridge offline. Verify local DB readiness.
for attempt in {1..15}; do
    if curl -s --max-time 5 http://127.0.0.1:8010/api/health | /usr/bin/python3 -c \
        'import json, sys; result=json.load(sys.stdin); print(result); sys.exit(result.get("db") != "ok")' 2>/dev/null; then
        break
    fi
    [[ $attempt != 15 ]] || { echo 'ProteinMind API database readiness check failed' >&2; exit 1; }
    sleep 1
done

install -d -m 0755 "$root/static/workspace"
for asset in workspace.css workspace.js results.css results.js molecular.js proteinmind.png index.html; do
    install -m 0644 "$repo/web/workspace/$asset" "$root/static/workspace/.$asset.new"
    mv -f "$root/static/workspace/.$asset.new" "$root/static/workspace/$asset"
done
install -d -m 0755 "$root/static/login"
for asset in login.css login.js google-g.png index.html; do
    install -m 0644 "$repo/web/login/$asset" "$root/static/login/.$asset.new"
    mv -f "$root/static/login/.$asset.new" "$root/static/login/$asset"
done
install -d -m 0755 "$root/static/membership"
for asset in membership.css membership.js index.html; do
    install -m 0644 "$repo/web/membership/$asset" "$root/static/membership/.$asset.new"
    mv -f "$root/static/membership/.$asset.new" "$root/static/membership/$asset"
done
for page in terms privacy support; do
    install -d -m 0755 "$root/static/$page"
    for source in "$repo/web/$page/"*; do
        asset=${source##*/}
        install -m 0644 "$source" "$root/static/$page/.$asset.new"
        mv -f "$root/static/$page/.$asset.new" "$root/static/$page/$asset"
    done
done
for asset in legal.css site-footer.css; do
    install -m 0644 "$repo/web/$asset" "$root/static/.$asset.new"
    mv -f "$root/static/.$asset.new" "$root/static/$asset"
done
for asset in chat.css chat.js; do
    if [[ -f "$repo/web/$asset" ]]; then
        install -m 0644 "$repo/web/$asset" "$root/static/.$asset.new"
        mv -f "$root/static/.$asset.new" "$root/static/$asset"
    fi
done
for asset in cover.svg index.html; do
    install -m 0644 "$repo/$asset" "$root/static/.$asset.new"
    mv -f "$root/static/.$asset.new" "$root/static/$asset"
done

site=/etc/nginx/sites-available/proteinmind.cn
link=/etc/nginx/sites-enabled/proteinmind.cn
cert=/etc/letsencrypt/live/proteinmind.cn/fullchain.pem
install -d -m 0755 /var/lib/letsencrypt/.well-known/acme-challenge /etc/letsencrypt/renewal-hooks/deploy
if [[ ! -e "$cert" ]]; then
    install -m 0644 "$units/proteinmind-http.nginx" "$site"
    [[ -L "$link" ]] || ln -s "$site" "$link"
    nginx -t && systemctl reload nginx
    certbot certonly --non-interactive --agree-tos --register-unsafely-without-email --webroot \
        -w /var/lib/letsencrypt --cert-name proteinmind.cn -d proteinmind.cn -d www.proteinmind.cn
fi
install -m 0755 "$units/reload-certificate.sh" /etc/letsencrypt/renewal-hooks/deploy/proteinmind
install -m 0644 "$units/proteinmind.cn.nginx" "$site"
[[ -L "$link" ]] || ln -s "$site" "$link"
nginx -t
systemctl reload nginx
systemctl start proteinmind-cleanup.service proteinmind-backup.service
systemctl enable --now proteinmind-cleanup.timer proteinmind-backup.timer
