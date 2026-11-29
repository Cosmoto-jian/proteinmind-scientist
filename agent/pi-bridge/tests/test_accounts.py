import sqlite3
import time
import uuid

import pytest
from fastapi.testclient import TestClient

import account_store
from app import AccountChatIn, create_app
from runner import DEFAULT_MODEL, MODELS

A = {"Authorization": "Bearer tok", "X-PM-User": "account-a"}
B = {**A, "X-PM-User": "account-b"}


@pytest.fixture
def client(settings, monkeypatch):
    async def catalog(_):
        return MODELS, True
    monkeypatch.setattr("app._model_catalog", catalog)
    with TestClient(create_app(settings)) as client:
        yield client


def test_owner_only_resume_read_and_cancel(client, settings):
    sid = str(uuid.uuid4())
    turn = {"session_id": sid, "message": "session title"}
    url = "/v1/account"
    assert client.get(url + "/sessions", headers={"Authorization": "Bearer tok"}).status_code == 401
    response = client.post(url + "/stream", headers=A, json=turn)
    assert response.status_code == 200 and "event: meta" in response.text and "event: done" in response.text
    assert client.get(url + "/sessions", headers=B).json() == {"sessions": []}
    assert client.get(url + "/sessions", headers=A).json() == {"sessions": [{"id": sid, "title": "session title"}]}
    history = client.get(url + "/history", headers={**A, "X-Session-ID": sid}).json()
    assert history["turns"] == 1 and history["remaining_turns"] == 29
    assert history["messages"][1]["status"] == "complete"
    assert history["messages"][1]["tool_log"]
    assert client.post(url + "/stream", headers=B, json=turn).status_code == 404
    assert client.post(url + "/cancel", headers=B, json=turn).status_code == 404
    assert client.get(url + "/history", headers={**B, "X-Session-ID": sid}).status_code == 404
    assert client.get("/v1/admin/chats", headers=A).json()["items"][0]["messages"] == 2
    with sqlite3.connect(settings.account_db) as db:
        private = db.execute("select pi_id from sessions").fetchone()[0]
    assert private != sid
    assert client.post("/v1/chat/stream", headers=A, json={**turn, "session_id": private}).status_code == 404
    assert client.post(url + "/stream", headers=A, json={**turn, "message":"follow-up"}).status_code == 200


def test_atomic_quota_and_recovery(client, settings):
    sid = str(uuid.uuid4())
    turn = {"session_id": sid, "message": "test"}
    for _ in range(12):
        assert client.post("/v1/account/stream", headers=A, json=turn).status_code == 200
    limited = client.post("/v1/account/stream", headers=A, json=turn)
    assert limited.status_code == 429 and limited.json()["detail"]["code"] == "RATE_LIMIT"
    assert 590 <= int(limited.headers["Retry-After"]) <= 600
    with sqlite3.connect(settings.account_db) as db:
        assert db.execute("select count(*) from messages").fetchone()[0] == 24
        db.execute("update messages set status='streaming' where id=24")
    account_store.initialize(settings.account_db)
    with sqlite3.connect(settings.account_db) as db:
        assert db.execute("select status from messages where id=24").fetchone()[0] == 'interrupted'


def test_daily_account_quota_returns_later_expiry(client, settings):
    now = time.time()
    with sqlite3.connect(settings.account_db) as db:
        db.executemany("INSERT INTO requests VALUES(?,?)", [(A["X-PM-User"], now - 23 * 3600)] * 8)
        db.executemany("INSERT INTO requests VALUES(?,?)", [(A["X-PM-User"], now - 30)] * 12)
    response = client.post("/v1/account/stream", headers=A,
                           json={"session_id": str(uuid.uuid4()), "message": "hello"})
    assert response.status_code == 429 and response.json()["detail"]["code"] == "RATE_LIMIT"
    assert 3590 <= int(response.headers["Retry-After"]) <= 3600


