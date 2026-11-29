from __future__ import annotations

import json
from contextlib import asynccontextmanager
from typing import AsyncIterator

import httpx

from app.config import Settings


class BridgeError(Exception):
    def __init__(self, status: int, message: str, *, retry_after: int | None = None):
        super().__init__(message)
        self.status = status
        self.message = message
        self.retry_after = retry_after


class BridgeClient:
    def __init__(
        self,
        base_url: str,
        token: str,
        transport: httpx.AsyncBaseTransport | None = None,
    ):
        self._client = httpx.AsyncClient(
            base_url=base_url.rstrip("/"),
            headers={"Authorization": f"Bearer {token}"},
            timeout=httpx.Timeout(30.0, read=660.0),
            trust_env=False,
            transport=transport,
        )

    async def stream(
        self, session_id: str, message: str
    ) -> AsyncIterator[dict]:
        async with self.open_stream(session_id, message) as events:
            async for event in events:
                yield event

    @asynccontextmanager
    async def open_stream(self, session_id, message):
        payload = {"session_id": session_id, "message": message}
        async with self._open_events("/v1/chat/stream", payload, {}) as events:
            yield events

    @asynccontextmanager
    async def open_account_stream(self, user_id: str, session_id: str, message: str, model: str):
        async with self._open_events(
            "/v1/account/stream", {"session_id": session_id, "message": message, "model": model},
            {"X-PM-User": user_id},
        ) as events:
            yield events

    @asynccontextmanager
    async def _open_events(self, path, payload, headers):
        async with self._client.stream(
            "POST", path, headers=headers, json=payload,
        ) as response:
            if not response.is_success:
                await response.aread()
                self._check(response)
            yield self._events(response)

    @staticmethod
    def _check(response):
        if response.is_success:
            return
        try:
            code = response.json()["detail"]["code"]
        except (TypeError, KeyError, ValueError):
            code = ""
        code = code if isinstance(code, str) else ""
        delay = response.headers.get("Retry-After", "")
        retry_after = None
        if response.status_code == 429 and code in {"RATE_LIMIT", "RATE_LIMITED"}:
            if len(delay) <= 5 and delay.isascii() and delay.isdigit() and 0 < int(delay) <= 86400:
                retry_after = int(delay)
        raise BridgeError(response.status_code, code, retry_after=retry_after)

    async def _json(self, method: str, path: str, **kwargs):
        try:
            response = await self._client.request(method, path, timeout=10.0, **kwargs)
            self._check(response)
            return response.json()
        except (ValueError, httpx.HTTPError) as exc:
            raise BridgeError(503, "bridge unavailable") from exc

    async def account_history(self, user_id: str, session_id: str):
        return await self._json("GET", "/v1/account/history",
                                headers={"X-PM-User": user_id, "X-Session-Id": session_id})

    async def account_sessions(self, user_id: str):
        return await self._json("GET", "/v1/account/sessions", headers={"X-PM-User": user_id})

    async def account_results(self, user_id: str, session_id: str):
        return await self._json("GET", "/v1/account/results",
                                headers={"X-PM-User": user_id, "X-Session-Id": session_id})

    async def research_catalog(self, user_id: str):
        return await self._json("GET", "/v1/account/research/catalog", headers={"X-PM-User": user_id})

    async def account_cancel(self, user_id: str, session_id: str):
        return await self._json("POST", "/v1/account/cancel",
                                headers={"X-PM-User": user_id}, json={"session_id": session_id})

    async def chat_metadata(self, limit: int):
        return await self._json("GET", "/v1/admin/chats", params={"limit": limit})

    async def _events(self, response):
        event = "message"
        data_lines: list[str] = []
        async for line in response.aiter_lines():
            if line == "":
                if data_lines:
                    yield self._event(event, data_lines)
                event = "message"
                data_lines = []
                continue
            if line.startswith(":"):
                continue
            if line.startswith("event:"):
                event = line[6:].strip()
            elif line.startswith("data:"):
                data_lines.append(line[5:].lstrip())
        if data_lines:
            yield self._event(event, data_lines)

    @staticmethod
    def _event(event: str, data_lines: list[str]) -> dict:
        raw = "\n".join(data_lines)
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            data = {"raw": raw}
        return {"event": event, "data": data}

    async def cancel(self, session_id: str) -> None:
        try:
            response = await self._client.post("/v1/chat/cancel", json={"session_id": session_id}, timeout=3)
        except httpx.HTTPError as exc:
            raise BridgeError(503, "bridge unavailable") from exc
        if response.status_code == 404:
            return
        if response.status_code >= 400:
            raise BridgeError(
                response.status_code,
                response.text[:300],
            )

    async def health(self) -> dict:
        response = await self._client.get("/health", timeout=6.0)
        if response.status_code >= 400:
            raise BridgeError(response.status_code, response.text[:300])
        return response.json()

    async def aclose(self) -> None:
        await self._client.aclose()


def create_bridge_client(settings: Settings) -> BridgeClient:
    return BridgeClient(settings.bridge_url, settings.bridge_token)
