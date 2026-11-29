# Huawei 账号聊天与恢复

AWS 网关使用桥接 Bearer 和 X-PM-User 调用华为回环服务。华为单 worker 维护运行槽位。账号会话、消息与用量存于 `/var/lib/pi-bridge/accounts/chat.db`（pibridge，0600）。模型使用独立的随机 Pi 会话 ID。每账号最多每十分钟 5 次、滚动 24 小时 20 次，每个会话最多 30 轮、累计 20,000 个输入字符，每条最多 4,000 字符。服务启动将未结束的回合标为 interrupted，保留上次检查点的数据。每天 03:20（上海时间）清理过期聊天和限流记录，回合与不活跃的会话保留 90 天。

切换后 AWS 在线库 `/srv/proteinmind/data/proteinmind.db` 仅包含 `submissions`（申请）和 `rate_events`（限流）。AWS 切换前的整库备份在 `/root/pm-before-accounts/legacy-gateway.db`，由 root 持有，权限 0600。

旧访问码会话的归属无法从数据库核实。独立归档 `/var/lib/pi-bridge/legacy/chat.db` 由 root 持有，权限 0600。网关账号接口只查询账号数据库。需要刷新旧归档时，先停止旧写入并等待旧流结束，然后在受信任的工作站执行下列管道。源库保持只读，目标归档在检查表、行关联及 SQLite 完整性后原子替换。传输经过两端已认证的 SSH，工作站只转发标准流。

```sh
set -o pipefail
ssh aws-web 'sudo python3 /usr/local/libexec/pm-export-chat.py export /root/pm-before-accounts/legacy-gateway.db' |
  ssh huawei 'flock /var/lib/pi-bridge/accounts/runs.lock python3 /usr/local/libexec/legacy-chat-archive.py receive /var/lib/pi-bridge/legacy/chat.db'
```

## 离机加密备份

华为 `pm-chat-snapshot.timer` 每天 02:35（上海时间）执行。快照等待 Pi 回合释放运行锁，使用 SQLite 在线备份，再将账号库、旧聊天归档、Pi 会话文件及 ppb 回执打包，经 OpenSSL CMS AES-256-GCM 与 RSA-4096 收件人公钥加密。目录 `/run` 暂存账号库，完成后自动清理。华为仅保留最新加密快照 `/var/lib/pi-bridge/backup/latest.cms`。AWS 的 `pm-chat-fetch.timer` 每天 03:05 使用专用凭据，通过既有的本地桥接隧道下载快照至 `/var/backups/proteinmind-chat/`，保留 7 天。恢复 SSH 登录权限和反向隧道限制使用原有配置。

| 位置 | 用途 |
| --- | --- |
| 工作站 `~/.local/share/proteinmind-chat-recovery/recovery.pem` | 0600 恢复私钥，建议由运维保存在受保护的异地密钥库 |
| 工作站 `~/.local/share/proteinmind-chat-recovery/recipient.pem`，华为 `/etc/pi-bridge/backup-recipient.pem` | 公开收件人证书 |
| 华为 `/etc/pi-bridge/backup.env`，AWS `/etc/proteinmind-chat-backup.env` | root 0600 下载凭据 |
| 华为 `/etc/pi-bridge/bridge.env` | 既有桥接凭据，与备份下载凭据独立 |

强制生成快照与执行恢复演练：

```sh
set -o pipefail
ssh huawei 'systemctl start pm-chat-snapshot && systemctl show -p Result pm-chat-snapshot'
ssh aws-web 'sudo systemctl start pm-chat-fetch && systemctl show -p Result pm-chat-fetch'
ssh aws-web 'sudo ls -t /var/backups/proteinmind-chat'
# 将下面的时间戳替换为刚生成的实际文件名；使用支持 sqlite3.deserialize 的 Python 3.11+。
ssh aws-web 'sudo cat /var/backups/proteinmind-chat/YYYYMMDDTHHMMSSZ.cms' |
  openssl cms -decrypt -binary -inform DER -inkey "$HOME/.local/share/proteinmind-chat-recovery/recovery.pem" |
  python3 deploy/huawei/check-chat-restore.py
```

