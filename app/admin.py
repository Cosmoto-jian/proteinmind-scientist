from __future__ import annotations

import csv
import hmac
import io

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import Response

from app.db import connect_db

router = APIRouter(prefix="/api/admin")


def require_admin(request: Request) -> None:
    settings = request.app.state.settings
    auth = request.headers.get("authorization", "")
    expected = settings.admin_token
    if (
        not expected
        or not auth.startswith("Bearer ")
        or not hmac.compare_digest(auth[7:], expected)
    ):
        raise HTTPException(
            status_code=401,
            detail={"error": "unauthorized", "code": "BAD_ADMIN_TOKEN"},
        )


def _csv_cell(value):
    if isinstance(value, str) and (
        value.startswith(("\t", "\r", "\n"))
        or value.lstrip().startswith(("=", "+", "-", "@", "＝", "＋", "－", "＠"))
    ):
        return "'" + value
    return value


@router.get("/submissions", dependencies=[Depends(require_admin)])
def submissions(request: Request, fmt: str = Query("json", alias="format")):
    settings = request.app.state.settings
    conn = connect_db(settings.db_path)
    try:
        rows = conn.execute(
            "select id,created_at,name,email,organization,role,interest,message,"
            "consent,ip_hash,user_agent,referer,status from submissions order by id"
        ).fetchall()
    finally:
        conn.close()
    if fmt == "csv":
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow(
            [
                "id",
                "created_at",
                "name",
                "email",
                "organization",
                "role",
                "interest",
                "message",
                "consent",
                "ip_hash",
                "user_agent",
                "referer",
                "status",
            ]
        )
        for row in rows:
            writer.writerow(_csv_cell(value) for value in row)
        return Response(content=buf.getvalue(), media_type="text/csv")
    return {"items": [dict(row) for row in rows]}


@router.get("/chats", dependencies=[Depends(require_admin)])
async def chats(request: Request, limit: int = Query(50, ge=1, le=200)):
    settings = request.app.state.settings
    if settings.chat_auth_mode == "neon":
        return await request.app.state.bridge.chat_metadata(limit)
    conn = connect_db(settings.db_path)
    try:
        rows = conn.execute(
            "select s.id, s.created_at, s.last_active_at, s.turns, s.input_chars, "
            "s.status, (select count(*) from chat_messages m where m.session_id=s.id) "
            "as messages from chat_sessions s order by s.last_active_at desc limit ?",
            (limit,),
        ).fetchall()
    finally:
        conn.close()
    return {"items": [dict(row) for row in rows]}
