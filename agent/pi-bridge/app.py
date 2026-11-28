from __future__ import annotations

import asyncio
import hmac
import json
import re
import subprocess
from contextlib import aclosing
from pathlib import Path

import anyio
import httpx

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel

from runner import Settings, run_pi

SESSION_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")


class ChatIn(BaseModel):
    session_id: str
    message: str


class CancelIn(BaseModel):
    session_id: str


def _sse(event: str, data: dict) -> bytes:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n".encode()


class ClosingStream(StreamingResponse):
    def __init__(self, iterator, on_close, **kwargs):
        self.on_close = on_close
        super().__init__(iterator, **kwargs)

    async def __call__(self, scope, receive, send):
        try:
            await super().__call__(scope, receive, send)
        finally:
            with anyio.CancelScope(shield=True):
                try:
                    await self.body_iterator.aclose()
                finally:
                    self.on_close()


def _version(name):
    directory = Path("/opt/node-v22.23.5/bin")
    try:
        result = subprocess.run([directory / name, "--version"], capture_output=True,
                                text=True, timeout=4, env={"PATH": f"{directory}:/usr/bin:/bin", "PI_OFFLINE": "1"})
        match = re.fullmatch(r"(?:pi\s+)?(v?\d+\.\d+\.\d+(?:[-+][\w.-]+)?)", result.stdout.strip(), re.I)
        if result.returncode == 0 and match:
            return match.group(1)
    except (OSError, subprocess.TimeoutExpired):
        pass
    return None


async def _model_catalog(url):
    expected = "DeepSeek-V4.1-Flash-1017"
    try:
        async with httpx.AsyncClient(timeout=2, trust_env=False) as client:
            result = await client.get(url.rstrip("/") + "/v1/models")
            result.raise_for_status()
            catalog = result.json()
            if any(item.get("id") == expected for item in catalog["data"]):
                return expected, catalog["budget_available"] is True
    except (httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError):
        pass
    return None, False


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings.from_env()
    active: set[str] = set()
    cancel_events: dict[str, asyncio.Event] = {}
    semaphore = asyncio.Semaphore(settings.max_concurrency)
    health_lock = asyncio.Lock()
    health_until = 0.0
    health_values = (None, None, None)

    app = FastAPI(title="pi-bridge")
    app.state.settings = settings
    app.state.active = active
    app.state.cancel_events = cancel_events
    app.state.semaphore = semaphore

    def require_bridge(request: Request) -> None:
        expected = settings.bridge_token
        auth = request.headers.get("authorization", "")
        if (
            not expected
            or not auth.startswith("Bearer ")
            or not hmac.compare_digest(auth[7:], expected)
        ):
            raise HTTPException(
                status_code=401,
                detail={"error": "unauthorized", "code": "BAD_BRIDGE_TOKEN"},
            )

    @app.get("/health")
    async def health(request: Request):
        require_bridge(request)
        nonlocal health_values, health_until
        async with health_lock:
            now = asyncio.get_running_loop().time()
            if now >= health_until:
                node, pi, (model, _) = await asyncio.gather(
                    asyncio.to_thread(_version, "node"), asyncio.to_thread(_version, "pi"),
                    _model_catalog(settings.model_proxy_url),
                )
                health_values = (node, pi, model)
                health_until = now + 10
            node, pi, model = health_values
        ok = all((node, pi, model))
        return JSONResponse(status_code=200 if ok else 503, content={
            "ok": ok, "node": node, "pi": pi, "model_proxy": model,
            "active_runs": len(active), "max": settings.max_concurrency,
        })

    @app.post("/v1/chat/stream")
    async def chat_stream(payload: ChatIn, request: Request):
        require_bridge(request)
        if not SESSION_RE.fullmatch(payload.session_id):
            raise HTTPException(
                status_code=400,
                detail={"error": "invalid_session", "code": "BAD_SESSION_ID"},
            )
        if len(payload.message) > settings.max_message_chars:
            raise HTTPException(
                status_code=400,
                detail={"error": "message_too_long", "code": "MESSAGE_TOO_LONG"},
            )
        model, available = await _model_catalog(settings.model_proxy_url)
        if not model:
            raise HTTPException(503, detail={"code": "MODEL_PROXY_UNAVAILABLE"})
        if not available:
            raise HTTPException(429, detail={"code": "BUDGET_EXHAUSTED"})
        if payload.session_id in active:
            raise HTTPException(
                status_code=409,
                detail={"error": "session_busy", "code": "SESSION_BUSY"},
            )
        if semaphore.locked():
            raise HTTPException(
                status_code=429,
                detail={"error": "server_busy", "code": "SERVER_BUSY"},
            )
        await semaphore.acquire()
        active.add(payload.session_id)
        cancel_event = asyncio.Event()
        cancel_events[payload.session_id] = cancel_event

        async def relay():
            try:
                async with aclosing(run_pi(settings, payload.session_id, payload.message, cancel_event)) as events:
                    async for event in events:
                        yield _sse(event["event"], event["data"])
            except asyncio.CancelledError:
                raise
            except Exception:
                yield _sse(
                    "error",
                    {"message": "bridge failed", "code": "BRIDGE_ERROR"},
                )
                yield _sse("done", {"ok": False})

        def release():
            active.discard(payload.session_id)
            cancel_events.pop(payload.session_id, None)
            semaphore.release()

        return ClosingStream(
            relay(), release,
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @app.post("/v1/chat/cancel")
    async def chat_cancel(payload: CancelIn, request: Request):
        require_bridge(request)
        if not SESSION_RE.fullmatch(payload.session_id):
            raise HTTPException(
                status_code=400,
                detail={"error": "invalid_session", "code": "BAD_SESSION_ID"},
            )
        event = cancel_events.get(payload.session_id)
        if event is not None:
            event.set()
        return {"ok": True}

    return app


app = create_app()