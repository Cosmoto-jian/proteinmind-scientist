from __future__ import annotations

import asyncio
import json
import re
import sqlite3
import time
import uuid
from contextlib import aclosing, asynccontextmanager, closing, contextmanager
from dataclasses import asdict
import anyio
import httpx
from typing import AsyncIterator

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, StreamingResponse

from app.admin import router as admin_router
from app.bridge import BridgeClient, BridgeError, create_bridge_client
from app.config import Settings
from app.db import cleanup, connect_db, init_db, recover_interrupted
from app.identity import authenticated_user, install_identity
from app.membership import production_membership
from app.waffo import checkout_enabled, router as billing_router
from app.models import CATALOG, DEFAULT_MODEL
from app.schemas import CancelIn, ChatIn, SubmissionIn
from app.security import (
    client_ip,
    enforce_rate_limit,
    enforce_rate_limits,
    hash_ip,
    now_iso,
    require_access_code,
)

SESSION_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
MAX_TURNS = 30
MAX_INPUT_CHARS = 20_000


def _sse(event: str, data: dict) -> bytes:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n".encode()


async def stream_chat(
    settings: Settings,
    session_id: str,
    message: str,
    bridge: BridgeClient,
    active_sessions: set[str] | None = None,
    bridge_events: AsyncIterator | None = None,
) -> AsyncIterator[bytes]:
    conn = connect_db(settings.db_path)
    assistant_id = None
    content = ""
    tool_log: list[dict] = []
    usage = {"input_tokens": 0, "output_tokens": 0, "cost": 0}
    status = "streaming"
    next_checkpoint = 0.0
    text_started = False

    def checkpoint(force=False):
        nonlocal next_checkpoint
        now = time.monotonic()
        if not force and now < next_checkpoint:
            return
        conn.execute(
            "update chat_messages set content=?, tool_log_json=?, input_tokens=?, output_tokens=?, cost=? "
            "where id=?",
            (content, json.dumps(tool_log, ensure_ascii=False), usage["input_tokens"],
             usage["output_tokens"], usage["cost"], assistant_id),
        )
        conn.commit()
        next_checkpoint = now + 1.0

    try:
        session = conn.execute(
            "select * from chat_sessions where id=?", (session_id,)
        ).fetchone()
        if session is None:
            now = now_iso()
            conn.execute(
                "insert into chat_sessions(id,created_at,last_active_at,ip_hash,turns,input_chars,status) "
                "values(?,?,?,?,0,0,'active')",
                (session_id, now, now, ""),
            )
            turns = 0
        else:
            turns = session["turns"]
        now = now_iso()
        conn.execute(
            "insert into chat_messages(session_id,role,content,status,created_at) "
            "values(?, 'user', ?, 'complete', ?)",
            (session_id, message, now),
        )
        cur = conn.execute(
            "insert into chat_messages(session_id,role,content,tool_log_json,status,created_at) "
            "values(?, 'assistant', '', '[]', 'streaming', ?)",
            (session_id, now),
        )
        assistant_id = cur.lastrowid
        conn.execute(
            "update chat_sessions set turns=?, input_chars=input_chars+?, "
            "last_active_at=?, status='active' where id=?",
            (turns + 1, len(message), now, session_id),
        )
        conn.commit()
        yield _sse(
            "meta",
            {
                "session_id": session_id,
                "model": DEFAULT_MODEL,
                "remaining_turns": max(0, MAX_TURNS - (turns + 1)),
            },
        )

        try:
            async with aclosing(bridge_events if bridge_events is not None else bridge.stream(session_id, message)) as events:
                async for event in events:
                    name = event.get("event", "message")
                    data = event.get("data", {})
                    if name == "text":
                        content += str(data.get("delta", ""))
                        checkpoint(force=not text_started)
                        text_started = True
                        yield _sse("text", data)
                    elif name == "tool":
                        entry = {
                            "phase": data.get("phase"),
                            "name": data.get("name"),
                            "summary": str(data.get("summary", ""))[:300],
                        }
                        if "ok" in data:
                            entry["ok"] = data["ok"]
                        if "duration_ms" in data:
                            entry["duration_ms"] = data["duration_ms"]
                        if len(tool_log) < 100:
                            tool_log.append(entry)
                            checkpoint(force=True)
                        yield _sse("tool", data)
                    elif name == "usage":
                        usage["input_tokens"] += int(data.get("input_tokens", 0) or 0)
                        usage["output_tokens"] += int(data.get("output_tokens", 0) or 0)
                        usage["cost"] += float(data.get("cost", 0) or 0)
                        checkpoint(force=True)
                        yield _sse("usage", usage)
                    elif name == "status":
                        yield _sse("status", data)
                    elif name == "error":
                        status = "error"
                        yield _sse("error", data)
                        yield _sse("done", {"ok": False})
                        break
                    elif name == "done":
                        status = "interrupted" if data.get("aborted") else ("complete" if data.get("ok") else "error")
                        yield _sse("done", data)
                        break
                else:
                    status = "interrupted"
                    yield _sse("error", {"code": "BRIDGE_EOF", "message": "bridge stream ended"})
                    yield _sse("done", {"ok": False})
        except BridgeError as exc:
            status = "error"
            yield _sse(
                "error",
                {"message": "bridge unavailable", "code": f"BRIDGE_{exc.status}"},
            )
            yield _sse("done", {"ok": False})
        except asyncio.CancelledError:
            raise
        except Exception:
            status = "error"
            yield _sse("error", {"message": "stream failed", "code": "STREAM_ERROR"})
            yield _sse("done", {"ok": False})
    finally:
        disconnected = status == "streaming"
        if disconnected:
            status = "interrupted"
        try:
            if assistant_id is not None:
                conn.execute(
                    "update chat_messages set content=?, tool_log_json=?, status=?, "
                    "input_tokens=?, output_tokens=?, cost=? where id=?",
                    (content, json.dumps(tool_log, ensure_ascii=False), status, usage["input_tokens"],
                     usage["output_tokens"], usage["cost"], assistant_id),
                )
                conn.commit()
        finally:
            conn.close()
            if disconnected:
                with anyio.move_on_after(3, shield=True):
                    try:
                        await bridge.cancel(session_id)
                    except (httpx.HTTPError, BridgeError):
                        pass
            if active_sessions is not None:
                active_sessions.discard(session_id)


