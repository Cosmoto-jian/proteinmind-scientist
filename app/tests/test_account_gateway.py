import json
import uuid
from contextlib import closing
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from fastapi.testclient import TestClient

from app.bridge import BridgeClient
from app.config import Settings
from app.db import connect_db, init_db
from app.identity import authenticated_user
from app.main import create_app
from app.security import hash_access_code, hash_ip


SID = str(uuid.UUID(int=1))
OWNER = str(uuid.UUID(int=2))


@pytest.fixture
def account_app(settings):
    settings.chat_auth_mode = "neon"
    return create_app(settings)


def install_mock_bridge(app, handler):
    app.state.bridge = BridgeClient("http://bridge", "private-token", transport=httpx.MockTransport(handler))


def test_mode_defaults_to_neon_and_rejects_typo(monkeypatch):
    monkeypatch.delenv("CHAT_AUTH_MODE", raising=False)
    assert Settings.from_env().chat_auth_mode == "neon"
    monkeypatch.setenv("CHAT_AUTH_MODE", "access-code")
    with pytest.raises(ValueError, match="CHAT_AUTH_MODE"):
        create_app()


def test_legacy_credentials_cannot_open_account_chat(account_app, settings, monkeypatch):
    monkeypatch.setenv("NEON_AUTH_BASE_URL", "https://auth.example.invalid")
    monkeypatch.setenv("PROTEINMIND_PUBLIC_ORIGIN", "https://proteinmind.cn")
    settings.access_code_hash = hash_access_code("previous-code", settings.access_code_salt)
    install_mock_bridge(account_app, lambda req: pytest.fail("unauthenticated bridge call"))
    with TestClient(account_app) as client:
        headers = {
            "X-PM-User": OWNER, "X-Access-Code": "previous-code", "X-Session-ID": SID,
            "Origin": "https://proteinmind.cn",
        }
        assert client.post("/api/chat/unlock", headers=headers).status_code == 404
        for method, route, body in [
            ("GET", "sessions", None), ("GET", "history", None), ("GET", "models", None),
            ("POST", "stream", {"message": "hi"}), ("POST", "cancel", {"session_id": SID}),
        ]:
            response = client.request(method, f"/api/chat/{route}", headers=headers, json=body)
            assert response.status_code == 401
            assert response.json()["detail"]["code"] == "LOGIN_REQUIRED"


def test_account_proxy_forwards_only_verified_identity_and_writes_no_chat(account_app, settings):
    account_app.dependency_overrides[authenticated_user] = lambda: OWNER
    public_headers = {
        "X-PM-User": "spoofed", "Authorization": "Bearer client-supplied",
        "Cookie": "other=value", "X-Access-Code": "old-code",
    }
    calls = []

    def handler(request):
        assert request.headers["authorization"] == "Bearer private-token"
        assert request.headers["x-pm-user"] == OWNER
        assert "cookie" not in request.headers and "x-access-code" not in request.headers
        calls.append((request.method, request.url.path))
        if request.url.path.endswith("/stream"):
            assert json.loads(request.content) == {"session_id": SID, "message": "my question",
                                                  "model": "DeepSeek-V4.1-Flash-1017"}
            return httpx.Response(200, text='event: meta\ndata: {}\n\nevent: done\ndata: {"ok":true}\n\n')
        if request.url.path.endswith("/history"):
            assert request.headers["x-session-id"] == SID
            return httpx.Response(200, json={"messages": [{"content": "my question"}]})
        if request.url.path.endswith("/cancel"):
            assert json.loads(request.content) == {"session_id": SID}
            return httpx.Response(200, json={"ok": True})
        return httpx.Response(200, json={"sessions": [{"id": SID, "title": "my question"}]})

    install_mock_bridge(account_app, handler)
    with TestClient(account_app) as c:
        r = c.post("/api/chat/stream", headers=public_headers,
                   json={"message": "my question", "session_id": SID, "user_id": "another"})
        assert r.status_code == 200 and r.text.count("event: done") == 1 and "event: meta" in r.text
        assert r.headers["cache-control"] == "no-store"
        r = c.get("/api/chat/history", headers={**public_headers, "X-Session-ID": SID})
        assert r.json()["messages"][0]["content"] == "my question"
        assert r.headers["cache-control"] == "no-store"
        r = c.get("/api/chat/sessions", headers=public_headers)
        assert r.json()["sessions"][0]["id"] == SID
        assert r.headers["cache-control"] == "no-store"
        assert c.post("/api/chat/cancel", headers=public_headers, json={"session_id": SID}).json() == {"ok": True}
    assert calls == [("POST", "/v1/account/stream"), ("GET", "/v1/account/history"),
                     ("GET", "/v1/account/sessions"), ("POST", "/v1/account/cancel")]
    with closing(connect_db(settings.db_path)) as db:
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert not {"chat_messages", "chat_sessions"} & tables
        assert {r[0] for r in db.execute("SELECT kind FROM rate_events")} == {"chat", "chat_day"}


