# ProteinMind Scientist Pi Chat Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Deploy the ProteinMind Scientist static site as a FastAPI + SQLite service on aws-web, with a public submission form and an access-code-gated chat that streams from a real Pi 1.6.1 agent running on huawei, which can operate ppb and inspect the host read-only.

**Architecture:** huawei runs Pi behind a small `pi-bridge`; a separate `pi-model-proxy` hides the AutoDL key and enforces the global budget. huawei initiates a restricted reverse SSH tunnel to aws-web. aws-web runs FastAPI, SQLite, nginx and certbot; its chat endpoint proxies SSE to `127.0.0.1:9101` and persists messages.

**Tech Stack:** Python 3.12, FastAPI, uvicorn, httpx, SQLite (stdlib), pytest; Node 22.23.5, `@earendil-works/pi-coding-agent@1.6.1`; nginx, systemd, certbot, autossh; vanilla JS/CSS.

**Spec:** `docs/superpowers/specs/2026-11-28-proteinmind-pi-chat-design.md`

## Global Constraints

- Node 22.23.5 installed at `/opt/node-v22.23.5`; Pi pinned to `1.6.1`; do not auto-update either.
- AutoDL upstream: `https://www.autodl.art/api/v1`, model `DeepSeek-V4.1-Flash-1017`. The key is already in huawei `/etc/pi-proxy/env`; never print, copy into the repo, or pass to Pi.
- Ports: aws-web FastAPI `127.0.0.1:8010`; huawei bridge `127.0.0.1:9101`; huawei model proxy `127.0.0.1:9200`. Nothing else binds publicly.
- aws-web paths: `/srv/proteinmind/src` (repo code), `/srv/proteinmind/static`, `/srv/proteinmind/data/proteinmind.db`, `/srv/proteinmind/.venv`, `/srv/proteinmind/.env`.
- huawei paths: `/opt/pi-bridge`, `/opt/pi-proxy`, `/etc/pi-bridge`, `/etc/pi-proxy`, `/srv/pi-workspace`, `/var/lib/pi-bridge/sessions`, `/var/lib/pi-proxy/usage.json`.
- huawei users: `piagent` (Pi), `pibridge` (bridge), `piproxy` (model proxy), `tunnel` (autossh). Only `piagent` has a login shell; none has sudo except the single `pibridge → piagent /usr/local/bin/pi-web-run` rule.
- Secrets: `/srv/proteinmind/.env` 0600 `proteinmind`; `/etc/pi-bridge/bridge.env` 0600 root; `/etc/pi-proxy/env` 0600 root; `/srv/pi-workspace/.ppb-auth` 0600 `piagent`. No secrets in git, logs, SSE, or chat.
- All `/api/chat/*` require `X-Access-Code`; session id alone is not a capability. Access code and session id live in `sessionStorage`, not `localStorage`/cookies.
- Prompt travels bridge → sudo child stdin → Pi stdin; never in argv, sudo auth.log, or `ps`.
- Streaming is request-scoped: browser refresh/close cancels the Pi run; aws-web stores the partial assistant message as `interrupted`. No background replay in v1.
- The `pi-model-proxy` is the only authoritative global token/request budget counter. aws-web only enforces per-IP/session/message limits.
- ppb htpasswd is a bind mount; add a `piagent` user and reload nginx only. Do not change compose, restart `ppb-app-1`, or edit `/opt/ppb/src`.
- Domain/TLS: `proteinmind.cn` and `www` A records already point to `18.212.118.211`; use DNS-only + Let's Encrypt. Do not enable Cloudflare proxy in v1.
- Do not commit or push unless the user asks. If the user asks, create a feature branch first; never commit `.env`, keys, session files, or generated data.
- Every task ends with its tests passing; deployment tasks end with the named curl/command showing the expected output.

## Review Focus

1. **Browser disconnect during a stream** — aws-web must cancel the upstream Pi run and persist the partial assistant message as `interrupted`, not leave an orphan Pi process or billable completion. Test in Task 5.
2. **Chat auth** — history and cancel must reject requests without the access code; a session id leaked from a log must be useless. Test in Task 5.
3. **Prompt confidentiality** — the message must not appear in the bridge's `sudo` command line, sudo auth.log, or `ps`. Test in Task 8 by asserting the message is absent from the spawned argv.
4. **Model key isolation** — Pi's environment and readable files must never contain `AUTODL_API_KEY`; only `piproxy` holds it. Verify in Task 10.
5. **ppb auth durability** — adding `piagent` to the bind-mounted htpasswd and reloading nginx must keep existing ppb users working and must not restart `ppb-app-1`. Verify in Task 10.

---

### Task 1: Backend scaffold, settings, SQLite schema, health

**Files:**
- Create: `app/__init__.py`, `app/config.py`, `app/db.py`, `app/main.py`, `app/tests/conftest.py`, `app/tests/test_health.py`, `app/requirements.txt`, `.env.example`, `.gitignore`
- Test: `app/tests/test_health.py`

**Interfaces:**
- `Settings` dataclass with `db_path: Path`, `static_dir: Path`, `access_code_hash: str`, `access_code_salt: str`, `admin_token: str`, `bridge_url: str`, `bridge_token: str`, `ip_hash_salt: str`, `allowed_origins: tuple[str, ...]`, `serve_static: bool`. `Settings.from_env() -> Settings`.
- `connect_db(path: Path) -> sqlite3.Connection`; `init_db(conn) -> None`.
- `create_app(settings: Settings | None = None) -> FastAPI`; stores settings in `app.state.settings`.
- `GET /api/health` → `{"status":"ok","db":"ok"}`; 503 with `{"status":"error","db":"..."}` on DB failure.

- [ ] **Step 1: Write the failing tests**