class ChatResponse(StreamingResponse):
    def __init__(self, iterator, upstream, release=None, **kwargs):
        self.upstream = upstream
        self.release = release
        super().__init__(iterator, **kwargs)

    async def __call__(self, scope, receive, send):
        try:
            await super().__call__(scope, receive, send)
        finally:
            with anyio.CancelScope(shield=True):
                try:
                    await self.body_iterator.aclose()
                finally:
                    try:
                        await self.upstream.__aexit__(None, None, None)
                    finally:
                        if self.release is not None:
                            self.release()


def _limit_chat_ip(conn, request, settings, *, account=False):
    ip_hash = hash_ip(client_ip(request), settings.ip_hash_salt)
    if account:
        enforce_rate_limits(conn, ip_hash, (("chat", 30, 600), ("chat_day", 100, 86400)))
    else:
        enforce_rate_limit(conn, "chat", ip_hash, 5, 600)
        enforce_rate_limit(conn, "chat_day", ip_hash, 20, 86400)
    return ip_hash


def _account_session_id(value: str) -> str:
    try:
        return str(uuid.UUID(value))
    except ValueError as exc:
        raise HTTPException(422, detail={"code": "BAD_SESSION_ID"}) from exc


async def _relay_account_events(events):
    try:
        async with aclosing(events):
            async for event in events:
                yield _sse(event["event"], event["data"])
                if event["event"] == "done":
                    return
        code = "BRIDGE_EOF"
    except httpx.HTTPError:
        code = "BRIDGE_UNAVAILABLE"
    yield _sse("error", {"code": code, "message": "bridge stream ended"})
    yield _sse("done", {"ok": False})


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings.from_env()
    if settings.chat_auth_mode not in {"neon", "legacy"}:
        raise ValueError("CHAT_AUTH_MODE must be neon or legacy")
    legacy_chat = settings.chat_auth_mode == "legacy"
    bridge = create_bridge_client(settings)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        conn = connect_db(settings.db_path)
        try:
            init_db(conn, legacy_chat=legacy_chat)
            if legacy_chat:
                recover_interrupted(conn)
            cleanup(conn, legacy_chat=legacy_chat)
        finally:
            conn.close()
        yield
        await bridge.aclose()

    application = FastAPI(title="ProteinMind Scientist", lifespan=lifespan)
    application.state.settings = settings
    application.state.bridge = bridge
    application.state.active_sessions = set()
    application.include_router(admin_router)
    install_identity(application)

    @application.exception_handler(BridgeError)
    async def bridge_error(request, exc):
        codes = {
            "BUDGET_EXHAUSTED", "SESSION_BUSY", "SERVER_BUSY", "MODEL_PROXY_UNAVAILABLE",
            "NOT_FOUND", "BAD_SESSION_ID", "TURN_LIMIT", "INPUT_LIMIT", "RATE_LIMIT",
            "RATE_LIMITED", "MESSAGE_TOO_LONG", "BAD_MESSAGE", "BACKUP_BUSY", "RESULTS_UNAVAILABLE",
            "MODEL_UNAVAILABLE", "UNKNOWN_MODEL",
            "BAD_RESEARCH_REQUEST", "ALIGNMENT_NOT_FOUND", "INCOMPATIBLE_ALIGNMENT",
        }
        if exc.message in codes and 400 <= exc.status < 600:
            headers = {"Retry-After": str(exc.retry_after)} if exc.retry_after is not None else None
            return JSONResponse({"detail": {"code": exc.message}}, status_code=exc.status, headers=headers)
        return JSONResponse({"detail": {"code": "BRIDGE_UNAVAILABLE"}}, status_code=503)

    @application.middleware("http")
    async def origin_guard(request: Request, call_next):
        origin = request.headers.get("origin")
        if origin and origin not in settings.allowed_origins:
            return JSONResponse(
                status_code=403, content={"detail": "origin not allowed"}
            )
        return await call_next(request)

    @application.get("/api/health")
    async def health(request: Request):
        db_status = "error"
        try:
            conn = connect_db(settings.db_path)
            try:
                conn.execute("update rate_events set kind=kind where 0")
                conn.rollback()
                db_status = "ok"
            finally:
                conn.close()
        except Exception:
            pass
        bridge_status = "error"
        try:
            info = await request.app.state.bridge.health()
            if info.get("ok") is True:
                bridge_status = "ok"
        except (BridgeError, httpx.HTTPError, ValueError):
            pass
        ok = db_status == bridge_status == "ok"
        return JSONResponse(status_code=200 if ok else 503, content={
            "status": "ok" if ok else "error", "db": db_status, "bridge": bridge_status,
        })

    legacy = APIRouter(dependencies=[Depends(require_access_code)])

    @legacy.post("/api/chat/unlock")
    def unlock():
        return {"ok": True}

    @legacy.post("/api/chat/stream")
    async def chat_stream(payload: ChatIn, request: Request):
        s = request.app.state.settings
        if payload.model != DEFAULT_MODEL:
            raise HTTPException(422, detail={"code": "UNKNOWN_MODEL"})
        session_id = payload.session_id or uuid.uuid4().hex
        if not SESSION_RE.match(session_id):
            raise HTTPException(
                status_code=422,
                detail={"error": "invalid_session", "code": "BAD_SESSION_ID"},
            )
        active = request.app.state.active_sessions
        if session_id in active:
            raise HTTPException(
                status_code=409,
                detail={"error": "session_busy", "code": "SESSION_BUSY"},
            )
        conn = connect_db(s.db_path)
        try:
            ip_hash = _limit_chat_ip(conn, request, s)
            session = conn.execute(
                "select * from chat_sessions where id=?", (session_id,)
            ).fetchone()
            if session is None:
                now = now_iso()
                conn.execute(
                    "insert into chat_sessions(id,created_at,last_active_at,ip_hash,turns,input_chars,status) "
                    "values(?,?,?,?,0,0,'active')",
                    (session_id, now, now, ip_hash),
                )
                conn.commit()
                turns, input_chars = 0, 0
            else:
                turns = session["turns"]
                input_chars = session["input_chars"]
            if turns >= MAX_TURNS:
                raise HTTPException(
                    status_code=429,
                    detail={"error": "turn_limit", "code": "TURN_LIMIT"},
                )
            if input_chars + len(payload.message) > MAX_INPUT_CHARS:
                raise HTTPException(
                    status_code=429,
                    detail={"error": "input_limit", "code": "INPUT_LIMIT"},
                )
        finally:
            conn.close()
        active.add(session_id)
        bridge = request.app.state.bridge
        upstream = bridge.open_stream(session_id, payload.message)
        try:
            events = await upstream.__aenter__()
        except BaseException as exc:
            active.discard(session_id)
            if isinstance(exc, httpx.HTTPError):
                raise HTTPException(503, detail={"code": "BRIDGE_UNAVAILABLE"}) from exc
            raise
        return ChatResponse(
            stream_chat(s, session_id, payload.message, bridge, bridge_events=events),
            upstream, lambda: active.discard(session_id),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @legacy.get("/api/chat/history")
    def chat_history(request: Request):
        s = request.app.state.settings
        session_id = request.headers.get("x-session-id", "")
        if not SESSION_RE.match(session_id):
            raise HTTPException(
                status_code=422,
                detail={"error": "invalid_session", "code": "BAD_SESSION_ID"},
            )
        conn = connect_db(s.db_path)
        try:
            session = conn.execute(
                "select * from chat_sessions where id=?", (session_id,)
            ).fetchone()
            if session is None:
                raise HTTPException(
                    status_code=404,
                    detail={"error": "session_not_found", "code": "NOT_FOUND"},
                )
            rows = conn.execute(
                "select role,content,tool_log_json,status,created_at from chat_messages "
                "where session_id=? order by id",
                (session_id,),
            ).fetchall()
            messages = [
                {
                    "role": row["role"],
                    "content": row["content"],
                    "status": row["status"],
                    "created_at": row["created_at"],
                    "tool_log": json.loads(row["tool_log_json"] or "[]"),
                }
                for row in rows
            ]
            return {
                "session_id": session_id,
                "turns": session["turns"],
                "remaining_turns": max(0, MAX_TURNS - session["turns"]),
                "messages": messages,
            }
        finally:
            conn.close()

    @legacy.post("/api/chat/cancel")
    async def chat_cancel(payload: CancelIn, request: Request):
        try:
            await request.app.state.bridge.cancel(payload.session_id)
        except BridgeError as exc:
            raise HTTPException(
                status_code=502,
                detail={"error": "bridge_error", "code": f"BRIDGE_{exc.status}"},
            ) from exc
        return {"ok": True}

    account = APIRouter(prefix="/api/chat")

    @contextmanager
    def account_db():
        try:
            with closing(connect_db(settings.db_path)) as conn:
                yield conn
        except sqlite3.Error as exc:
            raise HTTPException(503, detail={"code": "GATEWAY_UNAVAILABLE"}) from exc

    @account.get("/models")
    def account_models(user: str = Depends(authenticated_user)):
        with account_db() as conn:
            member, expires = production_membership(conn, user)
        return JSONResponse({
            "default_model": DEFAULT_MODEL, "models": [asdict(m) for m in CATALOG.values()],
            "member": member, "expires_at": expires, "checkout_url": "/membership/",
            "checkout_enabled": checkout_enabled(user),
        }, headers={"Cache-Control": "no-store"})

    @account.post("/stream")
    async def account_stream(payload: ChatIn, request: Request, user: str = Depends(authenticated_user)):
        session_id = _account_session_id(payload.session_id) if payload.session_id else str(uuid.uuid4())
        model = CATALOG.get(payload.model)
        if model is None:
            raise HTTPException(422, detail={"code": "UNKNOWN_MODEL"})
        if not model.available:
            raise HTTPException(503, detail={"code": "MODEL_UNAVAILABLE"})
        with account_db() as conn:
            if model.tier == "pro" and not production_membership(conn, user)[0]:
                raise HTTPException(403, detail={"code": "MEMBERSHIP_REQUIRED"})
            _limit_chat_ip(conn, request, settings, account=True)
        upstream = request.app.state.bridge.open_account_stream(user, session_id, payload.message, model.id)
        try:
            events = await upstream.__aenter__()
        except httpx.HTTPError as exc:
            raise BridgeError(503, "bridge unavailable") from exc
        return ChatResponse(
            _relay_account_events(events), upstream,
            media_type="text/event-stream",
            headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
        )

    @account.get("/history")
    async def account_history(request: Request, user: str = Depends(authenticated_user)):
        session_id = _account_session_id(request.headers.get("x-session-id", ""))
        history = await request.app.state.bridge.account_history(user, session_id)
        return JSONResponse(history, headers={"Cache-Control": "no-store"})

    @account.get("/sessions")
    async def account_sessions(request: Request, user: str = Depends(authenticated_user)):
        sessions = await request.app.state.bridge.account_sessions(user)
        return JSONResponse(sessions, headers={"Cache-Control": "no-store"})

    @account.get("/results")
    async def account_results(request: Request, user: str = Depends(authenticated_user)):
        session_id = _account_session_id(request.headers.get("x-session-id", ""))
        results = await request.app.state.bridge.account_results(user, session_id)
        return JSONResponse(results, headers={"Cache-Control": "no-store"})

    @account.get("/research/catalog")
    async def research_catalog(request: Request, user: str = Depends(authenticated_user)):
        catalog = await request.app.state.bridge.research_catalog(user)
        return JSONResponse(catalog, headers={"Cache-Control": "no-store"})

    @account.post("/cancel")
    async def account_cancel(payload: CancelIn, request: Request, user: str = Depends(authenticated_user)):
        return await request.app.state.bridge.account_cancel(user, _account_session_id(payload.session_id))

    application.include_router(legacy if legacy_chat else account)
    if not legacy_chat:
        application.include_router(billing_router)

    @application.post("/api/submissions")
    def submit(payload: SubmissionIn, request: Request):
        if payload.website.strip():
            return {"ok": True}
        conn = connect_db(settings.db_path)
        try:
            ip_hash = hash_ip(client_ip(request), settings.ip_hash_salt)
            enforce_rate_limit(conn, "submission", ip_hash, 3, 3600)
            cur = conn.execute(
                """insert into submissions(
                    created_at, name, email, organization, role, interest,
                    message, consent, ip_hash, user_agent, referer
                ) values(?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    now_iso(),
                    payload.name.strip(),
                    str(payload.email),
                    payload.organization,
                    payload.role,
                    payload.interest,
                    payload.message,
                    int(payload.consent),
                    ip_hash,
                    (request.headers.get("user-agent") or "")[:256],
                    (request.headers.get("referer") or "")[:256],
                ),
            )
            conn.commit()
            return {"ok": True, "id": cur.lastrowid}
        finally:
            conn.close()

    if settings.serve_static and settings.static_dir.exists():
        from fastapi.staticfiles import StaticFiles

        application.mount(
            "/", StaticFiles(directory=settings.static_dir, html=True), name="static"
        )

    return application
