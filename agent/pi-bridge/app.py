from __future__ import annotations

import asyncio
import fcntl
import hmac
import os
import json
import re
import subprocess
from contextlib import aclosing, asynccontextmanager
from pathlib import Path

import anyio
import httpx

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from pydantic import BaseModel

import account_store as store
import research
import workspace_context
from public_structure import ACCESSIONS, trace as structure_trace
from runner import DEFAULT_MODEL, MODELS, ModelId, Settings, run_pi

SESSION_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_PDB_PREVIEW = re.compile(
    r"(?:(?:show|view|查看|显示|打开)\s*)?(?:(?:/pdb|PDB)[\s:：-]+)?"
    rf"({'|'.join(ACCESSIONS)})(?::A)?(?:\s*(?:的?(?:蛋白)?结构|structure))?[.。]?", re.I
)


async def ppb_call(operation, private_session, timeout=8):
    try:
        async with asyncio.timeout(timeout):
            reader, writer = await asyncio.open_unix_connection("/run/pm-ppb.sock", limit=256 * 1024)
            try:
                writer.write(f"{operation} {private_session}\n".encode("ascii"))
                await writer.drain()
                response = json.loads(await reader.readline())
            finally:
                writer.close()
                await writer.wait_closed()
        if response.get("ok") is True and "result" in response:
            return response["result"]
    except (OSError, TimeoutError, ValueError, AttributeError):
        pass
    store.fail(503, "RESULTS_UNAVAILABLE")


async def read_ppb_result(private_session):
    return await ppb_call("view", private_session)


class ChatIn(BaseModel):
    session_id: str
    message: str