def test_existing_legacy_rows_are_private_and_untouched(account_app, settings):
    with closing(connect_db(settings.db_path)) as db:
        init_db(db)
        db.execute("INSERT INTO chat_sessions(id,created_at,last_active_at,ip_hash) VALUES(?,?,?,?)",
                   (SID, "2000", "2000", "legacy"))
        db.execute("INSERT INTO chat_messages(session_id,role,content,status,created_at) VALUES(?,?,?,?,?)",
                   (SID, "assistant", "archived message", "streaming", "2000"))
        db.commit()

    def handler(request):
        if request.url.path == "/v1/admin/chats":
            assert "x-pm-user" not in request.headers
            assert request.url.params["limit"] == "20"
            return httpx.Response(200, json={"items": []})
        assert request.url.path == "/v1/account/history"
        return httpx.Response(404, json={"detail": {"code": "NOT_FOUND"}})

    install_mock_bridge(account_app, handler)
    account_app.dependency_overrides[authenticated_user] = lambda: OWNER
    with TestClient(account_app) as c:
        assert c.get("/api/admin/chats").status_code == 401
        assert c.get("/api/admin/chats?limit=20", headers={"Authorization": "Bearer test-admin"}).json() == {"items": []}
        r = c.get("/api/chat/history", headers={"X-Session-ID": SID})
        assert r.status_code == 404 and r.json()["detail"]["code"] == "NOT_FOUND"
    with closing(connect_db(settings.db_path)) as db:
        assert tuple(db.execute("SELECT content,status FROM chat_messages").fetchone()) == ("archived message", "streaming")


@pytest.mark.parametrize(("status", "code", "public_status", "public_code"), [
    (429, "TURN_LIMIT", 429, "TURN_LIMIT"), (409, "SESSION_BUSY", 409, "SESSION_BUSY"),
    (404, "NOT_FOUND", 404, "NOT_FOUND"), (401, "BAD_BRIDGE_TOKEN", 503, "BRIDGE_UNAVAILABLE"),
    (422, "BAD_RESEARCH_REQUEST", 422, "BAD_RESEARCH_REQUEST"),
    (404, "ALIGNMENT_NOT_FOUND", 404, "ALIGNMENT_NOT_FOUND"),
    (422, "INCOMPATIBLE_ALIGNMENT", 422, "INCOMPATIBLE_ALIGNMENT"),
])
def test_account_preflight_status(account_app, status, code, public_status, public_code):
    account_app.dependency_overrides[authenticated_user] = lambda: OWNER
    install_mock_bridge(account_app, lambda req: httpx.Response(status, json={"detail": {"code": code}}))
    with TestClient(account_app) as c:
        r = c.post("/api/chat/stream", json={"message": "hello"})
        assert r.status_code == public_status and r.json() == {"detail": {"code": public_code}}


