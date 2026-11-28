# ProteinMind Scientist 运行手册

## 访问站点

首页和申请表在 https://proteinmind.cn/ ，www 子域名同样提供 HTTPS。访客可切换中英文并浏览静态场景。输入访问码后，工具活动、回答和历史记录来自真实 Pi。访问码与会话 ID 保存在浏览器当前标签的 sessionStorage 中。关闭标签会清除浏览器的会话入口。

管理员在自己的可信终端运行以下命令取得访问码，然后私下交给已批准的用户。生产访问码、管理员 token、模型密钥、桥接令牌都不应出现在工单、Git 和聊天记录里。

```sh
ssh aws-web 'sudo cat /root/proteinmind-access-code'
```

## DNS、TLS 与服务

根域名和 www 的 A 记录均为 DNS only，指向 18.212.118.211。公开接口由 AWS nginx 提供，FastAPI 监听 127.0.0.1:8010。Certbot 用 webroot 接受 HTTP-01 验证并自动续期。变更 DNS 后同时检查 A、AAAA 和两个主机名的证书。现有其他虚拟主机使用自己的配置。

```sh
curl -fsS https://proteinmind.cn/api/health
ssh aws-web 'sudo nginx -t && systemctl is-active nginx proteinmind-api'
ssh aws-web 'sudo certbot certificates --cert-name proteinmind.cn; systemctl list-timers --all | grep certbot'
ssh huawei 'systemctl is-active pi-tunnel pi-bridge pi-model-proxy pm-ppb.socket; ss -lnt | grep -E ":(9101|9200) "'
ssh aws-web 'ss -lnt | grep -E ":(8010|9101) "'
```

AWS 的反向转发端口只绑定 127.0.0.1。隧道的专用 AWS 用户是 pm-tunnel。sshd 为该用户设置 remote-only forwarding、PermitListen、PermitOpen none 和 MaxSessions 0，不能创建登录会话。华为机只信任通过已认证 AWS 管理连接取得的 SSH 主机公钥。重建隧道时在有两台主机管理权限的工作站执行 `bash deploy/huawei/setup-tunnel.sh`。

华为的 pi-bridge 作为 pibridge 接收 Bearer 鉴权请求，通过 sudo 精确调用 pi-web-run。Pi 作为 piagent 运行，只注册 host_status 和 ppb_api。真实 AutoDL key 在华为 /etc/pi-proxy/env，Pi 使用本地代理客户端标识。模型请求由 127.0.0.1:9200 统一计量。调用预算默认每日 2,000,000 tokens、500 次上游调用，按上海日期换日。调整 DAILY_TOKEN_BUDGET 和 DAILY_REQUEST_BUDGET 后重启 pi-model-proxy。未知实际用量时保留预留额度，避免中断绕过限制。

## ppb 和运行权限

Pi 可以读取运行中服务、负载、内存和根盘用量。ppb 工具通过 Unix 套接字访问独立凭据服务，可查健康、提交固定的腺苷酸激酶构象任务（4AKE、1AKE，链 A）、读取本会话任务的状态和结果摘要。不同会话分别持有提交记录，ppb 会复用相同结构的计算缓存。结果中的 RMSD 单位是 Å。网页没有任意 shell、文件上传、任意 PDB 任务入口或 venus-mcp。第一版使用 Unix 用户与固定工具隔离，没有容器沙箱。

`/etc/pi-bridge/ppb.basic` 为 root 的 0600 文件，由 systemd LoadCredential 提供给 pm-ppb.service。避免把凭据复制给 piagent。健康接口允许匿名，需用受保护的 ppb 根页验证认证。新增 ppb 账号时在备份后原位追加 htpasswd，保留 bind mount 的 inode，只 reload ppb-nginx-1。安装脚本会保留已有条目。原用户的登录测试需要原密码或来自该用户的成功请求记录。

## 部署和故障定位

部署源为本分支的工作树。升级前在两台主机分别备份已部署的代码和配置。AWS 保留数据库、运行环境、root 凭据与备份目录。华为保留 /etc/pi-proxy、/etc/pi-bridge、模型预算账本和 Pi 会话。不要把生产环境文件同步回仓库。

1. 在华为机以 root 把源码置于 /root/proteinmind-build，先配置 /etc/pi-proxy/env（0600 root），包含 AUTODL_API_KEY 和与 Pi 配置匹配的 PROXY_CLIENT_KEY。运行 deploy/huawei/install-huawei.sh 后运行 NPM_CONFIG_REGISTRY=https://registry.npmmirror.com bash deploy/huawei/install-node-pi.sh。更换 Node 或 Pi 版本前需一起更新安装路径、包装器和健康探针，验证版本、校验和、stdin 输入、会话恢复及取消，再更新生产版本。
2. 运行 python3 deploy/huawei/setup-ppb.py，启用 pm-ppb.socket、pi-cleanup.timer；检查 pi-cleanup.service 能成功结束。安装 autossh 并从工作站运行 setup-tunnel.sh，然后启动 pi-bridge。
3. 在 AWS 上传受信任的发布目录，以 root 执行 deploy/aws/deploy-aws.sh。桥接 token 经 SSH 管道传入标准输入，去掉 BRIDGE_TOKEN= 前缀。脚本保留已生成的生产密钥。AWS 使用从 cv 环境提取的私有 Python 3.12.15 运行时，应用以单 worker 运行。先验证本机鉴权、表单和真实工具流，再通过下述开关开放公网聊天。
4. 临时维护聊天时删除 /etc/nginx/proteinmind-chat-enabled，恢复时用 sudo touch 创建该空文件。静态页和表单仍可用。脚本变更 nginx 时先执行 nginx -t，再 reload。模型或权限异常时保留网站服务，仅关闭聊天并检查本机代理、桥接和隧道。
5. 逐项检查 systemctl status 和 journalctl -u UNIT --since '10 min ago'。华为桥接 /health 需要 Bearer，AWS /api/health 返回数据库和桥接摘要。管理员请求通过请求头发送凭据，不把秘密放入 URL、命令参数或诊断输出。重启顺序可用华为 pi-model-proxy、pi-bridge、pi-tunnel，再重启 AWS proteinmind-api。已开始的回答会中断。

