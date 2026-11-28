import httpx
import pytest

from app.bridge import BridgeClient, BridgeError


@pytest.mark.asyncio
async def test_stream_parses_sse():
    def handler(request):
        assert request.headers["authorization"] == "Bearer tok"
        body = b"event: text\ndata: {\"delta\":\"hi\"}\n\nevent: done\ndata: {\"ok\":true}\n\n"
        return httpx.Response(
            200, headers={"content-type": "text/event-stream"}, content=body
        )

    client = BridgeClient(
        "http://bridge", "tok", transport=httpx.MockTransport(handler)
    )
    events = [e async for e in client.stream("sess-1", "hello")]
    assert events == [
        {"event": "text", "data": {"delta": "hi"}},
        {"event": "done", "data": {"ok": True}},
    ]


@pytest.mark.asyncio
async def test_stream_raises_on_401():
    client = BridgeClient(
        "http://bridge",
        "tok",
        transport=httpx.MockTransport(lambda r: httpx.Response(401)),
    )
    with pytest.raises(BridgeError) as ei:
        async for _ in client.stream("sess-1", "hello"):
            pass
    assert ei.value.status == 401


@pytest.mark.asyncio
async def test_cancel_posts_session():
    seen = {}

    def handler(request):
        seen["method"] = request.method
        seen["url"] = str(request.url)
        seen["body"] = request.content
        return httpx.Response(200, json={"ok": True})

    client = BridgeClient(
        "http://bridge", "tok", transport=httpx.MockTransport(handler)
    )
    await client.cancel("sess-1")
    assert seen["method"] == "POST"
    assert seen["url"].endswith("/v1/chat/cancel")
    assert b"sess-1" in seen["body"]


@pytest.mark.asyncio
async def test_health():
    def handler(request):
        assert request.method == "GET"
        assert str(request.url).endswith("/health")
        return httpx.Response(200, json={"ok": True})

    client = BridgeClient(
        "http://bridge", "tok", transport=httpx.MockTransport(handler)
    )
    assert await client.health() == {"ok": True}