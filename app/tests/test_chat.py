import asyncio
from contextlib import aclosing, asynccontextmanager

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

    @asynccontextmanager
    async def open_stream(self, session_id, message):
        async with aclosing(self.stream(session_id, message)) as events:
            yield events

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
    fake = FakeBridge(
        [
            {"event": "text", "data": {"delta": "hel"}},
            {"event": "text", "data": {"delta": "lo"}},
            {
                "event": "tool",
                "data": {
                    "phase": "start",
                    "name": "bash",
                    "summary": "ppb-api GET /api/health",
                },
            },
            {
                "event": "usage",
                "data": {"input_tokens": 3, "output_tokens": 2, "cost": 0},
            },
            {"event": "done", "data": {"ok": True}},
        ]
    )
    client.app.state.bridge = fake
    r = client.post(
        "/api/chat/stream",
        headers={"X-Access-Code": code},
        json={"session_id": "sess-1", "message": "hi"},
    )
    assert r.status_code == 200
    assert "event: meta" in r.text and "event: text" in r.text and "event: done" in r.text
    row = db.execute(
        "select content,status from chat_messages where role='assistant'"
    ).fetchone()
    assert row["content"] == "hello" and row["status"] == "complete"
    h = client.get(
        "/api/chat/history",
        headers={"X-Access-Code": code, "X-Session-Id": "sess-1"},
    )
    assert h.status_code == 200 and h.json()["messages"][-1]["content"] == "hello"


def test_history_requires_code(client):
    assert (
        client.get(
            "/api/chat/history", headers={"X-Session-Id": "sess-1"}
        ).status_code
        == 401
    )


def test_wrong_code(client, settings):
    set_code(settings)
    r = client.post(
        "/api/chat/stream",
        headers={"X-Access-Code": "wrong"},
        json={"session_id": "sess-1", "message": "hi"},
    )
    assert r.status_code == 401


def test_message_too_long(client, settings):
    code = set_code(settings)
    client.app.state.bridge = FakeBridge([])
    r = client.post(
        "/api/chat/stream",
        headers={"X-Access-Code": code},
        json={"session_id": "sess-1", "message": "x" * 4001},
    )
    assert r.status_code == 422


def test_invalid_session_id(client, settings):
    code = set_code(settings)
    client.app.state.bridge = FakeBridge([])
    r = client.post(
        "/api/chat/stream",
        headers={"X-Access-Code": code},
        json={"session_id": "bad id", "message": "hi"},
    )
    assert r.status_code == 422


def test_turn_limit(client, settings, db):
    code = set_code(settings)
    db.execute(
        "insert into chat_sessions(id,created_at,last_active_at,ip_hash,turns,input_chars) "
        "values('sess-full','2026-01-01','2026-01-01','x',30,10)"
    )
    db.commit()
    client.app.state.bridge = FakeBridge([])
    r = client.post(
        "/api/chat/stream",
        headers={"X-Access-Code": code},
        json={"session_id": "sess-full", "message": "hi"},
    )
    assert r.status_code == 429


def test_same_session_busy(client, settings):
    code = set_code(settings)
    client.app.state.active_sessions.add("sess-1")
    r = client.post(
        "/api/chat/stream",
        headers={"X-Access-Code": code},
        json={"session_id": "sess-1", "message": "hi"},
    )
    assert r.status_code == 409


def test_cancel_endpoint_calls_bridge(client, settings):
    code = set_code(settings)
    fake = FakeBridge([])
    client.app.state.bridge = fake
    r = client.post(
        "/api/chat/cancel",
        headers={"X-Access-Code": code},
        json={"session_id": "sess-1"},
    )
    assert r.status_code == 200 and fake.cancel_calls == ["sess-1"]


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
    row = db.execute(
        "select status from chat_messages where role='assistant'"
    ).fetchone()
    assert row["status"] == "interrupted"

@pytest.mark.asyncio
async def test_failed_terminal_and_explicit_cancel(settings, db):
    for sid, event, expected in [
        ("one", {"event": "error", "data": {"code":"BUDGET_EXHAUSTED"}}, "error"),
        ("two", {"event": "done", "data": {"ok":False, "aborted":True}}, "interrupted"),
    ]:
        fake = FakeBridge([event])
        chunks = [c async for c in stream_chat(settings, sid, "hi", fake)]
        assert sum(b"event: done" in c for c in chunks) == 1
        row = db.execute("select status from chat_messages where role='assistant' and session_id=?", (sid,)).fetchone()
        assert row["status"] == expected


def test_preflight_budget_exhaustion_returns_429_before_sse(client, settings, db):
    from app.bridge import BridgeClient
    import httpx

    code = set_code(settings)
    transport = httpx.MockTransport(lambda _: httpx.Response(429, json={"detail":{"code":"BUDGET_EXHAUSTED"}}))
    client.app.state.bridge = BridgeClient("http://bridge", "tok", transport=transport)
    response = client.post("/api/chat/stream", headers={"X-Access-Code":code}, json={"message":"hello"})
    assert response.status_code == 429
    assert response.json()["detail"]["code"] == "BUDGET_EXHAUSTED"
    assert not client.app.state.active_sessions
    assert db.execute("select count(*) from chat_messages").fetchone()[0] == 0


@pytest.mark.asyncio
async def test_partial_text_and_tools_durable_before_terminal(settings, db, monkeypatch):
    import json
    from types import SimpleNamespace

    now = [100.0]
    monkeypatch.setattr("app.main.time", SimpleNamespace(monotonic=lambda: now[0]))
    bridge = FakeBridge([
        {"event": "text", "data": {"delta": "first"}},
        {"event": "text", "data": {"delta": " second"}},
        {"event": "text", "data": {"delta": " third"}},
        {"event": "tool", "data": {"name":"host_status", "phase":"start", "summary":"uptime"}},
        {"event": "done", "data": {"ok": True}},
    ])
    rows = stream_chat(settings, "durable", "hi", bridge)
    def saved():
        return db.execute("select content, tool_log_json, status from chat_messages where role='assistant'").fetchone()
    try:
        await anext(rows)
        await anext(rows)
        assert saved()["content"] == "first" and saved()["status"] == "streaming"
        await anext(rows)
        assert saved()["content"] == "first"
        now[0] += 1.1
        await anext(rows)
        assert saved()["content"] == "first second third"
        await anext(rows)
        assert json.loads(saved()["tool_log_json"])[0]["summary"] == "uptime"
    finally:
        await rows.aclose()


def test_legacy_rejects_alternate_model_before_quota(client, settings, db):
    code = set_code(settings)
    response = client.post("/api/chat/stream", headers={"X-Access-Code": code},
                           json={"message": "hi", "model": "hy4"})
    assert response.status_code == 422
    assert db.execute("SELECT count(*) FROM rate_events").fetchone()[0] == 0
    assert db.execute("SELECT count(*) FROM chat_sessions").fetchone()[0] == 0