```python
# app/tests/test_health.py
from fastapi.testclient import TestClient
from app.config import Settings
from app.main import create_app


def test_health_ok(tmp_path):
    s = Settings.from_env()
    s.db_path = tmp_path / "test.db"
    s.static_dir = tmp_path / "static"
    app = create_app(s)
    with TestClient(app) as c:
        r = c.get("/api/health")
    assert r.status_code == 200
    assert r.json() == {"status": "ok", "db": "ok"}


def test_schema_tables(tmp_path):
    import sqlite3
    from app.db import connect_db, init_db
    conn = connect_db(tmp_path / "test.db")
    init_db(conn)
    names = {r[0] for r in conn.execute("select name from sqlite_master where type='table'")}
    assert {"submissions", "chat_sessions", "chat_messages", "rate_events"} <= names
    cols = {r[1] for r in conn.execute("pragma table_info(chat_messages)")}
    assert "status" in cols
    cols = {r[1] for r in conn.execute("pragma table_info(chat_sessions)")}
    assert "input_chars" in cols
```

`app/tests/conftest.py` provides the shared fixtures every later task uses:
```python
import pytest
from fastapi.testclient import TestClient
from app.config import Settings
from app.db import connect_db, init_db
from app.main import create_app


@pytest.fixture
def settings(tmp_path):
    s = Settings.from_env()
    s.db_path = tmp_path / "test.db"
    s.static_dir = tmp_path / "static"
    s.allowed_origins = ("https://proteinmind.cn", "https://www.proteinmind.cn")
    s.access_code_salt = "00" * 16
    s.access_code_hash = "0" * 64
    s.admin_token = "test-admin"
    s.bridge_url = "http://bridge"
    s.bridge_token = "test-bridge"
    s.ip_hash_salt = "test-ip-salt"
    return s


@pytest.fixture
def app(settings):
    return create_app(settings)


@pytest.fixture
def client(app):
    with TestClient(app) as c:
        yield c


@pytest.fixture
def db(settings):
    conn = connect_db(settings.db_path)
    init_db(conn)
    yield conn
    conn.close()
```

`.gitignore`:
```
.venv/
.venv-test/
__pycache__/
*.pyc
.env
*.db
*.db-*
.pytest_cache/
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `python -m pytest app/tests/test_health.py -q`\
Expected: FAIL (module `app.config` missing).

- [ ] **Step 3: Implement settings, DB, app**

`app/db.py` schema (exact):
```sql
create table if not exists submissions(
  id integer primary key autoincrement, created_at text not null,
  name text not null, email text not null, organization text,
  role text, interest text, message text, consent integer not null,
  ip_hash text not null, user_agent text, referer text,
  status text not null default 'new');
create table if not exists chat_sessions(
  id text primary key, created_at text not null, last_active_at text not null,
  ip_hash text not null, turns integer not null default 0,
  input_chars integer not null default 0, status text not null default 'active');
create table if not exists chat_messages(
  id integer primary key autoincrement, session_id text not null,
  role text not null, content text not null, tool_log_json text,
  status text not null, created_at text not null,
  input_tokens integer not null default 0, output_tokens integer not null default 0,
  cost real not null default 0);
create table if not exists rate_events(
  id integer primary key autoincrement, kind text not null,
  key_hash text not null, created_at text not null);
create index if not exists idx_rate on rate_events(kind, key_hash, created_at);
create index if not exists idx_msg_session on chat_messages(session_id, created_at);
```
`connect_db` sets `row_factory=sqlite3.Row`, `PRAGMA journal_mode=WAL`, `PRAGMA foreign_keys=ON`, `PRAGMA busy_timeout=5000`. `init_db` executes the script and commits.

`app/requirements.txt`:
```
fastapi>=0.115,<1
uvicorn[standard]>=0.30,<1
httpx>=0.27,<1
pydantic>=2.9,<3
email-validator>=2.0,<3
python-dotenv>=1.0,<2
```
Test deps (installed separately): `pytest>=8,<9`, `pytest-asyncio>=0.24,<1`.

`Settings.from_env()` reads `DB_PATH`, `STATIC_DIR`, `CHAT_ACCESS_CODE_HASH`, `CHAT_ACCESS_CODE_SALT`, `ADMIN_TOKEN`, `BRIDGE_URL`, `BRIDGE_TOKEN`, `IP_HASH_SALT`, `ALLOWED_ORIGINS` (comma-separated), `SERVE_STATIC`. `create_app` initializes the DB on startup. `GET /api/health` runs `select 1`.

- [ ] **Step 4: Run tests to verify they pass**

Run: `python -m pytest app/tests/test_health.py -q`\
Expected: `2 passed`.

- [ ] **Step 5: Checkpoint**

Run: `python -m pytest app/tests -q`; leave changes uncommitted.

---

### Task 2: Public submissions API with validation, honeypot, rate limit

**Files:**
- Create: `app/security.py`, `app/schemas.py`
- Modify: `app/main.py`
- Test: `app/tests/test_submissions.py`

**Interfaces:**
- `hash_ip(ip: str, salt: str) -> str` → `hmac.new(salt.encode(), ip.encode(), hashlib.sha256).hexdigest()`.
- `enforce_rate_limit(conn, kind: str, key_hash: str, limit: int, window_seconds: int) -> None` raises `fastapi.HTTPException(429, detail={"error":"rate_limited","code":"RATE_LIMITED"})`; inserts a row when allowed.
- `SubmissionIn` Pydantic model: `name` 1–80, `email` `EmailStr`, `organization` ≤120, `role` ≤40, `interest` ≤40, `message` ≤1000, `consent: bool`, `website: str = ""` (honeypot).
- `POST /api/submissions` → `{"ok": true, "id": <int>}`.

- [ ] **Step 1: Write the failing tests**

```python
# app/tests/test_submissions.py
from fastapi.testclient import TestClient


def valid(**kw):
    base = {"name": "Ada", "email": "ada@example.com", "consent": True,
            "organization": "Lab", "role": "PI", "interest": "dynamics",
            "message": "hello", "website": ""}
    base.update(kw)
    return base


def test_submission_stored(client, db):
    r = client.post("/api/submissions", json=valid(),
                    headers={"X-Real-IP": "203.0.113.9"})
    assert r.status_code == 200 and r.json()["ok"] is True
    row = db.execute("select name,email,consent,ip_hash from submissions").fetchone()
    assert row["name"] == "Ada" and row["consent"] == 1
    assert row["ip_hash"] != "203.0.113.9" and len(row["ip_hash"]) == 64


