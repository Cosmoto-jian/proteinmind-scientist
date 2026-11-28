from __future__ import annotations

import json
from contextlib import asynccontextmanager
from typing import AsyncIterator

import httpx

from app.config import Settings


class BridgeError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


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
        async with self._client.stream(
            "POST", "/v1/chat/stream", json={"session_id": session_id, "message": message},
        ) as response:
            if response.status_code >= 400:
                await response.aread()
                try:
                    code = response.json()["detail"]["code"]
                except (TypeError, KeyError, ValueError):
                    code = ""
                raise BridgeError(response.status_code, code)
            yield self._events(response)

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