class AccountChatIn(ChatIn):
    model: ModelId = DEFAULT_MODEL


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
    try:
        async with httpx.AsyncClient(timeout=2, trust_env=False) as client:
            result = await client.get(url.rstrip("/") + "/v1/models")
            result.raise_for_status()
            catalog = result.json()
            available = tuple(item["id"] for item in catalog["data"] if item["id"] in MODELS)
            return available, catalog["budget_available"] is True
    except (httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError):
        pass
    return (), False


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings.from_env()
    active = set()
    cancel_events = {}
    run_locks = {}
    health_lock = asyncio.Lock()
    health_until = 0.0
    health_values = (None, None, None)

    @asynccontextmanager
    async def lifespan(_app):
        store.initialize(settings.account_db)
        yield

    app = FastAPI(title="pi-bridge", lifespan=lifespan)
    app.state.settings = settings
    app.state.active = active
    app.state.cancel_events = cancel_events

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

    async def preflight(model=DEFAULT_MODEL):
        catalog, available = await _model_catalog(settings.model_proxy_url)
        if model not in catalog:
            raise HTTPException(503, detail={"code": "MODEL_PROXY_UNAVAILABLE"})
        if not available:
            raise HTTPException(429, detail={"code": "BUDGET_EXHAUSTED"})

    def capacity():
        if len(active) >= settings.max_concurrency:
            store.fail(429, "SERVER_BUSY")

    def claim(key):
        if key in active:
            store.fail(409, "SESSION_BUSY")
        capacity()
        lock = settings.account_db.with_name("runs.lock").open("a")
        try:
            fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            lock.close()
            store.fail(503, "BACKUP_BUSY")
        run_locks[key] = lock
        active.add(key)
        cancel_events[key] = asyncio.Event()

    def release(key):
        run_locks.pop(key).close()
        active.discard(key)
        cancel_events.pop(key, None)

    @app.get("/health")
    async def health(request: Request):
        require_bridge(request)
        nonlocal health_values, health_until
        async with health_lock:
            now = asyncio.get_running_loop().time()
            if now >= health_until:
                node, pi, (catalog, _) = await asyncio.gather(
                    asyncio.to_thread(_version, "node"), asyncio.to_thread(_version, "pi"),
                    _model_catalog(settings.model_proxy_url),
                )
                health_values = (node, pi, DEFAULT_MODEL if DEFAULT_MODEL in catalog else None)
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
        with store.database(settings.account_db) as db:
            if db.execute("SELECT 1 FROM sessions WHERE pi_id=?", (payload.session_id,)).fetchone():
                store.fail(404, "NOT_FOUND")
        await preflight()
        claim(payload.session_id)
        cancel_event = cancel_events[payload.session_id]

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

        return ClosingStream(
            relay(), lambda: release(payload.session_id),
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

    def owner(request):
        require_bridge(request)
        value = request.headers.get("x-pm-user", "")
        if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.:@-]{0,255}", value):
            store.fail(401, "BAD_ACCOUNT")
        return value

    @app.get("/v1/account/history")
    async def account_history(request: Request):
        account = owner(request)
        sid = store.session_uuid(request.headers.get("x-session-id"))
        return store.history(settings.account_db, account, sid)

    @app.get("/v1/account/sessions")
    async def account_sessions(request: Request):
        return store.sessions(settings.account_db, owner(request))

    @app.get("/v1/account/results")
    async def account_results(request: Request):
        account = owner(request)
        sid = store.session_uuid(request.headers.get("x-session-id"))
        with store.database(settings.account_db) as db:
            private_session = store.owned(db, account, sid)["pi_id"]
            preview = db.execute("SELECT accession FROM structure_previews WHERE session_id=?", (sid,)).fetchone()
            research_results = store.research_results(db, sid)
        structure = None
        if preview and (accession := preview["accession"]) in ACCESSIONS:
            try:
                trace = await asyncio.to_thread(structure_trace, accession)
            except (OSError, LookupError, ValueError):
                store.fail(503, "RESULTS_UNAVAILABLE")
            receipt = f"{accession}:A"
            structure = {"kind": "public_pdb_structure", "receipt": receipt, "status": "complete",
                         "inputs": [receipt], "trace": trace}
        try:
            result = await read_ppb_result(private_session)
        except HTTPException:
            if structure is None and not (research_results["alignments"] or research_results["pair"]):
                raise
            result = None
        return JSONResponse({"result": result, "structure": structure, "research": research_results},
                            headers={"Cache-Control": "no-store"})

    @app.get("/v1/account/research/catalog")
    async def research_catalog(request: Request):
        owner(request)
        return JSONResponse(research.catalog(), headers={"Cache-Control": "no-store"})

    @app.get("/v1/admin/chats")
    async def admin_chats(request: Request, limit: int = Query(50, ge=1, le=200)):
        require_bridge(request)
        return store.metadata(settings.account_db, limit)

    @app.post("/v1/account/cancel")
    async def account_cancel(payload: CancelIn, request: Request):
        account = owner(request)
        sid = store.session_uuid(payload.session_id)
        with store.database(settings.account_db) as db:
            store.owned(db, account, sid)
        event = cancel_events.get(("account", sid))
        if event:
            event.set()
        return {"ok": True}

    @app.post("/v1/account/stream")
    async def account_stream(payload: AccountChatIn, request: Request):
        account = owner(request)
        sid = store.session_uuid(payload.session_id)
        if not payload.message.strip() or len(payload.message) > settings.max_message_chars:
            store.fail(422, "BAD_MESSAGE")
        try:
            operation = research.parse(payload.message)
        except ValueError:
            store.fail(422, "BAD_RESEARCH_REQUEST")
        alignment = columns = None
        if operation and operation[0] == "research_pair":
            left, right, alignment_id = operation[1]
            if alignment_id:
                alignment = store.research_alignment(settings.account_db, account, sid, store.session_uuid(alignment_id))
                try:
                    columns = research.pair_columns(alignment, (left, right))
                except (KeyError, ValueError):
                    store.fail(422, "INCOMPATIBLE_ALIGNMENT")
        preview = _PDB_PREVIEW.fullmatch(payload.message.strip())
        if preview is None and operation is None:
            await preflight(payload.model)
        key = ("account", sid)
        if key in active:
            with store.database(settings.account_db) as db:
                store.owned(db, account, sid)
        claim(key)
        try:
            pi_id, mid, turns = store.reserve(settings.account_db, account, sid, payload.message)
        except BaseException:
            release(key)
            raise
        reply = store.Reply(settings.account_db, mid)

        async def run_pair(left, right, selected, correspondence):
            native = await ppb_call(f"pair-{left[:4]}-{right[:4]}", pi_id, timeout=60)
            return await asyncio.to_thread(research.pair_result, left, right, native, selected, correspondence)

        async def run_step(awaitable):
            work = asyncio.create_task(awaitable)
            canceled = asyncio.create_task(cancel_events[key].wait())
            try:
                await asyncio.wait((work, canceled), return_when=asyncio.FIRST_COMPLETED)
                return None if canceled.done() else work.result()
            finally:
                for task in (work, canceled):
                    task.cancel()
                with anyio.CancelScope(shield=True):
                    await asyncio.gather(work, canceled, return_exceptions=True)

        async def relay_account():
            yield _sse("meta", {"session_id": sid, "model": payload.model,
                                "remaining_turns": store.MAX_TURNS - turns})
            try:
                if operation:
                    kind, arguments = operation
                    selected, correspondence = alignment, columns
                    selection = "selected"
                    tasks = [operation]
                    if kind == "research_pair" and selected is None:
                        pair = arguments[:2]
                        with store.database(settings.account_db) as db:
                            candidates = store.research_results(db, sid)["alignments"]
                        for candidate in candidates:
                            try:
                                correspondence = research.pair_columns(candidate, pair)
                            except (KeyError, ValueError):
                                continue
                            selected, selection = candidate, "reused"
                            break
                        if selected is None:
                            reference = research.STRUCTURES[pair[0]]
                            tasks.insert(0, ("research_msa", (reference["dataset"], "mmseqs2", reference["accession"])))
                            selection = "computed"

                    for step, args in tasks:
                        if cancel_events[key].is_set():
                            yield _sse("done", reply.apply("done", {"ok": False, "aborted": True}))
                            return
                        yield _sse("tool", reply.apply("tool", {"name": step, "phase": "start",
                                                               "summary": " · ".join(args[:2])}))
                        try:
                            if step == "research_msa":
                                result = await run_step(asyncio.to_thread(research.run_alignment, *args))
                                if result is not None:
                                    delta = f"MSA · {len(result['rows'])} sequences / 条序列 · {result['alignment_columns']} columns / 列 → Results"
                                    if selection == "computed":
                                        selected = result
                                        delta += "\n"
                            else:
                                if correspondence is None:
                                    correspondence = research.pair_columns(selected, args[:2])
                                result = await run_step(run_pair(*args[:2], selected, correspondence))
                                if result is not None:
                                    result["alignment_selection"] = selection
                                    delta = f"PPB · {' ↔ '.join(result['inputs'])} · {result['matched_residues']} Cα · RMSD {result['rmsd_angstrom']:.3f} Å → Results"
                            if result is None:
                                yield _sse("done", reply.apply("done", {"ok": False, "aborted": True}))
                                return
                            store.save_research_result(settings.account_db, sid, result)
                        except (OSError, RuntimeError, ValueError, KeyError, TypeError, HTTPException, subprocess.SubprocessError):
                            yield _sse("tool", reply.apply("tool", {"name": step, "phase": "end", "ok": False}))
                            yield _sse("error", reply.apply("error", {"code": "RESEARCH_FAILED",
                                                                     "message": "Research calculation failed"}))
                            yield _sse("done", reply.apply("done", {"ok": False}))
                            return
                        yield _sse("text", reply.apply("text", {"delta": delta}))
                        yield _sse("tool", reply.apply("tool", {"name": step, "phase": "end", "ok": True,
                                                               "result_id": result["id"]}))
                    yield _sse("done", reply.apply("done", {"ok": True}))
                    return
                if preview:
                    accession = preview[1].upper()
                    tool = {"name": "public_structure", "phase": "start", "summary": f"{accession}:A"}
                    yield _sse("tool", reply.apply("tool", tool))
                    try:
                        await asyncio.to_thread(structure_trace, accession)
                    except (OSError, LookupError, ValueError):
                        yield _sse("error", reply.apply("error", {"code": "RESULTS_UNAVAILABLE",
                                                                 "message": "public structure unavailable"}))
                        yield _sse("done", reply.apply("done", {"ok": False}))
                        return
                    store.save_structure_preview(settings.account_db, sid, accession)
                    delta = f"{accession}:A · RCSB PDB → Results / 结果"
                    yield _sse("text", reply.apply("text", {"delta": delta}))
                    yield _sse("tool", reply.apply("tool", {"name": "public_structure", "phase": "end",
                                                           "ok": True, "accession": accession}))
                    yield _sse("done", reply.apply("done", {"ok": True}))
                    return
                context = workspace_context.summary(settings.account_db, account, sid)
                async with aclosing(run_pi(settings, pi_id, payload.message, cancel_events[key], model=payload.model,
                                           workspace_context=context)) as events:
                    async for event in events:
                        name, data = event["event"], event["data"]
                        if (name == "tool" and data.get("name") == "public_structure" and data.get("ok")
                                and (accession := data.get("accession")) in ACCESSIONS):
                            store.save_structure_preview(settings.account_db, sid, accession)
                        yield _sse(name, reply.apply(name, data))
            except Exception:
                yield _sse("error", reply.apply("error", {"code": "STREAM_ERROR", "message": "stream failed"}))
                yield _sse("done", {"ok": False})

        def finish():
            try:
                reply.close()
            finally:
                release(key)

        return ClosingStream(relay_account(), finish, media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    @app.get("/v1/backup/latest", include_in_schema=False)
    async def encrypted_snapshot(request: Request):
        token = os.environ.get("CHAT_BACKUP_TOKEN", "")
        if not token or not hmac.compare_digest(request.headers.get("authorization", ""), f"Bearer {token}"):
            store.fail(401, "BAD_BACKUP_TOKEN")
        path = Path("/var/lib/pi-bridge/backup/latest.cms")
        if not path.is_file():
            store.fail(503, "NO_BACKUP")
        return FileResponse(path, media_type="application/octet-stream", headers={"Cache-Control": "no-store"})

    return app


app = create_app()