def test_missing_required(client):
    r = client.post("/api/submissions", json={"name": "Ada"})
    assert r.status_code == 422


def test_honeypot_drops_silently(client, db):
    r = client.post("/api/submissions", json=valid(website="bot"))
    assert r.status_code == 200 and r.json()["ok"] is True
    assert db.execute("select count(*) from submissions").fetchone()[0] == 0


def test_rate_limit(client, db):
    for _ in range(3):
        assert client.post("/api/submissions", json=valid()).status_code == 200
    assert client.post("/api/submissions", json=valid()).status_code == 429


def test_cross_origin_rejected(client):
    r = client.post("/api/submissions", json=valid(), headers={"Origin": "https://evil.example"})
    assert r.status_code == 403
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `python -m pytest app/tests/test_submissions.py -q`\
Expected: FAIL (404 routes).

- [ ] **Step 3: Implement schema validation, IP hash, rate limit, route**

The route resolves the client IP as `X-Real-IP` when present (nginx always sets it; the API binds 127.0.0.1 only), else `request.client.host`. It stores `hash_ip(ip, settings.ip_hash_salt)`, `user_agent[:256]`, `referer[:256]`, `consent`. If `website` is non-empty, return 200 without inserting. Enforce 3 submissions/hour/IP. Add an app middleware: if `Origin` is present and not in `allowed_origins`, return 403.

- [ ] **Step 4: Run tests to verify they pass**

Run: `python -m pytest app/tests/test_submissions.py -q`\
Expected: `5 passed`.

- [ ] **Step 5: Checkpoint**

Run: `python -m pytest app/tests -q`.

---

### Task 3: Access code generation/verification and unlock endpoint

**Files:**
- Modify: `app/security.py`, `app/main.py`
- Test: `app/tests/test_security.py`

**Interfaces:**
- `generate_access_code() -> str` → `secrets.token_urlsafe(9)` (12 chars).
- `hash_access_code(code: str, salt_hex: str) -> str` → `hashlib.scrypt(code.encode(), salt=bytes.fromhex(salt_hex), n=2**14, r=8, p=1, dklen=32).hex()`.
- `verify_access_code(code: str, salt_hex: str, expected_hex: str) -> bool` → `hmac.compare_digest`.
- `require_access_code(request, settings) -> None` raises 401 `{"error":"unauthorized","code":"BAD_ACCESS_CODE"}`.
- CLI: `python -m app.security gen-code` prints three lines: `CODE=...`, `HASH=...`, `SALT=...`.
- `POST /api/chat/unlock` with `X-Access-Code` → `{"ok": true}`; wrong code 401; 5 wrong attempts/10min/IP → 429.

- [ ] **Step 1: Write the failing tests**

```python
# app/tests/test_security.py
from app.security import generate_access_code, hash_access_code, verify_access_code


def test_hash_verify_roundtrip():
    salt = "00" * 16
    code = generate_access_code()
    h = hash_access_code(code, salt)
    assert len(h) == 64
    assert verify_access_code(code, salt, h) is True
    assert verify_access_code(code + "x", salt, h) is False


def test_unlock(client, settings):
    code = "correct-horse-12"
    salt = "11" * 16
    settings.access_code_salt = salt
    settings.access_code_hash = hash_access_code(code, salt)
    assert client.post("/api/chat/unlock", headers={"X-Access-Code": code}).status_code == 200
    assert client.post("/api/chat/unlock", headers={"X-Access-Code": "nope"}).status_code == 401
```

Add a test that 5 wrong codes in 10 minutes return 429 on the 6th.

- [ ] **Step 2: Run to verify failure**

Run: `python -m pytest app/tests/test_security.py -q`\
Expected: FAIL.

- [ ] **Step 3: Implement scrypt, constant-time compare, CLI, unlock route, per-IP attempt limit**

Use `argparse` in `app/security.py` under `if __name__ == "__main__":` for `gen-code`. The unlock route records `kind="unlock"` events keyed by the IP hash and checks 5/600s before verifying; wrong-code attempts record; correct code does not count toward the wrong-attempt limit (record it as `unlock_ok` or skip).

- [ ] **Step 4: Run to verify pass**

Run: `python -m pytest app/tests/test_security.py -q`\
Expected: PASS.

- [ ] **Step 5: Checkpoint**

Run: `python -m pytest app/tests -q`.

---

### Task 4: Bridge HTTP/SSE client

**Files:**
- Create: `app/bridge.py`
- Test: `app/tests/test_bridge.py`

**Interfaces:**
- `class BridgeError(Exception)` with `status: int` and `message: str`.
- `class BridgeClient`:
  - `__init__(self, base_url: str, token: str, transport: httpx.AsyncBaseTransport | None = None)`.
  - `async def stream(self, session_id: str, message: str) -> AsyncIterator[dict]` yields `{"event": str, "data": dict}`.
  - `async def cancel(self, session_id: str) -> None`.
  - `async def health(self) -> dict`.
- `create_bridge_client(settings: Settings) -> BridgeClient` uses `httpx.AsyncClient(timeout=httpx.Timeout(30, read=660))`, base URL `settings.bridge_url`, header `Authorization: Bearer <bridge_token>`.

- [ ] **Step 1: Write the failing tests**

```python
# app/tests/test_bridge.py
import httpx, pytest
from app.bridge import BridgeClient, BridgeError

@pytest.mark.asyncio
async def test_stream_parses_sse():
    def handler(request):
        assert request.headers["authorization"] == "Bearer tok"
        body = b"event: text\ndata: {\"delta\":\"hi\"}\n\nevent: done\ndata: {\"ok\":true}\n\n"
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=body)
    client = BridgeClient("http://bridge", "tok", transport=httpx.MockTransport(handler))
    events = [e async for e in client.stream("sess-1", "hello")]
    assert events == [{"event": "text", "data": {"delta": "hi"}},
                      {"event": "done", "data": {"ok": True}}]


@pytest.mark.asyncio
async def test_stream_raises_on_401():
    client = BridgeClient("http://bridge", "tok",
                          transport=httpx.MockTransport(lambda r: httpx.Response(401)))
    with pytest.raises(BridgeError) as ei:
        async for _ in client.stream("sess-1", "hello"):
            pass
    assert ei.value.status == 401
```

