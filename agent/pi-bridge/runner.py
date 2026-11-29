from __future__ import annotations

import asyncio
import json
import os
import re
import signal
from dataclasses import dataclass
from pathlib import Path
from typing import AsyncIterator, Literal, get_args

import anyio

from branding import PublicReply
from privacy import PrivateEndpoints, private_text
from public_structure import ACCESSIONS


ModelId = Literal["DeepSeek-V4.1-Flash-1017", "GLM-5.3-flash", "hy4", "claude-sonnet-5", "claude-opus-5-5"]
MODELS = get_args(ModelId)
DEFAULT_MODEL = MODELS[0]


@dataclass
class Settings:
    bridge_token: str = ""
    pi_web_run: str = "/usr/local/bin/pi-web-run"
    sudo_path: str = "/usr/bin/sudo"
    pi_user: str = "piagent"
    session_dir: Path = Path("/var/lib/pi-bridge/sessions")
    account_db: Path = Path("/var/lib/pi-bridge/accounts/chat.db")
    max_message_chars: int = 4000
    run_timeout: float = 600
    max_concurrency: int = 2
    model_proxy_url: str = "http://127.0.0.1:9200"

    @classmethod
    def from_env(cls) -> "Settings":
        return cls(
            bridge_token=os.getenv("BRIDGE_TOKEN", ""),
            pi_web_run=os.getenv("PI_WEB_RUN", "/usr/local/bin/pi-web-run"),
            sudo_path=os.getenv("PI_SUDO", "/usr/bin/sudo"),
            pi_user=os.getenv("PI_USER", "piagent"),
            session_dir=Path(
                os.getenv("PI_SESSION_DIR", "/var/lib/pi-bridge/sessions")
            ),
            account_db=Path(os.getenv("ACCOUNT_DB", "/var/lib/pi-bridge/accounts/chat.db")),
            max_message_chars=int(os.getenv("MAX_MESSAGE_CHARS", "4000")),
            run_timeout=float(os.getenv("RUN_TIMEOUT", "600")),
            max_concurrency=int(os.getenv("MAX_CONCURRENCY", "2")),
            model_proxy_url=os.getenv(
                "MODEL_PROXY_URL", "http://127.0.0.1:9200"
            ),
        )


def build_command(settings: Settings, session_id: str, model: str = DEFAULT_MODEL) -> list[str]:
    if model not in MODELS:
        raise ValueError("unsupported model")
    if settings.sudo_path:
        return [
            settings.sudo_path,
            "-u",
            settings.pi_user,
            "--",
            settings.pi_web_run,
            "--supervised",
            session_id,
            model,
        ]
    return [settings.pi_web_run, session_id, model]


_CREDENTIAL_PATTERNS = (
    re.compile(r"(-u\s+)[^\s]+:[^\s]+"),
    re.compile(r"(Authorization:\s*)(?:(?:Bearer|Basic)\s+)?[^\s\'\"]+", re.I),
    re.compile(r"(Bearer\s+)[A-Za-z0-9._~+/=-]+"),
    re.compile(r"\bsk-[A-Za-z0-9_-]+"),
)


def redact(text: str) -> str:
    out = str(text)
    out = _CREDENTIAL_PATTERNS[0].sub(r"\1[redacted]", out)
    out = _CREDENTIAL_PATTERNS[1].sub(r"\1[redacted]", out)
    out = _CREDENTIAL_PATTERNS[2].sub(r"\1[redacted]", out)
    out = _CREDENTIAL_PATTERNS[3].sub("[redacted]", out)
    return private_text(out)


def map_event(obj: dict) -> list[dict]:
    kind = obj.get("type")
    if kind in ("agent_start", "turn_start"):
        return [{"event": "status", "data": {"message": "thinking"}}]
    if kind == "message_update":
        event = obj.get("assistantMessageEvent") or {}
        if event.get("type") == "text_delta":
            return [
                {"event": "text", "data": {"delta": str(event.get("delta", ""))}}
            ]
        return []
    if kind == "tool_execution_start":
        args = obj.get("args") or {}
        summary = args.get("action") or args.get("command") or args.get("path") or obj.get("toolName", "")
        return [
            {
                "event": "tool",
                "data": {
                    "phase": "start",
                    "name": private_text(str(obj.get("toolName", ""))),
                    "summary": redact(str(summary))[:300],
                },
            }
        ]
    if kind == "tool_execution_end":
        data = {
            "phase": "end",
            "name": private_text(str(obj.get("toolName", ""))),
            "ok": not bool(obj.get("isError", False)),
        }
        if "durationMs" in obj:
            data["duration_ms"] = obj["durationMs"]
        if data["name"] == "public_structure" and data["ok"]:
            result = obj.get("result")
            details = result.get("details") if isinstance(result, dict) else None
            action = details.get("action") if isinstance(details, dict) else None
            if action in ACCESSIONS:
                data["accession"] = action
            else:
                data["ok"] = False
        return [{"event": "tool", "data": data}]
    if kind == "message_end":
        message = obj.get("message") or {}
        usage = message.get("usage")
        if message.get("role") != "assistant":
            return []
        events = []
        if usage:
            cost = usage.get("cost") or 0
            if isinstance(cost, dict):
                cost = cost.get("total") or 0
            events.append({"event": "usage", "data": {
                "input_tokens": sum(int(usage.get(key) or 0) for key in ("input", "cacheRead", "cacheWrite")),
                "output_tokens": int(usage.get("output") or 0),
                "cost": float(cost),
            }})
        if message.get("stopReason") == "aborted":
            events.append({"event": "done", "data": {"ok": False, "aborted": True}})
        elif message.get("stopReason") == "length":
            events.append({"event": "error", "data": {"code": "OUTPUT_LIMIT",
                           "message": "Model output limit reached. Try a shorter request."}})
        elif message.get("stopReason") == "error" or message.get("errorMessage"):
            events.append(_pi_error(str(message.get("errorMessage", ""))))
        return events
    if kind == "agent_settled":
        aborted = bool(obj.get("aborted"))
        return [{"event": "done", "data": {"ok": not aborted, **({"aborted": True} if aborted else {})}}]
    if kind in ("error", "agent_error"):
        return [_pi_error(str(obj.get("message", "")))]
    return []