## 申请、备份和恢复

管理员 API 支持 GET /api/admin/submissions?format=csv 和 GET /api/admin/chats。使用服务端 .env 中的 ADMIN_TOKEN 通过 Authorization Bearer 调用。本机回环导出示例可将结果直接保存为只允许本人读取的文件。

```sh
umask 077
ssh aws-web 'sudo python3 -' > submissions.csv <<'PY'
from pathlib import Path
from urllib.request import Request, urlopen
import sys
env = dict(line.split("=", 1) for line in Path("/srv/proteinmind/.env").read_text().splitlines() if line)
req = Request("http://127.0.0.1:8010/api/admin/submissions?format=csv",
              headers={"Authorization": "Bearer " + env["ADMIN_TOKEN"]})
with urlopen(req, timeout=15) as response:
    sys.stdout.buffer.write(response.read())
PY
```

AWS 每日 03:30（上海时间）备份 SQLite、.env 和 nginx 配置到 /srv/proteinmind/backups，保留 7 天。03:45 执行数据库清理，聊天保留 90 天，限流记录保留 7 天。申请记录长期保留。华为 Pi 会话保留 30 天，workspace/tmp 保留 7 天。

```sh
ssh aws-web 'sudo systemctl start proteinmind-backup; systemctl list-timers "proteinmind-*"'
ssh huawei 'systemctl list-timers pi-cleanup.timer'
```

恢复时先在 root 的 0700 临时目录解包所选归档，使用 SQLite PRAGMA integrity_check 核对快照，并核对配置文件权限。确认选定快照后关闭聊天、停止 API、另存当前数据库及其 -wal/-shm，将快照以 0600 proteinmind:proteinmind 安装到 data/proteinmind.db。根据需要恢复 .env（0600 root）和 nginx 配置。nginx -t 通过后 reload，启动 API，检查申请、会话和域名，再开放聊天。归档包含生产密钥，访问权限等同于 .env。根盘故障时需另有离机备份；当前定时器写入本机。

## 轮换

- 网页访问码由随机值、独立 salt 和 scrypt 派生值组成。以 root 在 AWS 使用 app.security.hash_access_code 计算新的 hash/salt，原子替换 .env 内两项和 /root/proteinmind-access-code，权限保持 0600。重启 proteinmind-api，并验证旧码失效、新码解锁。管理员 token 同样用随机值替换后重启 API。
- 轮换桥接令牌前关闭公网聊天，在华为生成随机新值，以 0600 原子替换 /etc/pi-bridge/bridge.env。通过两个已认证 SSH 连接管道更新 AWS .env 的 BRIDGE_TOKEN 唯一条目，再重启桥接与 API。两端恢复健康后开放聊天。
- 轮换 AutoDL key 时仅在华为修改 /etc/pi-proxy/env，重启 pi-model-proxy 并用普通 Pi 回合验证。ppb 密码轮换需同步更新凭据文件和 nginx bind mount 内同一用户的哈希，然后 reload ppb nginx 并 restart pm-ppb.service。不要重启 ppb 应用。

## 2026-11-28 上线验收

- 两个域名通过公网 HTTPS 验证，HTTP 自动跳转。公网 Chrome 提交表单后显示确认消息，运营导出包含对应 SQLite 记录。两条明确标记的测试申请均已归档。
- 公网浏览器完成访问码解锁、调用 host_status 与刷新恢复历史。通过同一 HTTPS 接口实测多轮记忆、ppb 提交与取结果。显式停止时保存了 732 个字符，断开连接时保存了 26 个字符，状态均为 interrupted。
- 未认证的聊天、取消、历史和桥接健康请求返回 401。同一测试 IP 连续五次输错码后，第六次返回 429。用独立额度文件测试预算耗尽及并发，保留生产预算。华为向 AWS 公网实测 8010、9101、9200 均不可连接；华为服务只监听回环地址。
- 一次真实 Pi 请求的唯一标记未出现在 argv 与 sudo 日志中。原 ppb 用户与新增账号均在受保护的页面返回 200；ppb-app-1 的启动时间和零重启计数与部署前相同。
- 同时重启华为模型代理、桥接和反向隧道，并重启 AWS API，19.49 秒后通过公网 HTTPS 收到真实模型回复 OK。运行了 62 项自动化测试，另有 320px、375px 的移动端检查。备份已在隔离目录还原并通过 SQLite 完整性检查。
- 站点建立初期曾沿用 AWS nginx 的共享访问日志，完成配置后该虚拟主机关闭原始 IP 日志。共享历史日志保留原状。
