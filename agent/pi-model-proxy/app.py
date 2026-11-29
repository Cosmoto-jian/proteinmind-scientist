from __future__ import annotations

from contextlib import asynccontextmanager
import hmac
import json
import os
from dataclasses import dataclass
from pathlib import Path

import anyio
import httpx
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse

from budget import Budget

# The installer copies this root-owned catalog to the local Pi provider directory.
_provider = json.loads(Path(__file__).with_name("models.json").read_text())["providers"]["local"]
MODELS = tuple(item["id"] for item in _provider["models"])
MAX_TOKENS = 8192


@dataclass
class Settings:
    autodl_api_key: str = ""
    autodl_base_url: str = "https://www.autodl.art/api/v1"
    token_limit: int = 2_000_000
    request_limit: int = 500
    usage_path: Path = Path("/var/lib/pi-proxy/usage.json")
    client_key: str = ""

    @classmethod
    def from_env(cls) -> "Settings":
        return cls(
            autodl_api_key=os.getenv("AUTODL_API_KEY", ""),
            autodl_base_url=os.getenv("AUTODL_BASE_URL", "https://www.autodl.art/api/v1"),
            token_limit=int(os.getenv("DAILY_TOKEN_BUDGET", "2000000")),
            request_limit=int(os.getenv("DAILY_REQUEST_BUDGET", "500")),
            usage_path=Path(os.getenv("USAGE_PATH", "/var/lib/pi-proxy/usage.json")),
            client_key=os.getenv("PROXY_CLIENT_KEY", ""),
        )


def _client_ok(request: Request, settings: Settings) -> bool:
    if not settings.client_key:
        return False
    auth = request.headers.get("authorization", "")
    return auth.startswith("Bearer ") and hmac.compare_digest(
        auth[7:], settings.client_key
    )


def create_app(
    settings: Settings | None = None,
    upstream_client: httpx.AsyncClient | None = None,
) -> FastAPI:
    settings = settings or Settings.from_env()
    budget = Budget(settings.usage_path, settings.token_limit, settings.request_limit)
    client = upstream_client or httpx.AsyncClient(
        timeout=httpx.Timeout(60.0, read=660.0)
    )
    upstream_url = settings.autodl_base_url.rstrip("/") + "/chat/completions"
    headers = {"Authorization": f"Bearer {settings.autodl_api_key}"}

    @asynccontextmanager
    async def lifespan(_app):
        yield
        if upstream_client is None:
            await client.aclose()

    app = FastAPI(title="pi-model-proxy", lifespan=lifespan)
    app.state.settings = settings
    app.state.budget = budget

    @app.get("/v1/models")
    def models():
        return {
            "object": "list",
            "budget_available": budget.available(),
            "data": [{"id": model, "object": "model"} for model in MODELS],
        }

    @app.post("/v1/chat/completions")
    async def completions(request: Request):
        if not _client_ok(request, settings):
            return JSONResponse(
                status_code=401,
                content={
                    "error": {
                        "message": "unauthorized",
                        "type": "authentication_error",
                    }
                },
            )
        try:
            payload = await request.json()
        except Exception:
            return JSONResponse(status_code=400, content={"error": {"message": "bad json", "type": "invalid_request_error"}})
        if not isinstance(payload, dict):
            return JSONResponse(
                status_code=400,
                content={"error": {"message": "bad body", "type": "invalid_request_error"}},
            )
        if payload.get("model") not in MODELS:
            return JSONResponse(
                status_code=400,
                content={
                    "error": {
                        "message": "model not allowed",
                        "type": "invalid_request_error",
                    }
                },
            )
        if payload.get("n", 1) != 1:
            return _error(400, "one completion per request", "invalid_request_error")
        try:
            requested = int(payload.pop("max_completion_tokens", payload.get("max_tokens", MAX_TOKENS)))
        except (TypeError, ValueError):
            return _error(400, "invalid output limit", "invalid_request_error")
        payload["max_tokens"] = max(1, min(requested, MAX_TOKENS))
        # Include tool schemas, historical tool results, UTF-8 and template overhead.
        # This conservative reservation is reconciled against the provider's actual usage.
        prompt_bound = len(json.dumps(payload, ensure_ascii=False).encode()) + 64
        reservation = budget.reserve(prompt_bound, payload["max_tokens"])
        if reservation is None:
            return _error(429, "daily budget exhausted (budget_exhausted)", "budget_exhausted")
        payload["max_tokens"] = reservation[2]
        streaming = bool(payload.get("stream"))
        if streaming:
            payload["stream_options"] = {"include_usage": True}

        try:
            req = client.build_request("POST", upstream_url, json=payload, headers=headers)
            response = await client.send(req, stream=streaming)
        except httpx.RequestError:
            # Upstream may already be generating. Retain the reservation if usage is unknown.
            return _error(502, "model service unavailable", "upstream_error")
        if not response.is_success:
            budget.settle(reservation, 0)
            await response.aclose()
            return _error(response.status_code, "model service rejected request", "upstream_error")

        if streaming:
            if "text/event-stream" not in response.headers.get("content-type", "").lower():
                await response.aclose()
                return _error(502, "invalid model stream", "upstream_error")
            return AccountedStream(response, budget, reservation)
        try:
            total = _usage(response.json())
        except (ValueError, TypeError):
            return _error(502, "invalid model response", "upstream_error")
        if total is not None:
            budget.settle(reservation, total)
        return Response(content=response.content, media_type="application/json")

    return app


def _error(status, message, kind):
    return JSONResponse(status_code=status, content={"error": {"message": message, "type": kind}})


def _usage(obj):
    usage = obj.get("usage") if isinstance(obj, dict) else None
    if not isinstance(usage, dict):
        return None
    total = usage.get("total_tokens")
    if total is None:
        inputs, outputs = usage.get("prompt_tokens"), usage.get("completion_tokens")
        if type(inputs) is int and type(outputs) is int and min(inputs, outputs) >= 0:
            total = inputs + outputs
    return total if type(total) is int and total >= 0 else None


class AccountedStream(StreamingResponse):
    def __init__(self, upstream, budget, reservation):
        self.upstream = upstream
        self.budget = budget
        self.reservation = reservation
        self.tokens = None
        self.completed = False
        super().__init__(self.lines(), media_type="text/event-stream",
                         headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    async def lines(self):
        async for line in self.upstream.aiter_lines():
            if line.startswith("data:") and line[5:].strip() == "[DONE]":
                self.completed = True
            elif line.startswith("data:"):
                try:
                    # Some providers stream intermediate counts. Only the final chunk
                    # before [DONE] can reduce the reservation.
                    self.tokens = _usage(json.loads(line[5:]))
                except ValueError:
                    self.tokens = None
            yield (line + "\n").encode()

    async def __call__(self, scope, receive, send):
        try:
            await super().__call__(scope, receive, send)
        finally:
            with anyio.CancelScope(shield=True):
                try:
                    await self.upstream.aclose()
                finally:
                    if self.completed and self.tokens is not None:
                        self.budget.settle(self.reservation, self.tokens)


app = create_app()