Also test `cancel` sends POST `/v1/chat/cancel` with `{session_id}`.

- [ ] **Step 2: Run to verify failure**

Run: `python -m pytest app/tests/test_bridge.py -q`\
Expected: FAIL.

- [ ] **Step 3: Implement SSE parsing**

Use `client.stream("POST", "/v1/chat/stream", json=...)`, `response.aiter_lines()`. Parse lines: `event:` sets current event; `data:` accumulates; blank line emits `json.loads(data)`. Ignore comment lines starting `:`. On non-2xx, read the body and raise `BridgeError(status, body[:300])`. `cancel` posts and ignores 404 (idempotent). Inject `transport` optional for tests.

- [ ] **Step 4: Run to verify pass**

Run: `python -m pytest app/tests/test_bridge.py -q`\
Expected: PASS.

- [ ] **Step 5: Checkpoint**

Run: `python -m pytest app/tests -q`.

---

### Task 5: Chat stream, history, cancel, persistence, disconnect behavior

**Files:**
- Modify: `app/main.py`, `app/schemas.py`
- Test: `app/tests/test_chat.py`

**Interfaces:**
- `POST /api/chat/stream` headers `X-Access-Code`; body `{"session_id": str | null, "message": str}`; returns `text/event-stream`.
- `POST /api/chat/cancel` headers `X-Access-Code`; body `{"session_id": str}`.
- `GET /api/chat/history` headers `X-Access-Code`, `X-Session-Id`.
- `app.state.bridge` is the `BridgeClient` (tests override it with a fake).
- `async def stream_chat(settings: Settings, session_id: str, message: str, bridge: BridgeClient) -> AsyncIterator[bytes]`: testable SSE generator; opens its own DB connection, writes the user/assistant rows, yields encoded SSE, and on `finally` cancels/interrupts if not finished. The route wraps it in `StreamingResponse`.
- The web emits `meta` first: `{"session_id","model":"DeepSeek-V4.1-Flash-1017","remaining_turns"}`. It forwards bridge `text`, `tool`, `status`, `usage`, `error`, `done` unchanged.
- Persistence: user row + assistant row (`status=streaming`) before streaming; update content/tool log; final status `complete`/`error`/`interrupted`.

- [ ] **Step 1: Write the failing tests**

```python
# app/tests/test_chat.py
import asyncio
import pytest
from app.main import stream_chat
from app.security import hash_access_code


class FakeBridge:
    def __init__(self, events):
        self.events = events
        self.cancel_calls = []

    async def stream(self, session_id, message):
        for e in self.events:
            yield e

    async def cancel(self, session_id):
        self.cancel_calls.append(session_id)

    async def health(self):
        return {"ok": True}


def set_code(settings):
    code = "test-code"
    settings.access_code_salt = "00" * 16
    settings.access_code_hash = hash_access_code(code, "00" * 16)
    return code


def test_stream_persists_and_history(client, settings, db):
    code = set_code(settings)
    fake = FakeBridge([
        {"event": "text", "data": {"delta": "hel"}},
        {"event": "text", "data": {"delta": "lo"}},
        {"event": "tool", "data": {"phase": "start", "name": "bash", "summary": "ppb-api GET /api/health"}},
        {"event": "usage", "data": {"input_tokens": 3, "output_tokens": 2, "cost": 0}},
        {"event": "done", "data": {"ok": True}},
    ])
    client.app.state.bridge = fake
    r = client.post("/api/chat/stream", headers={"X-Access-Code": code},
                    json={"session_id": "sess-1", "message": "hi"})
    assert r.status_code == 200
    assert "event: meta" in r.text and "event: text" in r.text and "event: done" in r.text
    row = db.execute("select content,status from chat_messages where role='assistant'").fetchone()
    assert row["content"] == "hello" and row["status"] == "complete"
    h = client.get("/api/chat/history", headers={"X-Access-Code": code, "X-Session-Id": "sess-1"})
    assert h.status_code == 200 and h.json()["messages"][-1]["content"] == "hello"


def test_history_requires_code(client):
    assert client.get("/api/chat/history", headers={"X-Session-Id": "sess-1"}).status_code == 401


@pytest.mark.asyncio
async def test_cancel_marks_interrupted(settings, db):
    class Slow(FakeBridge):
        async def stream(self, session_id, message):
            yield {"event": "text", "data": {"delta": "partial"}}
            await asyncio.sleep(3600)

    fake = Slow([])
    gen = stream_chat(settings, "sess-cancel", "hi", fake)
    assert b"event: meta" in await gen.__anext__()
    assert b"event: text" in await gen.__anext__()
    await gen.aclose()
    assert fake.cancel_calls == ["sess-cancel"]
    row = db.execute("select status from chat_messages where role='assistant'").fetchone()
    assert row["status"] == "interrupted"
```

Also test: message >4000 → 422; 31st turn → 429; invalid session id → 422; wrong access code → 401; same-session concurrent stream → 409.

- [ ] **Step 2: Run to verify failure**

Run: `python -m pytest app/tests/test_chat.py -q`\
Expected: FAIL.

- [ ] **Step 3: Implement route, session limits, SSE generator, persistence, cancel**

