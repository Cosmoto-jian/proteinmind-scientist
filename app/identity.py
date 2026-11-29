"""First-party browser sessions backed by Neon's managed Better Auth service."""

from __future__ import annotations

import os
import re
from urllib.parse import urlsplit

import httpx
from fastapi import APIRouter, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse, Response
from pydantic import BaseModel, EmailStr, Field

_PUBLIC = "https://proteinmind.cn"
_SESSION = "__Secure-neon-auth.session_token"
# Both spellings are currently issued by Neon during its OAuth cookie migration.
_CHALLENGES = ("__Secure-neon-auth.session_challenge", "__Secure-neon-auth.session_challange")
_COOKIES = {
    _SESSION: "__Host-pm-session",
    _CHALLENGES[0]: "__Host-pm-google-challenge",
    _CHALLENGES[1]: "__Host-pm-google-challenge-legacy",
}
_VERIFIER = "neon_auth_session_verifier"
_PRIVATE = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}


class EmailIn(BaseModel):
    email: EmailStr


class SignIn(EmailIn):
    password: str = Field(min_length=1, max_length=128)


class SignUp(SignIn):
    name: str = Field(min_length=1, max_length=100)
    password: str = Field(min_length=8, max_length=128)


class Verify(EmailIn):
    otp: str = Field(pattern=r"^[0-9]{6}$")


def _origin() -> str:
    return os.getenv("PROTEINMIND_PUBLIC_ORIGIN", _PUBLIC).rstrip("/")


def _base() -> str:
    return os.getenv("NEON_AUTH_BASE_URL", "").rstrip("/")


def _neon(request: Request) -> bool:
    return request.app.state.settings.chat_auth_mode == "neon"


def _require_neon(request: Request) -> None:
    if not _neon(request):
        raise HTTPException(404, "Account login is disabled.")
    if not _base().startswith("https://") or not _origin().startswith("https://"):
        raise HTTPException(503, "Account login is unavailable.")


def _same_origin(request: Request) -> None:
    if request.method not in {"GET", "HEAD", "OPTIONS"} and request.headers.get("origin") != _origin():
        raise HTTPException(403, "A same-origin request is required.")


async def _upstream(request: Request, path: str, *, payload: dict | None = None,
                    verifier: str | None = None) -> httpx.Response:
    _require_neon(request)
    _same_origin(request)
    # A fresh client prevents httpx's cookie jar from mixing browser sessions.
    headers = {"origin": _origin(), "x-neon-auth-middleware": "true"}
    names = _CHALLENGES if verifier is not None else (_SESSION,)
    cookies = {k: request.cookies[_COOKIES[k]] for k in names if request.cookies.get(_COOKIES[k])}
    try:
        async with httpx.AsyncClient(timeout=15, cookies=cookies) as client:
            return await client.request(
                "GET" if payload is None else "POST", f"{_base()}/{path}", headers=headers,
                params={_VERIFIER: verifier} if verifier is not None else None, json=payload,
            )
    except httpx.RequestError:
        raise HTTPException(503, "The account service is temporarily unavailable.") from None


def _relay_cookies(upstream: httpx.Response, response: Response) -> None:
    for raw in upstream.headers.get_list("set-cookie"):
        value, *attributes = raw.split(";")
        name, _, token = value.strip().partition("=")
        if name not in _COOKIES:
            continue
        attrs = {}
        for attr in attributes:
            key, _, val = attr.strip().partition("=")
            attrs[key.lower()] = val
        age = attrs.get("max-age", "")
        response.set_cookie(
            _COOKIES[name], token, max_age=int(age) if re.fullmatch(r"-?\d{1,12}", age) else None,
            expires=attrs.get("expires"), secure=True, httponly=True, samesite="lax", path="/",
        )


def _json(upstream: httpx.Response) -> dict:
    try:
        data = upstream.json()
    except ValueError:
        data = None
    return data if isinstance(data, dict) else {}


def _error(upstream: httpx.Response) -> JSONResponse:
    data = _json(upstream)
    code = data.get("code")
    if not isinstance(code, str) or not re.fullmatch(r"[A-Z0-9_]{1,80}", code):
        code = "AUTH_ERROR"
    detail = data.get("message") if upstream.status_code < 500 else None
    status = upstream.status_code if 400 <= upstream.status_code < 500 else 503
    return JSONResponse({"code": code, "detail": str(detail or "Account service unavailable.")[:300]},
                        status_code=status, headers=_PRIVATE)