恢复演练在内存中打开账号和旧库，验证 SQLite 完整性、外键和预期消息表，并报告行数。实际恢复时，运维需选定归档、保存现存数据、关闭聊天入口并等现有回合完成、停止 pi-bridge，然后通过受信任的 SSH 将解密流直接送到替换华为主机 root 私有的暂存目录。先验证完整加密流的退出状态及恢复演练，再逐项安装。账号库归 pibridge:pibridge，旧库归 root:root，两个文件均 0600。Pi JSONL 放回 `/var/lib/pi-bridge/sessions`，归 piagent:piagent，0600。回执归属匹配 pm-ppb.service 的 StateDirectory，放回 `/var/lib/pm-ppb/`。启动 pi-bridge，验证健康检查、账号隔离和历史回合后恢复网关入口。

## 在替换主机配置定时器

使用本仓库的对应版本，先完成华为桥接、Pi、ppb 与反向隧道的安装。将离线保存的公开证书放到华为 root 的 `/root/backup-recipient.pem`，并恢复或重建两端下载凭据。恢复已有部署时，使用已核实的剩余主机凭据；轮换凭据时需同时更新两端。以下主机命令在仓库根目录以 root 执行。已有同名快照、数据库或凭据时保留现有文件。替换数据文件后再启动桥接与定时器。

华为端：

```sh
set -eu
umask 077
install -d -m 0700 -o pibridge -g pibridge /var/lib/pi-bridge/accounts
install -d -m 0700 /var/lib/pi-bridge/legacy
install -d -m 0750 -o root -g pibridge /var/lib/pi-bridge/backup
install -d -m 0755 /usr/local/libexec
install -m 0644 /root/backup-recipient.pem /etc/pi-bridge/backup-recipient.pem
for script in create-chat-backup.py expire-chat.py legacy-chat-archive.py; do
  install -m 0644 "deploy/huawei/$script" "/usr/local/libexec/$script"
done
for job in snapshot retention; do
  for kind in service timer; do
    install -m 0644 "deploy/huawei/pm-chat-$job.$kind" "/etc/systemd/system/pm-chat-$job.$kind"
  done
done
# 首次配置下载凭据。在替换主机恢复相同凭据时，先通过受信任 SSH 传入 0600 的 backup.env。
if [ ! -e /etc/pi-bridge/backup.env ]; then
  python3 -c 'from pathlib import Path; import secrets; Path("/etc/pi-bridge/backup.env").write_text("CHAT_BACKUP_TOKEN="+secrets.token_hex(32)+"\n")'
fi
chown root:root /etc/pi-bridge/backup.env
chmod 0600 /etc/pi-bridge/backup.env
systemctl daemon-reload
# 基础部署已安装仓库内的 pi-bridge.service，加载 bridge.env 与 backup.env。
# 在恢复数据和结束活动回合后执行：
systemctl restart pi-bridge
systemctl start pm-chat-snapshot pm-chat-retention
systemctl enable --now pm-chat-snapshot.timer pm-chat-retention.timer pi-cleanup.timer
```

从工作站通过已认证的 SSH 将下载凭据同步到 AWS。该管道直接写入 root 的 0600 文件：

```sh
set -o pipefail
ssh huawei 'cat /etc/pi-bridge/backup.env' |
  ssh aws-web 'sudo install -m 0600 -o root -g root /dev/stdin /etc/proteinmind-chat-backup.env'
```

AWS 端：

```sh
set -eu
install -d -m 0700 /var/backups/proteinmind-chat
install -d -m 0755 /usr/local/libexec
install -m 0644 deploy/huawei/fetch-chat-backup.py /usr/local/libexec/fetch-chat-backup.py
install -m 0644 deploy/huawei/legacy-chat-archive.py /usr/local/libexec/pm-export-chat.py
for kind in service timer; do
  install -m 0644 "deploy/huawei/pm-chat-fetch.$kind" "/etc/systemd/system/pm-chat-fetch.$kind"
done
systemctl daemon-reload
systemctl start pm-chat-fetch
systemctl enable --now pm-chat-fetch.timer
```

在两台主机分别用 `systemctl list-timers 'pm-chat-*'` 核实下次运行时间，再按上面的离机恢复演练核实 AWS 归档可解密。2026-11-28 上线后的实际演练从 AWS 时间戳为 `20261128T111111Z` 的快照中恢复了 1 个账号会话、2 条账号消息、6 个旧会话及 18 条旧消息，两个库的完整性和外键检查均通过。