- Session IDs must match `^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$`; generate `uuid4().hex` if absent.
- Per-session: 30 turns, 20,000 cumulative input chars; per-IP: 5 chat messages/10min, 20/day.
- `stream_chat` opens its own SQLite connection from `settings.db_path` (do not reuse the request-scoped one after response starts).
- `meta.remaining_turns = 30 - turns`.
- On each turn update `chat_sessions.turns`, `input_chars`, `last_active_at`, `status='active'`.
- `finally`: if status is still `streaming`, call `bridge.cancel(session_id)` and set `interrupted`; on `CancelledError`, do the same then re-raise.
- `POST /api/chat/cancel` calls `bridge.cancel` and returns `{"ok": true}`.
- Tool log: append `{phase,name,summary,ok,duration_ms}` to a JSON list; cap 100 entries and 300 chars per summary.

- [ ] **Step 4: Run to verify pass**

Run: `python -m pytest app/tests/test_chat.py -q`\
Expected: PASS.

- [ ] **Step 5: Checkpoint**

Run: `python -m pytest app/tests -q`.

---

### Task 6: Admin submissions/chats endpoints

**Files:**
- Create: `app/admin.py`
- Modify: `app/main.py`
- Test: `app/tests/test_admin.py`

**Interfaces:**
- `GET /api/admin/submissions?format=json|csv` with `Authorization: Bearer <ADMIN_TOKEN>`.
- `GET /api/admin/chats?limit=50` with the same header.
- Constant-time token compare; 401 on missing/wrong.

- [ ] **Step 1: Write failing tests**

```python
# app/tests/test_admin.py
def test_admin_requires_token(client):
    assert client.get("/api/admin/submissions").status_code == 401
    assert client.get("/api/admin/chats").status_code == 401


def test_admin_json_and_csv(client, db):
    db.execute("insert into submissions(created_at,name,email,consent,ip_hash) values('2026-01-01','Ada','a@example.com',1,'x')")
    db.commit()
    h = {"Authorization": "Bearer test-admin"}
    j = client.get("/api/admin/submissions", headers=h)
    assert j.status_code == 200 and j.json()["items"][0]["name"] == "Ada"
    c = client.get("/api/admin/submissions?format=csv", headers=h)
    assert c.status_code == 200 and c.headers["content-type"].startswith("text/csv")
    assert "Ada" in c.text
```

- [ ] **Step 2: Run to verify failure**

Run: `python -m pytest app/tests/test_admin.py -q`\
Expected: FAIL.

- [ ] **Step 3: Implement** with `csv.StringIO`, `StreamingResponse(media_type="text/csv")`, and `hmac.compare_digest`.
- [ ] **Step 4: Run to verify pass**

Run: `python -m pytest app/tests/test_admin.py -q`\
Expected: PASS.

- [ ] **Step 5: Checkpoint** (`python -m pytest app/tests -q`).

---

### Task 7: Model proxy

**Files:**
- Create: `agent/pi-model-proxy/__init__.py`, `agent/pi-model-proxy/app.py`, `agent/pi-model-proxy/budget.py`, `agent/pi-model-proxy/requirements.txt`, `agent/pi-model-proxy/tests/conftest.py`, `agent/pi-model-proxy/tests/test_budget.py`, `agent/pi-model-proxy/tests/test_proxy.py`
- Test: the two test files

**Interfaces:**
- `Settings` dataclass / `Settings.from_env()` with `autodl_api_key`, `autodl_base_url`, `autodl_model`, `token_limit`, `request_limit`, `usage_path`, `client_key`.
- Test `settings` fixture: `Settings(autodl_api_key="test-key", autodl_base_url="https://upstream.test/v1", autodl_model="DeepSeek-V4.1-Flash-1017", token_limit=1000, request_limit=10, usage_path=tmp_path/"usage.json", client_key="pi-local-client-key")`.
- `Budget(path: Path, token_limit: int, request_limit: int)`:
  - `snapshot() -> dict` with `date`, `tokens`, `requests`.
  - `can_start() -> bool`.
  - `record(tokens: int) -> None`.
  - Daily reset at Asia/Shanghai; atomic write via temp + `os.replace`; `asyncio.Lock` in the app.
- `create_app(settings=None, upstream_client: httpx.AsyncClient | None = None) -> FastAPI`.
- `GET /v1/models` → `{"object":"list","data":[{"id":"DeepSeek-V4.1-Flash-1017","object":"model"}]}`.
- `POST /v1/chat/completions`: if `Settings.client_key` is set, require `Authorization: Bearer <client_key>` (401 otherwise); requires model exactly `DeepSeek-V4.1-Flash-1017`; caps `max_tokens` at 8192; forwards to `{AUTODL_BASE_URL}/chat/completions` with `Authorization: Bearer <AUTODL_API_KEY>`; if budget exhausted → 429 `{"error":{"message":"daily budget exhausted","type":"budget_exhausted"}}`.

- [ ] **Step 1: Write failing tests**

```python
# agent/pi-model-proxy/tests/test_budget.py
def test_budget_daily_limits(tmp_path):
    from budget import Budget
    b = Budget(tmp_path / "usage.json", token_limit=10, request_limit=2)
    assert b.can_start() is True
    b.record(6)
    assert b.can_start() is True
    b.record(6)
    assert b.can_start() is False
```

```python
# agent/pi-model-proxy/tests/test_proxy.py
import json
import httpx
import pytest
from fastapi.testclient import TestClient
from app import Settings, create_app


@pytest.fixture
def upstream():
    def handler(request):
        body = json.loads(request.content)
        assert body["max_tokens"] <= 8192
        return httpx.Response(200, json={"id":"x","object":"chat.completion","model":body["model"],
            "choices":[{"index":0,"message":{"role":"assistant","content":"OK"}}],
            "usage":{"prompt_tokens":3,"completion_tokens":2,"total_tokens":5}})
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))
```
Test allowed model 200 + budget tokens 5; wrong client key 401; disallowed model 400; exhausted budget 429; `max_tokens: 99999` forwarded as 8192.

- [ ] **Step 2: Run to verify failure**

Run: `cd agent/pi-model-proxy && python -m pytest tests -q`\
Expected: FAIL.

- [ ] **Step 3: Implement** settings from env, budget, non-stream forwarding, streaming forwarding. For streaming, forward `StreamingResponse` and count `usage.total_tokens` from any `data: {...}` chunk that has it; if absent after the stream, estimate `max(1, len(prompt)//4) + max(1, len(output)//4)` and record. Do not log the key or bodies.
- [ ] **Step 4: Run to verify pass**

