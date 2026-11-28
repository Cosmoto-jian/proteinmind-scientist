# SDD ledger — plan: /tmp/proteinmind-inspect/docs/superpowers/plans/2026-11-28-proteinmind-pi-chat.md

Spec: /tmp/proteinmind-inspect/docs/superpowers/specs/2026-11-28-proteinmind-pi-chat-design.md
Branch: feat/proteinmind-pi-chat (created from main 0660d72; no commits unless the user asks)
Workspace: /tmp/proteinmind-inspect/.superpowers/sdd/2026-11-28-proteinmind-pi-chat

Pre-flight shared interfaces:
- Task 1 → Tasks 2/3/5: conftest `settings`, `client`, `db` fixtures; Task 1 defines all three; matches.
- Task 3 → Task 5: `hash_access_code` / `verify_access_code`; Task 5 test uses hash; matches.
- Task 4 → Task 5: `BridgeClient.stream/cancel/health`; Task 5 `stream_chat(..., bridge)` and `app.state.bridge`; matches.
- Task 7 → Task 10: proxy optional `client_key`; Task 10 curl uses `pi-local-client-key`. Ruling: set `PROXY_CLIENT_KEY=pi-local-client-key` in `/etc/pi-proxy/env` and the same dummy in Pi `models.json`; if wrong, the Pi gets 401 and chat fails until the two values match.
- Task 8 → Task 11: `BRIDGE_TOKEN` in `/etc/pi-bridge/bridge.env`; Task 11 health and Task 12 `.env` use the same value; matches.
- Task 9 → Task 10: Node path `/opt/node-v22.23.5`; wrapper and install script use it; matches.
- Task 5 → Task 13: SSE events `meta,text,tool,status,usage,error,done`; frontend parser; matches.
- Task 1 → Task 12: package `app.main:app`, deployed at `/srv/proteinmind/src/app`; matches.

Setup rulings:
- Ruling: use a feature branch in the existing scratch clone instead of a separate worktree — the plan/spec are untracked in this clone and a worktree would orphan them; cost: no worktree isolation, but the branch is separate from `main` and no push/merge happens.
Task 1: complete (tests: pytest app/tests -q → 2 passed; 1 third-party Starlette/httpx deprecation warning; no commit per user instruction)
Task 2: complete (tests: pytest app/tests -q → 7 passed; third-party deprecation warning only; no commit)
Task 3: complete (tests: pytest app/tests -q → 10 passed; no commit)
Task 4: complete (tests: pytest app/tests -q → 14 passed; no commit)
Task 5: complete (tests: pytest app/tests -q → 23 passed; includes stream persistence, history auth, cancel endpoint, disconnect/interrupted, turn/message/session-id limits, same-session 409; no commit)
Task 6: complete (tests: pytest app/tests -q → 25 passed; admin auth + JSON/CSV + chats; no commit)
Task 7: complete (tests: cd agent/pi-model-proxy && python -m pytest tests -q → 8 passed; proxy auth/model cap/budget/non-stream/streaming; no commit)
Task 8: complete (tests: cd agent/pi-bridge && python -m pytest tests -q → 12 passed; runner event mapping, timeout/nonzero/redaction, bridge auth/session/message limits/busy/cancel/health; no commit)
Task 9: complete (tests: bash -n agent/pi-web-run agent/ppb-api deploy/huawei/*.sh → SYNTAX_OK; agent/pi-web-run bad/sid → exit 2; ppb-api mock auth server → GET/POST 200; no commit)
Task 9: Ruling: install-huawei generates /etc/pi-bridge/bridge.env with a random BRIDGE_TOKEN when absent (never printed) because the unit cannot start without it; Task 11 reuses it — cost if wrong: token rotation must update both huawei env and aws-web .env.
Task 9: Ruling: install-huawei enables pi-bridge but starts only pi-model-proxy; Task 11 starts the bridge after the tunnel key exists — cost if wrong: bridge is not running until Task 11.

2026-11-28 production handoff continuation:
- Ruling: both DNS names already resolved to 18.212.118.211. AWS serves the existing homepage immediately with valid two-name TLS, while a maintenance switch gates chat until live validation.
- Ruling: a piagent-owned Basic Auth file and generic read/bash tools would violate the required boundary. Dedicated socket broker receives credentials via systemd LoadCredential; Pi has only fixed host_status/ppb_api tools. The public compute workflow accepts the 4AKE/1AKE chain A example, not arbitrary protein targets. Each chat holds its own receipt.
- Ruling: dedicated pm-tunnel AWS account with sshd remote-only forwarding, MaxSessions=0 and restricted listen address. Host key is transported through the established AWS SSH connection.
- Task 10: Node v22.23.5 / Pi 1.6.1 installed; real AutoDL response OK + agent_settled; real host_status returned running services. ppb protected root authenticated, real job 598fd1124adb76f6 completed; 214 matched, RMSD 7.131 Å, 41.2 s. Prior htpasswd bytes preserved. Original ppb-app-1 StartedAt 2026-10-18T07:05:14.323276279Z, RestartCount 0.
- Task 11: tunnel/bridge loopback live on 9101, proxy on 9200, health unauthorized 401 and authorized 200 with versions/model. Through the tunnel verified a real Pi run with host_status start/end and nonempty assistant reply.
- Task 12: both HTTPS names and HTTP redirects verified externally. AWS production Python 3.12.15 from private cv runtime; public assets 200, SQLite + authenticated bridge health OK. Tested first root-only archive via separate restore and integrity check; backup and retention timers are active. During initial publication nginx briefly inherited the shared access log; this vhost now suppresses raw-IP access logging. Historical shared logs were not modified.
- Task 13: real Chrome on public site submitted an application and displayed its success state; verified SQLite row with 64-char IP HMAC and admin CSV (two labelled acceptance applications archived). Live browser unlock, host_status tool streaming and refreshed history passed. Local mock browser verified stop, language change and 320/375px widths; live 375px check passed.
- Task 14: Public HTTPS real Pi multi-turn recall Amber7 and ppb submit/result verified. Explicit cancel persisted 732 characters as interrupted. Network disconnect persisted 26 characters as interrupted. Five failed unlocks then 429, absent code on stream/history/cancel 401; chat burst limit 429 observed. Proxy cap and simultaneous reservations exercised on isolated budgets. Credentials absent in observed argv/sudo journal; service user denied Docker and secret files. From Huawei, AWS 22/80/443 reachable, 8010/9101/9200 unreachable; service listeners bind loopback.
- Original ppb account authenticated HTTP 200 with a one-use privately supplied password; new piagent account also authenticated on a protected route. Existing ppb application StartedAt and zero restarts preserved. Model exhausted the per-response output limit in one acceptance run with zero visible text; now mapped to OUTPUT_LIMIT with a bilingual UI message and regression.
- Coordinated restart of pi-model-proxy, pi-bridge, pi-tunnel and proteinmind-api recovered a real public HTTPS reply OK in 19.49 s. All 62 automated tests pass (31 app, 17 bridge, 14 proxy); dependency deprecation warnings only. Runbook: deploy/runbook.md. No commit or push.