def test_session_limits_survive_process_restart(client, settings):
    sid = str(uuid.uuid4())
    url = "/v1/account/stream"
    payload = {"session_id": sid, "message": "one"}
    assert client.post(url, headers=A, json=payload).status_code == 200
    with sqlite3.connect(settings.account_db) as db:
        db.execute("update sessions set turns=29,input_chars=19998 where id=?", (sid,))
    assert client.post(url, headers=A, json=payload).json()["detail"]["code"] == "INPUT_LIMIT"
    payload["message"] = "ok"
    assert client.post(url, headers=A, json=payload).status_code == 200
    assert client.post(url, headers=A, json=payload).json()["detail"]["code"] == "TURN_LIMIT"
    with sqlite3.connect(settings.account_db) as db:
        assert db.execute("select turns,input_chars from sessions").fetchone() == (30, 20000)
        assert db.execute("select count(*) from requests").fetchone()[0] == 2


def test_disconnect_before_iteration_releases_and_marks_interrupted(settings, monkeypatch):
    import asyncio
    from starlette.requests import Request


    async def catalog(_):
        return MODELS, True

    async def exercise():
        monkeypatch.setattr("app._model_catalog", catalog)
        app = create_app(settings)
        sid = str(uuid.uuid4())
        account_store.initialize(settings.account_db)
        route = next(r for r in app.routes if r.path == "/v1/account/stream")
        scope = {"type": "http", "asgi": {"spec_version": "2.4"}, "method": "POST",
                 "headers": [(k.lower().encode(), v.encode()) for k,v in A.items()]}
        response = await route.endpoint(AccountChatIn(session_id=sid, message="test"), Request(scope))

        async def send(_):
            raise OSError("disconnect before body")

        async def receive():
            return {"type": "http.disconnect"}

        from starlette.requests import ClientDisconnect
        with pytest.raises(ClientDisconnect):
            await response(scope, receive, send)
        assert not app.state.active
        messages = account_store.history(settings.account_db, A["X-PM-User"], sid)["messages"]
        assert messages[-1]["status"] == "interrupted"

    asyncio.run(exercise())


def test_switch_model_on_same_session_and_match_stream_metadata(client, settings, monkeypatch):
    captured = []

    async def run(_settings, pi_id, _message, _cancel, *, model, workspace_context):
        captured.append((pi_id, model))
        yield {"event": "done", "data": {"ok": True}}

    monkeypatch.setattr("app.run_pi", run)
    turn = {"session_id": str(uuid.uuid4()), "message": "hello"}
    for model in [None, "GLM-5.3-flash", "hy4", "claude-sonnet-5", "claude-opus-5-5"]:
        response = client.post("/v1/account/stream", headers=A,
                               json={**turn, **({"model": model} if model else {})})
        assert response.status_code == 200
        assert f'"model": "{model or DEFAULT_MODEL}"' in response.text
    assert len({sid for sid, _ in captured}) == 1
    assert [m for _, m in captured] == list(MODELS)
    assert captured[0][0] != turn["session_id"]


def test_invalid_or_unavailable_model_does_not_consume_turn(client, monkeypatch):
    turn = {"session_id": str(uuid.uuid4()), "message": "hello"}
    for model in ["gpt", "Gemini", None, "", "HY4", "--help", ["hy4"]]:
        response = client.post("/v1/account/stream", headers=A, json={**turn, "model": model})
        assert response.status_code == 422

    async def only_default(_):
        return (DEFAULT_MODEL,), True

    monkeypatch.setattr("app._model_catalog", only_default)
    response = client.post("/v1/account/stream", headers=A, json={**turn, "model": "hy4"})
    assert response.status_code == 503
    assert client.get("/v1/account/sessions", headers=A).json() == {"sessions": []}