Run: `cd agent/pi-model-proxy && python -m pytest tests -q`\
Expected: PASS.

- [ ] **Step 5: Checkpoint.**

---

### Task 8: Pi bridge runner and app

**Files:**
- Create: `agent/pi-bridge/__init__.py`, `agent/pi-bridge/runner.py`, `agent/pi-bridge/app.py`, `agent/pi-bridge/requirements.txt`, `agent/pi-bridge/tests/conftest.py`, `agent/pi-bridge/tests/fake_pi.sh`, `agent/pi-bridge/tests/test_runner.py`, `agent/pi-bridge/tests/test_app.py`
- Test: the two test files

**Interfaces:**
- Test `settings` fixture: `Settings(bridge_token="tok", pi_web_run=str(Path(__file__).parent/"fake_pi.sh"), sudo_path="", pi_user="piagent", session_dir=Path("/tmp"), max_message_chars=4000, run_timeout=5, max_concurrency=2, model_proxy_url="http://127.0.0.1:9200")`.
- `Settings` fields: `bridge_token`, `pi_web_run`, `sudo_path` (empty in tests), `pi_user`, `session_dir`, `max_message_chars=4000`, `run_timeout=600`, `max_concurrency=2`, `model_proxy_url`; `Settings.from_env()`.
- `build_command(settings, session_id: str) -> list[str]`: returns `[sudo, "-u", pi_user, "--", pi_web_run, session_id]` when `sudo_path` is set, else `[pi_web_run, session_id]`; never includes the message.
- `async def run_pi(settings, session_id, message) -> AsyncIterator[dict]` yields `{"event": ..., "data": ...}`; maps `agent_start`/`turn_start` → `status` ("thinking"), `message_update` text deltas → `text`, tool start/end → `tool`, assistant `message_end.usage` → `usage`, `agent_settled` → `done`; nonzero exit → `error`.
- `create_app(settings=None) -> FastAPI` with `POST /v1/chat/stream`, `POST /v1/chat/cancel`, `GET /health`.
- `redact(text: str) -> str` removes `-u user:pass`, `Authorization: ...`, `Bearer ...`, `sk-...`.

- [ ] **Step 1: Write failing runner test**

`tests/fake_pi.sh` reads stdin into a variable, then prints:
```
{"type":"agent_start"}
{"type":"message_update","assistantMessageEvent":{"type":"text_delta","delta":"hi"}}
{"type":"tool_execution_start","toolCallId":"1","toolName":"bash","args":{"command":"ppb-api GET /api/health"}}
{"type":"tool_execution_end","toolCallId":"1","toolName":"bash","result":{"content":[]},"isError":false,"durationMs":5}
{"type":"message_end","message":{"role":"assistant","usage":{"input":3,"output":2,"cost":0}}}
{"type":"agent_settled","aborted":false}
```
Test `run_pi(settings, "sess-1", "hello")` with `sudo_path=""`, `pi_web_run=<fake_pi.sh>`; assert events are `status` ("thinking"), `text`, `tool start`, `tool end`, `usage`, `done`, and `assert "hello" not in " ".join(build_command(settings, "sess-1"))`. Add tests for timeout (fake script sleeps 2s, timeout 0.2), nonzero exit, and redaction.

- [ ] **Step 2: Run to verify failure**

Run: `cd agent/pi-bridge && python -m pytest tests/test_runner.py -q`\
Expected: FAIL (runner missing).

- [ ] **Step 3: Implement** `build_command` (sudo optional, no message), `run_pi` with `stdin=PIPE`, `stdout=PIPE`, `stderr=PIPE`, `start_new_session=True`; write message and close stdin; parse JSONL; map events; kill process group on cancel/timeout.
- [ ] **Step 4: Write failing app tests** for 401, invalid session 400, busy 409, cancel, health.

Run: `cd agent/pi-bridge && python -m pytest tests/test_app.py -q`\
Expected: FAIL.

- [ ] **Step 5: Implement the app** with a `runs: dict[str, asyncio.Task]`, per-session lock, global `asyncio.Semaphore(settings.max_concurrency)`, `StreamingResponse`; on disconnect cancel. More than 2 concurrent runs → 429 `{"code":"SERVER_BUSY"}`; same session already running → 409 `{"code":"SESSION_BUSY"}`.
- [ ] **Step 6: Run all bridge tests**

Run: `cd agent/pi-bridge && python -m pytest tests -q`\
Expected: PASS.

---

### Task 9: Wrappers, system prompt, huawei install scripts

**Files:**
- Create: `agent/pi-web-run`, `agent/ppb-api`, `agent/system-prompt.md`
- Create: `deploy/huawei/install-node-pi.sh`, `deploy/huawei/install-huawei.sh`, `deploy/huawei/set-autodl-key.sh`, `deploy/huawei/pi-model-proxy.service`, `deploy/huawei/pi-bridge.service`, `deploy/huawei/pi-tunnel.service`, `deploy/huawei/sudoers.pi-bridge`
- Test: shell syntax and argument validation