def _result(upstream: httpx.Response, data: dict) -> JSONResponse:
    if not upstream.is_success:
        return _error(upstream)
    response = JSONResponse(data, headers=_PRIVATE)
    _relay_cookies(upstream, response)
    return response


def _verified_user(upstream: httpx.Response) -> dict | None:
    data = _json(upstream)
    user, session = data.get("user"), data.get("session")
    if not isinstance(user, dict) or not isinstance(session, dict):
        return None
    uid = user.get("id")
    if not isinstance(uid, str) or not uid or session.get("userId") != uid:
        return None
    if user.get("emailVerified") is not True:
        return None
    return {key: user.get(key) for key in ("id", "name", "email", "emailVerified")}


async def _current(request: Request) -> tuple[dict | None, httpx.Response | None]:
    _require_neon(request)
    _same_origin(request)
    if not request.cookies.get(_COOKIES[_SESSION]):
        return None, None
    upstream = await _upstream(request, "get-session")
    if upstream.status_code == 401:
        return None, upstream
    if not upstream.is_success:
        raise HTTPException(503, "The account service is temporarily unavailable.")
    return _verified_user(upstream), upstream


async def authenticated_user(request: Request) -> str:
    user, _ = await _current(request)
    if user is None:
        raise HTTPException(401, detail={"code": "LOGIN_REQUIRED", "message": "Sign in to continue."})
    return user["id"]


def install_identity(app: FastAPI) -> None:
    router = APIRouter(prefix="/api/auth")

    @router.get("/config")
    async def config(request: Request):
        enabled = _neon(request)
        ready = _base().startswith("https://") and _origin().startswith("https://")
        return JSONResponse({"mode": "neon" if enabled else "access_code",
                             "configured": ready if enabled else True, "google": enabled and ready,
                             "verification": "otp"}, headers=_PRIVATE)

    @router.get("/session")
    async def session(request: Request):
        user, upstream = await _current(request)
        response = JSONResponse({"user": user}, headers=_PRIVATE)
        if upstream is not None:
            _relay_cookies(upstream, response)
        return response

    @router.post("/signup")
    async def signup(request: Request, body: SignUp):
        upstream = await _upstream(request, "sign-up/email", payload=body.model_dump())
        return _result(upstream, {"verificationRequired": True})

    @router.post("/signin")
    async def signin(request: Request, body: SignIn):
        upstream = await _upstream(request, "sign-in/email", payload=body.model_dump())
        return _result(upstream, {"ok": True})

    @router.post("/resend")
    async def resend(request: Request, body: EmailIn):
        upstream = await _upstream(request, "email-otp/send-verification-otp",
                                   payload={"email": body.email, "type": "email-verification"})
        return _result(upstream, {"ok": True})

    @router.post("/verify")
    async def verify(request: Request, body: Verify):
        upstream = await _upstream(request, "email-otp/verify-email", payload=body.model_dump())
        return _result(upstream, {"ok": True})

    @router.post("/google")
    async def google(request: Request):
        upstream = await _upstream(request, "sign-in/social", payload={
            "provider": "google", "callbackURL": _origin() + "/api/auth/callback",
            "errorCallbackURL": _origin() + "/login/?auth_error=google", "disableRedirect": True,
        })
        if not upstream.is_success:
            return _error(upstream)
        url = _json(upstream).get("url")
        if not isinstance(url, str) or urlsplit(url).scheme != "https" or (
            urlsplit(url).netloc not in {urlsplit(_base()).netloc, "accounts.google.com"}
        ):
            raise HTTPException(502, "Google sign-in is unavailable.")
        return _result(upstream, {"url": url})

    @router.get("/callback")
    async def callback(request: Request):
        _require_neon(request)
        verifier = request.query_params.get(_VERIFIER, "")
        failed = RedirectResponse("/login/?auth_error=google", status_code=303, headers=_PRIVATE)
        if not verifier or len(verifier) > 4096 or not any(request.cookies.get(_COOKIES[k]) for k in _CHALLENGES):
            return failed
        upstream = await _upstream(request, "get-session", verifier=verifier)
        if not upstream.is_success or not _verified_user(upstream) or not upstream.cookies.get(_SESSION):
            return failed
        response = RedirectResponse("/workspace/", status_code=303, headers=_PRIVATE)
        _relay_cookies(upstream, response)
        return response

    @router.post("/signout")
    async def signout(request: Request):
        upstream = await _upstream(request, "sign-out", payload={})
        response = _result(upstream, {"ok": True})
        if upstream.is_success:
            for name in _COOKIES.values():
                response.delete_cookie(name, secure=True, httponly=True, samesite="lax")
        return response

    app.include_router(router)