def test_ppb_results_uses_only_the_owned_private_session(client, settings, monkeypatch):
    sid = str(uuid.uuid4())
    account_store.reserve(settings.account_db, "account-a", sid, "A comparison")
    with account_store.database(settings.account_db) as db:
        internal = account_store.owned(db, "account-a", sid)["pi_id"]
    calls = []

    async def read_ppb(pi_id):
        calls.append(pi_id)
        return {"kind": "ppb_adenylate_kinase", "status": "complete", "rmsd_angstrom": 7.13}

    monkeypatch.setattr("app.read_ppb_result", read_ppb, raising=False)
    path = "/v1/account/results"
    headers = {**A, "X-Session-Id": sid}
    assert client.get(path, headers={**headers, "Authorization": ""}).status_code == 401
    assert client.get(path, headers={**B, "X-Session-Id": sid}).status_code == 404
    assert client.get(path, headers={**A, "X-Session-Id": internal}).status_code == 404
    result = client.get(path + "?job_id=anything", headers=headers)
    assert result.status_code == 200
    assert result.headers["cache-control"] == "no-store"
    assert result.json()["result"]["rmsd_angstrom"] == 7.13
    assert calls == [internal] and internal != sid


def test_curated_pdb_preview_is_owned_and_needs_no_model(client, monkeypatch):
    async def catalog(_):
        pytest.fail("Expected an offline structure lookup")

    async def read_ppb(_):
        return {"kind": "ppb_adenylate_kinase"}

    monkeypatch.setattr("app._model_catalog", catalog)
    monkeypatch.setattr("app.read_ppb_result", read_ppb)
    sid = str(uuid.uuid4())
    headers = {**A, "X-Session-Id": sid}
    for message, accession in (("4ake", "4AKE"), ("查看 PDB:1AKE:A 结构", "1AKE")):
        response = client.post("/v1/account/stream", headers=headers, json={"session_id": sid, "message": message})
        assert response.status_code == 200
        assert '"name": "public_structure"' in response.text and '"ok": true' in response.text
        payload = client.get("/v1/account/results", headers=headers).json()
        assert payload["result"]["kind"] == "ppb_adenylate_kinase"
        structure = payload["structure"]
        assert structure["receipt"] == f"{accession}:A"
        assert len(structure["trace"]["reference"]) == len(structure["trace"]["residues"]) == 214
    assert client.get("/v1/account/results", headers={**B, "X-Session-Id": sid}).status_code == 404
    assert client.get("/v1/account/history", headers=headers).json()["messages"][-1]["status"] == "complete"


def test_piezo_lookup_from_id_and_agent_tool_call(client, monkeypatch):
    async def read_ppb(_):
        return None

    async def run(_settings, _private_session, _prompt, _cancel, *, model, workspace_context):
        yield {"event": "tool", "data": {"phase": "end", "name": "public_structure", "ok": True,
                                         "accession": "6B3R"}}
        yield {"event": "done", "data": {"ok": True}}

    trace = {"residues": ["A:1", "A:2"], "reference": [[0, 0, 0], [0, 3, 0]]}
    monkeypatch.setattr("app.structure_trace", lambda accession: trace if accession == "6B3R" else None)
    monkeypatch.setattr("app.read_ppb_result", read_ppb)
    monkeypatch.setattr("app.run_pi", run)
    for message in ("6b3r", "6B3R 是哪个物种的 Piezo1？请查看公开结构。"):
        sid = str(uuid.uuid4())
        headers = {**A, "X-Session-Id": sid}
        response = client.post("/v1/account/stream", headers=headers, json={"session_id": sid, "message": message})
        assert response.status_code == 200 and '"ok": true' in response.text
        results = client.get("/v1/account/results", headers=headers).json()
        assert results["structure"]["receipt"] == "6B3R:A"
        assert results["structure"]["trace"] == trace


def test_history_redacts_old_assistant_content_and_tool_fields(client, settings, monkeypatch):
    monkeypatch.setenv("PROVIDER_HOSTNAME", "relay.private.example")
    sid = str(uuid.uuid4())
    relay = "https://relay.private.example/v1"
    _, mid, _ = account_store.reserve(settings.account_db, A["X-PM-User"], sid, "a normal question")
    reply = account_store.Reply(settings.account_db, mid)
    reply.apply("text", {"delta": relay})
    reply.apply("tool", {"name": "tool", "summary": relay})
    reply.apply("done", {"ok": True})
    history = client.get("/v1/account/history", headers={**A, "X-Session-Id": sid}).json()["messages"]
    assert history[1]["content"] == history[1]["tool_log"][0]["summary"] == "[internal endpoint]"