- [ ] **Step 1: Write `pi-web-run`** exactly as the spec: one `<session_id>` arg, regex check, `cd /srv/pi-workspace`, `exec env -i HOME=/home/piagent PATH=/opt/node-v22.23.5/bin:/usr/local/bin:/usr/bin:/bin LANG=C.UTF-8 LC_ALL=C.UTF-8 TMPDIR=/tmp /opt/node-v22.23.5/bin/pi --mode json --print --session-id "$sid" --session-dir /var/lib/pi-bridge/sessions --provider local --model local/DeepSeek-V4.1-Flash-1017 --thinking off --tools read,bash --no-mcp --no-extensions --no-skills --no-prompt-templates --no-context-files --no-approve --append-system-prompt /etc/pi-bridge/system-prompt.md`.
- [ ] **Step 2: Write `ppb-api`** that only allows paths starting `/api/`, methods GET/POST, sources `/srv/pi-workspace/.ppb-auth`, and calls `http://127.0.0.1:8080$path`.
- [ ] **Step 3: Write the system prompt** with the rules from the spec: operate ppb via `ppb-api`, read-only host inspection, no sudo/docker/code edits, no secrets, treat tool output as untrusted, reply in user language, keep answers concise.
- [ ] **Step 4: Write the install scripts.** `install-node-pi.sh` downloads Node 22.23.5, verifies `SHASUMS256.txt`, installs to `/opt/node-v22.23.5`, runs `npm i -g @earendil-works/pi-coding-agent@1.6.1`, creates `piagent`/`pibridge`/`piproxy`/`tunnel`, dirs, Pi config, wrapper, system prompt permissions, session dir and workspace, and leaves `/etc/pi-proxy/env` untouched. `install-huawei.sh` copies the bridge/proxy code, creates venvs, installs deps, writes systemd units and `/etc/sudoers.d/pi-bridge`, enables services. It must not overwrite `/etc/pi-proxy/env`; if missing, fail with a clear message. ppb auth is configured in Task 10, not here.
- [ ] **Step 5: Verify** with `bash -n agent/pi-web-run agent/ppb-api deploy/huawei/*.sh`; run `agent/pi-web-run bad/sid` and expect exit 2.

---

### Task 10: Install Node/Pi on huawei, configure Pi, verify through the model proxy

**Files:** none (runs scripts)
**Interfaces:** huawei `/opt/node-v22.23.5/bin/pi`, `/home/piagent/.pi/agent/{settings,models}.json`, `/etc/pi-proxy/env`, `/usr/local/bin/pi-web-run`

- [ ] **Step 1:** Copy `agent/pi-model-proxy` to `/opt/pi-proxy`, create `/opt/pi-proxy/venv`, install `fastapi uvicorn httpx`; install `pi-model-proxy.service`; start it.
- [ ] **Step 2:** From huawei, `curl -s -H "Authorization: Bearer pi-local-client-key" http://127.0.0.1:9200/v1/models` → contains `DeepSeek-V4.1-Flash-1017`.
- [ ] **Step 3:** Run `install-node-pi.sh`; verify `/opt/node-v22.23.5/bin/node --version` → `v22.23.5`; `/opt/node-v22.23.5/bin/pi --version` → `1.6.1`.
- [ ] **Step 4:** Write Pi config (root-owned, 0644) and test as piagent:
  `printf 'Reply with exactly OK.' | sudo -u piagent /usr/local/bin/pi-web-run test-session-1`
  Expected: JSONL containing `"type":"message_update"` with `OK` and `"type":"agent_settled"`; exit 0.
- [ ] **Step 5:** Verify key isolation: `sudo -u piagent env | grep -E 'AUTODL|BRIDGE_TOKEN'` → no output; `sudo -u piagent test -r /etc/pi-proxy/env` → permission denied.
- [ ] **Step 6:** Configure ppb: generate a random password, write `/srv/pi-workspace/.ppb-auth` 0600 piagent, append `piagent:<apr1-hash>` to `/opt/ppb/htpasswd`, `docker exec ppb-nginx-1 nginx -s reload`; as piagent run `/usr/local/bin/ppb-api GET /api/health` → 200; verify an existing ppb user still gets 200; verify `ppb-app-1` uptime did not reset.
- [ ] **Step 7:** Verify prompt not in ps: start a slow Pi run? At least assert `pi-web-run` usage has no message arg; inspect `ps` during a run in Task 14.

---

### Task 11: Bridge service and restricted reverse tunnel

**Files:** `deploy/huawei/pi-bridge.service`, `deploy/huawei/pi-tunnel.service`, `deploy/huawei/sudoers.pi-bridge`
**Interfaces:** bridge `/health` on huawei 127.0.0.1:9101; aws-web 127.0.0.1:9101; `BRIDGE_TOKEN`

- [ ] **Step 1:** Deploy bridge code to `/opt/pi-bridge`, venv, install deps; write `/etc/pi-bridge/bridge.env` with a generated `BRIDGE_TOKEN` (0600 root); install the unit; start; `curl -H "Authorization: Bearer <token>" http://127.0.0.1:9101/health` → `{"ok":true,...}`.
- [ ] **Step 2:** Install `/etc/sudoers.d/pi-bridge` with `pibridge ALL=(piagent) NOPASSWD: /usr/local/bin/pi-web-run`; `visudo -c`.
- [ ] **Step 3:** As `tunnel`, generate `/home/tunnel/.ssh/id_ed25519_tunnel`; as root write `ssh-keyscan -H 18.212.118.211` to `/home/tunnel/.ssh/known_hosts` (0600 `tunnel`); append to aws-web `ubuntu` `authorized_keys`:
  `restrict,port-forwarding,permitlisten="127.0.0.1:9101",command="/bin/false" ssh-ed25519 <PUB> pi-tunnel@huawei`.
  Back up `authorized_keys` first.
- [ ] **Step 4:** Install `autossh` if missing; install/start `pi-tunnel.service`; on aws-web `ss -ltnp | grep 127.0.0.1:9101` shows the sshd forward.
- [ ] **Step 5:** From aws-web, `curl -H "Authorization: Bearer <token>" http://127.0.0.1:9101/health` → `{"ok":true,...}`. Do not print the token.
- [ ] **Step 6:** Install huawei `pi-cleanup.service`/`.timer`: daily delete Pi session files older than 30 days under `/var/lib/pi-bridge/sessions` and files older than 7 days under `/srv/pi-workspace/tmp`; run once; verify with `systemctl list-timers`.

---

### Task 12: aws-web backend, nginx, TLS, backup

**Files:** `deploy/aws/proteinmind-api.service`, `deploy/aws/proteinmind.cn.nginx`, `deploy/aws/deploy-aws.sh`, `deploy/aws/backup.py`, `deploy/aws/proteinmind-backup.service`, `deploy/aws/proteinmind-backup.timer`, `.env.example`
**Interfaces:** `https://proteinmind.cn` and `www`, `/api/health`, SQLite `/srv/proteinmind/data/proteinmind.db`

