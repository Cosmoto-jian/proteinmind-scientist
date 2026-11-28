#!/usr/bin/env bash
# Execute on the operator machine with authenticated SSH aliases huawei and aws-web.
set -euo pipefail
cd -- "$(dirname -- "$0")"
ssh -o BatchMode=yes huawei 'set -eu
install -d -o tunnel -g tunnel -m 0700 /home/tunnel/.ssh
test -e /home/tunnel/.ssh/id_ed25519_tunnel || sudo -u tunnel ssh-keygen -q -N "" -C proteinmind-reverse -t ed25519 -f /home/tunnel/.ssh/id_ed25519_tunnel'
# Obtain the host key over an already authenticated connection.
ssh -o BatchMode=yes aws-web 'cat /etc/ssh/ssh_host_ed25519_key.pub' | awk '{print "18.212.118.211", $1, $2}' |
  ssh -o BatchMode=yes huawei 'set -eu; umask 077; cat >/home/tunnel/.ssh/proteinmind_hosts; chown tunnel:tunnel /home/tunnel/.ssh/proteinmind_hosts'
ssh -o BatchMode=yes aws-web 'set -eu
getent passwd pm-tunnel >/dev/null || sudo useradd -m -s /usr/sbin/nologin pm-tunnel
sudo install -d -o root -g root -m 0755 /home/pm-tunnel /home/pm-tunnel/.ssh'
ssh -o BatchMode=yes huawei 'cat /home/tunnel/.ssh/id_ed25519_tunnel.pub' | awk '{print "restrict,port-forwarding,permitlisten=\"127.0.0.1:9101\",command=\"/bin/false\"",$1,$2,$3}' |
  ssh -o BatchMode=yes aws-web 'set -eu
f=/home/pm-tunnel/.ssh/authorized_keys
if sudo test -f "$f"; then sudo cp -p "$f" "$f.backup.$(date +%s)"; fi
IFS= read -r entry
if ! sudo grep -Fqx -- "$entry" "$f" 2>/dev/null; then printf "%s\n" "$entry" | sudo tee -a "$f" >/dev/null; fi
sudo chmod 0644 "$f"'
ssh -o BatchMode=yes aws-web 'sudo tee /etc/ssh/sshd_config.d/70-proteinmind-tunnel.conf >/dev/null && sudo sshd -t && sudo systemctl reload ssh' < aws-tunnel-sshd.conf
ssh -o BatchMode=yes huawei 'cat >/etc/systemd/system/pi-tunnel.service && systemctl daemon-reload && systemctl enable --now pi-tunnel' < pi-tunnel.service
