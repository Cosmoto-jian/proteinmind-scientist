import json

import httpx
import pytest
from fastapi.testclient import TestClient

from app import create_app

CLIENT_HEADERS = {"Authorization": "Bearer pi-local-client-key"}


@pytest.fixture
def upstream():
    def handler(request):
        assert request.headers["authorization"] == "Bearer test-key"
        body = json.loads(request.content)
        assert body["max_tokens"] <= 8192
        return httpx.Response(
            200,
            json={
                "id": "x",
                "object": "chat.completion",
                "model": body["model"],
                "choices": [
                    {"index": 0, "message": {"role": "assistant", "content": "OK"}}
                ],
                "usage": {"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5},
            },
        )

    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def body(**kw):
    base = {
        "model": "DeepSeek-V4.1-Flash-1017",
        "messages": [{"role": "user", "content": "hello"}],
        "max_tokens": 99999,
    }
    base.update(kw)
    return base


def test_allowed_model_and_budget(settings, upstream):
    app = create_app(settings, upstream_client=upstream)
    with TestClient(app) as client:
        r = client.post("/v1/chat/completions", headers=CLIENT_HEADERS, json=body())
    assert r.status_code == 200 and r.json()["choices"][0]["message"]["content"] == "OK"
    state = json.loads(settings.usage_path.read_text())
    assert state["tokens"] == 5 and state["requests"] == 1


def test_wrong_client_key(settings, upstream):
    app = create_app(settings, upstream_client=upstream)
    with TestClient(app) as client:
        r = client.post(
            "/v1/chat/completions",
            headers={"Authorization": "Bearer wrong"},
            json=body(),
        )
    assert r.status_code == 401


def test_disallowed_model(settings, upstream):
    app = create_app(settings, upstream_client=upstream)
    with TestClient(app) as client:
        r = client.post(
            "/v1/chat/completions",
            headers=CLIENT_HEADERS,
            json=body(model="other-model"),
        )
    assert r.status_code == 400


def test_budget_exhausted(settings, upstream):
    app = create_app(settings, upstream_client=upstream)
    assert app.state.budget.reserve(0, 1000)
    with TestClient(app) as client:
        r = client.post("/v1/chat/completions", headers=CLIENT_HEADERS, json=body())
    assert r.status_code == 429
    assert r.json()["error"]["type"] == "budget_exhausted"


def test_models(settings, upstream):
    app = create_app(settings, upstream_client=upstream)
    with TestClient(app) as client:
        r = client.get("/v1/models")
    assert r.status_code == 200
    assert r.json()["data"][0]["id"] == "DeepSeek-V4.1-Flash-1017"


def test_streaming_passthrough_and_usage(settings):
    stream_body = (
        b'data: {"choices":[{"delta":{"content":"OK"}}]}\n\n'
        b'data: {"usage":{"total_tokens":5}}\n\n'
        b"data: [DONE]\n\n"
    )

    class Stream(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield stream_body

    upstream = httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda r: httpx.Response(
                200,
                headers={"content-type": "text/event-stream"},
                stream=Stream(),
            )
        )
    )
    app = create_app(settings, upstream_client=upstream)
    with TestClient(app) as client:
        r = client.post(
            "/v1/chat/completions",
            headers=CLIENT_HEADERS,
            json=body(stream=True),
        )
    assert r.status_code == 200 and b"OK" in r.content
    state = json.loads(settings.usage_path.read_text())
    assert state["tokens"] == 5 and state["requests"] == 1

def test_stream_upstream_rejection_preserves_http_status(settings):
    upstream = httpx.AsyncClient(transport=httpx.MockTransport(lambda _: httpx.Response(429, json={"error": "private"})))
    with TestClient(create_app(settings, upstream)) as client:
        response = client.post("/v1/chat/completions", headers=CLIENT_HEADERS, json=body(stream=True))
    assert response.status_code == 429 and response.json()["error"]["type"] == "upstream_error"
    assert "private" not in response.text
    assert json.loads(settings.usage_path.read_text())["tokens"] == 0