def _pi_error(detail):
    if any(marker in detail.lower() for marker in ("budget_exhausted", "daily budget exhausted")):
        return {"event": "error", "data": {"code": "BUDGET_EXHAUSTED", "message": "daily budget exhausted"}}
    return {"event": "error", "data": {"code": "AGENT_ERROR", "message": "model request failed"}}


async def _stop(proc, supervised):
    if proc.stdin:
        proc.stdin.close()
    if supervised:
        # The same-UID supervisor receives EOF and reaps Pi and its tools.
        try:
            await asyncio.wait_for(proc.wait(), 2)
            return
        except asyncio.TimeoutError:
            pass
    for sig in (signal.SIGTERM, signal.SIGKILL):
        try:
            os.killpg(proc.pid, sig)
        except (PermissionError, ProcessLookupError):
            pass
        try:
            await asyncio.wait_for(proc.wait(), 1)
            return
        except asyncio.TimeoutError:
            pass


async def run_pi(settings: Settings, session_id: str, message: str,
                 cancel_event: asyncio.Event | None = None, *, model: ModelId = DEFAULT_MODEL,
                 workspace_context: str = "") -> AsyncIterator[dict]:
    supervised = bool(settings.sudo_path)
    try:
        proc = await asyncio.create_subprocess_exec(
            *build_command(settings, session_id, model),
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL, start_new_session=True, limit=2 * 1024 * 1024,
        )
    except OSError:
        yield {"event": "error", "data": {"code": "RUN_FAILED", "message": "ProteinMind Agent failed to start"}}
        yield {"event": "done", "data": {"ok": False}}
        return

    cancel_task = asyncio.create_task(cancel_event.wait()) if cancel_event else None
    read_task = None
    terminal = None
    failure = None
    total_bytes = 0
    public_reply = PublicReply()
    private_endpoints = PrivateEndpoints()
    deadline = asyncio.get_running_loop().time() + settings.run_timeout

    async def wait_or_cancel(task):
        waiters = [task, cancel_task] if cancel_task else [task]
        finished, _ = await asyncio.wait(waiters, timeout=max(0, deadline - asyncio.get_running_loop().time()),
                                         return_when=asyncio.FIRST_COMPLETED)
        if cancel_task in finished:
            return None
        if task not in finished:
            raise asyncio.TimeoutError
        return task.result()

    try:
        payload = {"message": message, "workspace_context": workspace_context} if workspace_context else message
        data = (json.dumps(payload, ensure_ascii=False) + "\n").encode() if supervised else message.encode()
        proc.stdin.write(data)
        await proc.stdin.drain()
        if not supervised:
            proc.stdin.close()
        while True:
            read_task = asyncio.create_task(proc.stdout.readline())
            line = await wait_or_cancel(read_task)
            if line is None:
                terminal = {"ok": False, "aborted": True}
                break
            if not line:
                read_task = asyncio.create_task(proc.wait())
                code = await wait_or_cancel(read_task)
                if code is None:
                    terminal = {"ok": False, "aborted": True}
                elif code or terminal is None:
                    failure = {"message": "ProteinMind Agent run failed", "code": "RUN_FAILED"}
                break
            total_bytes += len(line)
            if total_bytes > 64 * 1024 * 1024:
                raise ValueError("output limit")
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(obj, dict):
                continue
            for event in map_event(obj):
                if event["event"] == "done":
                    if terminal is None:
                        terminal = event["data"]
                elif event["event"] == "error":
                    failure = event["data"]
                elif event["event"] == "text":
                    delta = public_reply.push(private_endpoints.push(event["data"]["delta"]))
                    if delta:
                        yield {"event": "text", "data": {"delta": delta}}
                else:
                    yield event
            if failure:
                break
    except asyncio.TimeoutError:
        failure = {"message": "run timed out", "code": "TIMEOUT"}
    except (ValueError, OSError, TypeError):
        failure = {"message": "ProteinMind Agent run failed", "code": "RUN_FAILED"}
    finally:
        with anyio.CancelScope(shield=True):
            for task in (read_task, cancel_task):
                if task:
                    task.cancel()
            await asyncio.gather(*(t for t in (read_task, cancel_task) if t), return_exceptions=True)
            if proc.returncode is None:
                # Drain output during shutdown so a full pipe cannot block wait().
                drain = asyncio.create_task(_discard(proc.stdout))
                try:
                    await _stop(proc, supervised)
                finally:
                    drain.cancel()
                    await asyncio.gather(drain, return_exceptions=True)
    tail = public_reply.push(private_endpoints.finish(), final=True)
    if tail:
        yield {"event": "text", "data": {"delta": tail}}
    if failure:
        yield {"event": "error", "data": failure}
        terminal = {"ok": False}
    yield {"event": "done", "data": terminal}


async def _discard(stream):
    while await stream.read(65536):
        pass