@pytest.mark.parametrize(("code", "header", "forwarded"), [
    ("RATE_LIMIT", "127", "127"), ("RATE_LIMITED", "427", "427"),
    ("SERVER_BUSY", "untrusted detail", None),
])
def test_rate_limit_recovery_hint(account_app, code, header, forwarded):
    account_app.dependency_overrides[authenticated_user] = lambda: OWNER
    install_mock_bridge(account_app, lambda req: httpx.Response(
        429, json={"detail": {"code": code}}, headers={"Retry-After": header},
    ))
    with TestClient(account_app) as c:
        r = c.post("/api/chat/stream", json={"message": "hello"})
        assert r.status_code == 429 and r.json()["detail"]["code"] == code
        assert r.headers.get("Retry-After") == forwarded


def test_truncated_stream_and_local_ip_limit(account_app):
    account_app.dependency_overrides[authenticated_user] = lambda: OWNER
    ids = set()

    def handler(request):
        ids.add(uuid.UUID(json.loads(request.content)["session_id"]))
        return httpx.Response(200, text='event: text\ndata: {"delta":"partial"}\n\n')

    install_mock_bridge(account_app, handler)
    with TestClient(account_app) as c:
        for _ in range(30):
            r = c.post("/api/chat/stream", json={"message": "new conversation"})
            assert r.status_code == 200
            assert "partial" in r.text and "BRIDGE_EOF" in r.text and r.text.count("event: done") == 1
        limited = c.post("/api/chat/stream", json={"message": "once more"})
        assert limited.status_code == 429 and limited.json()["detail"]["code"] == "RATE_LIMITED"
        assert 590 <= int(limited.headers["Retry-After"]) <= 600
    assert len(ids) == 30


def test_ip_daily_window_does_not_charge_denial_to_burst(account_app, settings):
    account_app.dependency_overrides[authenticated_user] = lambda: OWNER
    install_mock_bridge(account_app, lambda req: pytest.fail("rate-limited bridge call"))
    ip = "192.0.2.10"
    older = (datetime.now(timezone.utc) - timedelta(hours=23)).isoformat()
    with TestClient(account_app) as c:
        with closing(connect_db(settings.db_path)) as db:
            db.executemany("INSERT INTO rate_events(kind,key_hash,created_at) VALUES('chat_day',?,?)",
                           [(hash_ip(ip, settings.ip_hash_salt), older)] * 100)
            db.commit()
        limited = c.post("/api/chat/stream", headers={"X-Real-IP": ip}, json={"message": "hello"})
        assert limited.status_code == 429
        assert 3590 <= int(limited.headers["Retry-After"]) <= 3600
        with closing(connect_db(settings.db_path)) as db:
            assert db.execute("SELECT COUNT(*) FROM rate_events WHERE kind='chat'").fetchone()[0] == 0


def test_results_require_verified_account_and_forward_only_session(account_app, monkeypatch):
    monkeypatch.setenv("NEON_AUTH_BASE_URL", "https://auth.example.invalid")
    calls = []

    def handler(request):
        calls.append(request.url.path)
        assert request.url.path == "/v1/account/results"
        assert not request.url.query and request.headers["x-session-id"] == SID
        assert request.headers["x-pm-user"] == OWNER and request.headers["authorization"] == "Bearer private-token"
        return httpx.Response(200, json={"result": None})

    install_mock_bridge(account_app, handler)
    with TestClient(account_app) as client:
        assert client.get("/api/chat/results", headers={"X-Session-Id": SID}).status_code == 401
        account_app.dependency_overrides[authenticated_user] = lambda: OWNER
        assert client.get("/api/chat/results", headers={"X-Session-Id": "../host"}).status_code == 422
        response = client.get("/api/chat/results?path=/etc/passwd", headers={"X-Session-Id": SID, "X-PM-User": "spoofed"})
        assert response.json() == {"result": None} and response.headers["cache-control"] == "no-store"
    assert calls == ["/v1/account/results"]