def test_stream_requests_usage_handles_crlf_and_partial_chunks(settings):
    class Chunks(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b'data: {"usage":{"prompt_'
            yield b'tokens":4,"completion_tokens":2}}\r\n\r\ndata: [DONE]\r\n\r\n'
    def handler(request):
        assert json.loads(request.content)["stream_options"] == {"include_usage": True}
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=Chunks())
    with TestClient(create_app(settings, httpx.AsyncClient(transport=httpx.MockTransport(handler)))) as c:
        assert c.post("/v1/chat/completions", headers=CLIENT_HEADERS, json=body(stream=True)).status_code == 200
    assert json.loads(settings.usage_path.read_text())["tokens"] == 6


def test_unconfigured_client_key_rejects_requests(settings, upstream):
    settings.client_key = ""
    with TestClient(create_app(settings, upstream)) as client:
        assert client.post("/v1/chat/completions", headers=CLIENT_HEADERS, json=body()).status_code == 401


def test_models_advertises_only_local_budget_availability(settings, upstream):
    app = create_app(settings, upstream)
    with TestClient(app) as c:
        assert c.get("/v1/models").json()["budget_available"] is True
        app.state.budget.reserve(0, settings.token_limit)
        assert c.get("/v1/models").json()["budget_available"] is False


@pytest.mark.parametrize("streaming", [True, False])
def test_missing_usage_keeps_reservation(settings, streaming):
    def handler(request):
        if streaming:
            return httpx.Response(200, content=b"data: {}\n\ndata: [DONE]\n\n",
                                  headers={"content-type": "text/event-stream"})
        return httpx.Response(200, json={"choices": [{"message": {"content": "hello"}}]})

    upstream = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    with TestClient(create_app(settings, upstream)) as client:
        reply = client.post("/v1/chat/completions", headers=CLIENT_HEADERS, json=body(stream=streaming))
        assert reply.status_code == 200
        assert client.get("/v1/models").json()["budget_available"] is False
        again = client.post("/v1/chat/completions", headers=CLIENT_HEADERS, json=body(stream=streaming))
        assert again.status_code == 429
    state = json.loads(settings.usage_path.read_text())
    assert state["tokens"] == settings.token_limit and state["requests"] == 1

MODELS = ["DeepSeek-V4.1-Flash-1017", "GLM-5.3-flash", "hy4", "claude-sonnet-5", "claude-opus-5-5"]


@pytest.mark.parametrize("model", MODELS)
@pytest.mark.parametrize("stream", [True, False])
def test_routes_exact_model_and_tools_with_shared_budget(settings, model, stream):
    tool = {"type": "function", "function": {"name": "host_status", "parameters": {"type": "object"}}}

    def handler(request):
        payload = json.loads(request.content)
        assert payload["model"] == model and payload["tools"] == [tool]
        assert payload["stream"] is stream
        assert 0 < payload["max_tokens"] < settings.token_limit
        if stream:
            assert payload["stream_options"] == {"include_usage": True}
            content = b'data: {"choices":[],"usage":{"total_tokens":7}}\n\ndata: [DONE]\n\n'
            return httpx.Response(200, content=content, headers={"content-type": "text/event-stream"})
        return httpx.Response(200, json={"model": model, "usage": {"total_tokens": 7}})

    upstream = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    with TestClient(create_app(settings, upstream)) as client:
        assert [m["id"] for m in client.get("/v1/models").json()["data"]] == MODELS
        response = client.post("/v1/chat/completions", headers=CLIENT_HEADERS,
                               json=body(model=model, tools=[tool], stream=stream))
        assert response.status_code == 200
    state = json.loads(settings.usage_path.read_text())
    assert (state["requests"], state["tokens"]) == (1, 7)


@pytest.mark.parametrize("tail", [b"", b'data: {"choices":[{"delta":{"content":"more"}}]}\n\ndata: [DONE]\n\n'])
def test_incomplete_usage_cannot_refund_stream_budget(settings, tail):
    upstream = httpx.AsyncClient(transport=httpx.MockTransport(
        lambda _: httpx.Response(200, content=b'data: {"usage":{"total_tokens":1}}\n\n' + tail,
                                 headers={"content-type": "text/event-stream"})))
    with TestClient(create_app(settings, upstream)) as client:
        assert client.post("/v1/chat/completions", headers=CLIENT_HEADERS, json=body(stream=True)).status_code == 200
    assert json.loads(settings.usage_path.read_text())["tokens"] == settings.token_limit