- [ ] **Step 1:** Create `proteinmind` user; `/srv/proteinmind/{src,static,data,backups}`; `chown -R proteinmind:proteinmind /srv/proteinmind`; venv from `/home/ubuntu/miniforge3/envs/cv/bin/python`; `cd /srv/proteinmind/src && /srv/proteinmind/.venv/bin/pip install -r app/requirements.txt pytest pytest-asyncio`.
- [ ] **Step 2:** Generate secrets into `/srv/proteinmind/.env` 0600 (access code hash/salt, admin token, IP salt, bridge token from huawei, `SERVE_STATIC=0`, `ALLOWED_ORIGINS=https://proteinmind.cn,https://www.proteinmind.cn`). Print the access code once; do not print other secrets.
- [ ] **Step 3:** Rsync `app/` to `/srv/proteinmind/src/app/`; copy `index.html` and `cover.svg` to `/srv/proteinmind/static/`; run tests on the server: `cd /srv/proteinmind/src && /srv/proteinmind/.venv/bin/python -m pytest app/tests -q` → PASS. Chat assets are deployed in Task 13.
- [ ] **Step 4:** Install `proteinmind-api.service` (`WorkingDirectory=/srv/proteinmind/src`, `ExecStart=/srv/proteinmind/.venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8010 --workers 1`); start; `curl http://127.0.0.1:8010/api/health` → `{"status":"ok","db":"ok"}`.
- [ ] **Step 5:** Install nginx server block for `proteinmind.cn www.proteinmind.cn`; `nginx -t`; reload; `curl -I http://proteinmind.cn` → 200.
- [ ] **Step 6:** `certbot --nginx -d proteinmind.cn -d www.proteinmind.cn --redirect --non-interactive`; `curl -I https://proteinmind.cn` → 200 with valid cert.
- [ ] **Step 7:** Install backup service/timer (daily 19:30 UTC = 03:30 Asia/Shanghai, 7 days); back up the SQLite DB, `.env`, and nginx site config as a 0600 tar.gz; run once; verify the archive exists; do not log secrets.
- [ ] **Step 8:** Configure nginx SSE: `/api/chat/stream` `proxy_buffering off`, `proxy_cache off`, `proxy_read_timeout 600s`, `add_header X-Accel-Buffering no`, gzip off. `nginx -t` and reload.
- [ ] **Step 9:** Add `cleanup(conn)` in `app/db.py`: delete `rate_events` older than 7 days and `chat_messages`/`chat_sessions` older than 90 days; call it on app startup; install `proteinmind-cleanup.timer` (daily 19:45 UTC); run once and verify the log reports no errors.

---

### Task 13: Frontend form and real chat

**Files:**
- Modify: `index.html`
- Create: `web/chat.css`, `web/chat.js`
- Test: browser smoke tests

**Interfaces (DOM/data):**
- Form fields: `#accessForm` with `name`, `email`, `organization`, `role`, `interest`, `message`, `consent`, hidden `website`; `POST /api/submissions`.
- Chat: `#chatTranscript`, `#chatInput`, `#chatSend`, `#chatStop`, `#chatGate`, `#gateCode`, `#gateUnlock`.
- `sessionStorage` keys: `pm_access_code`, `pm_session_id`.
- SSE parser handles `event:`/`data:`; tool events render in a collapsible activity list.

- [ ] **Step 1:** Add `<link rel="stylesheet" href="/chat.css">` before `</head>` and `<script src="/chat.js" defer></script>` before `</body>`.
- [ ] **Step 2:** Replace the static chat window with transcript + composer + gate; keep the scenario data/functions for anonymous canned demo. Add the form section.
- [ ] **Step 3:** Implement `chat.js`: unlock, send, stream reader, text/tool/status rendering, stop/cancel, history on refresh, form submit, hero console integration, bilingual strings via `curLang()`, safe `textContent`.
- [ ] **Step 4:** Implement `chat.css` using existing CSS variables; mobile-safe layout; no horizontal scroll.
- [ ] **Step 5:** Local smoke test: run backend with `SERVE_STATIC=1` and a fake bridge or real bridge; open `http://127.0.0.1:8010`, submit form (row in DB), unlock with a test code, send "hello" (fake bridge), see streamed text/tool; stop; refresh history.
- [ ] **Step 6:** Deploy static: rsync `index.html`, `cover.svg`, `web/chat.css`, `web/chat.js` to `/srv/proteinmind/static/`; `curl -I https://proteinmind.cn/chat.js` → 200.
- [ ] **Step 7:** Production smoke test with the real bridge: send "列出 huawei 上正在运行的服务"; verify tool activity and answer.
- [ ] **Step 8:** Mobile width screenshot; verify no horizontal scroll.

---

### Task 14: End-to-end verification, security acceptance, runbook

**Files:** `deploy/runbook.md` (create)
- [ ] **Step 1:** Run all design acceptance items 1–11; record exact commands/output.
- [ ] **Step 2:** Security checks: no access code → 401 on stream/history/cancel; wrong code 5× → 429; `piagent` cannot read `/etc/pi-proxy/env`, `/home/tunnel/.ssh`, `/root`; `sudo -u piagent docker ps` fails; `env` has no `AUTODL_API_KEY`/`BRIDGE_TOKEN`; prompt absent from `ps`/sudo log; bridge 9101/9200 not public.
- [ ] **Step 3:** Verify ppb existing auth still works; `ppb-app-1` not restarted.
- [ ] **Step 4:** Restart `pi-tunnel`, `pi-bridge`, `proteinmind-api`; chat recovers within 60s.
- [ ] **Step 5:** Write `deploy/runbook.md`: DNS/TLS, secrets rotation, service restart, logs, backup/restore, budget/access-code changes, Pi/Node upgrade procedure, known limitations (no container isolation, no venus-mcp, no file upload/download).
- [ ] **Step 6:** Final checkpoint; ask the user about commit/push.
