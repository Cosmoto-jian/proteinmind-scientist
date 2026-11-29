import asyncio

import pytest
from fastapi.testclient import TestClient

from app import create_app

HEADERS = {"Authorization": "Bearer tok"}


@pytest.fixture
def client(settings, monkeypatch):
    async def catalog(_):
        return ("DeepSeek-V4.1-Flash-1017",), True
    monkeypatch.setattr("app._model_catalog", catalog)
    app = create_app(settings)
    with TestClient(app) as c:
        yield c


def test_health(client, monkeypatch):
    async def model(_):
        return ("DeepSeek-V4.1-Flash-1017",), True
    monkeypatch.setattr("app._version", lambda name: {"pi": "1.6.1", "node": "v22.23.5"}[name])
    monkeypatch.setattr("app._model_catalog", model)
    assert client.get("/health").status_code == 401
    r = client.get("/health", headers=HEADERS)
    assert r.json()["node"] == "v22.23.5" and r.json()["active_runs"] == 0
    assert r.status_code == 200 and r.json()["ok"] is True


def test_requires_token(client):
    r = client.post("/v1/chat/stream", json={"session_id": "sess-1", "message": "hi"})
    assert r.status_code == 401


def test_invalid_session(client):
    r = client.post(
        "/v1/chat/stream",
        headers=HEADERS,
        json={"session_id": "bad id", "message": "hi"},
    )
    assert r.status_code == 400


def test_message_too_long(client, settings):
    r = client.post(
        "/v1/chat/stream",
        headers=HEADERS,
        json={"session_id": "sess-1", "message": "x" * (settings.max_message_chars + 1)},
    )
    assert r.status_code == 400


def test_stream_passes_events(client):
    r = client.post(
        "/v1/chat/stream",
        headers=HEADERS,
        json={"session_id": "sess-1", "message": "hello"},
    )
    assert r.status_code == 200
    assert "event: status" in r.text
    assert "event: text" in r.text
    assert "event: tool" in r.text
    assert "event: done" in r.text
    assert not client.app.state.active


def test_busy_session(client):
    client.app.state.active.add("sess-1")
    r = client.post(
        "/v1/chat/stream",
        headers=HEADERS,
        json={"session_id": "sess-1", "message": "hello"},
    )
    assert r.status_code == 409


def test_cancel_sets_event(client):
    event = asyncio.Event()
    client.app.state.active.add("sess-1")
    client.app.state.cancel_events["sess-1"] = event
    r = client.post(
        "/v1/chat/cancel",
        headers=HEADERS,
        json={"session_id": "sess-1"},
    )
    assert r.status_code == 200 and event.is_set()

def test_preflight_rejects_exhausted_budget_without_starting_pi(client, monkeypatch):
    async def exhausted(_):
        return ("DeepSeek-V4.1-Flash-1017",), False
    monkeypatch.setattr("app._model_catalog", exhausted)
    response = client.post("/v1/chat/stream", headers=HEADERS, json={"session_id":"s","message":"hi"})
    assert response.status_code == 429
    assert response.json()["detail"]["code"] == "BUDGET_EXHAUSTED"
    assert not client.app.state.active
