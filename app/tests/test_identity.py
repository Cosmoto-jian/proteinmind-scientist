from types import SimpleNamespace
from urllib.parse import parse_qs

from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
import httpx
import pytest

from app import identity

ORIGIN = "https://proteinmind.cn"
NEON = "https://auth.example.com/neondb/auth"


@pytest.fixture
def auth(monkeypatch):
    monkeypatch.setenv("NEON_AUTH_BASE_URL", NEON)
    monkeypatch.setenv("PROTEINMIND_PUBLIC_ORIGIN", ORIGIN)
    app = FastAPI()
    app.state.settings = SimpleNamespace(chat_auth_mode="neon")
    identity.install_identity(app)

    @app.post("/workspace/test")
    async def protected(owner: str = Depends(identity.authenticated_user)):
        return owner

    responses = []
    seen = []

    def provider(request):
        seen.append(request)
        return responses.pop(0)

    real_client = httpx.AsyncClient
    monkeypatch.setattr(identity.httpx, "AsyncClient", lambda **kwargs:
                        real_client(transport=httpx.MockTransport(provider), **kwargs))
    with TestClient(app, base_url=ORIGIN, headers={"origin": ORIGIN}) as client:
        yield client, responses, seen


def session(user_id="abc", verified=True):
    return {"user": {"id": user_id, "name": "Tester", "email": "test@example.com",
                     "emailVerified": verified}, "session": {"userId": user_id, "token": "private-token"}}


def test_session_from_provider_only(auth):
    client, responses, seen = auth
    assert client.get("/api/auth/session", headers={"x-user-id": "abc"}).json() == {"user": None}
    client.cookies.set("__Host-pm-session", "opaque-session")
    client.cookies.set("other-service", "other-cookie")
    for data, expected in [(session(verified=False), 401), (session(), 200)]:
        responses.append(httpx.Response(200, json=data))
        result = client.post("/workspace/test")
        assert result.status_code == expected
        assert seen[-1].headers["cookie"] == "__Secure-neon-auth.session_token=opaque-session"
    assert result.json() == "abc"
    assert client.post("/workspace/test", headers={"origin": "https://evil.example"}).status_code == 403
    assert len(seen) == 2


def test_google_verifier_requires_challenge_and_strips_sensitive_query(auth):
    client, responses, seen = auth
    callback = "/api/auth/callback?neon_auth_session_verifier=verifier-from-provider"
    assert client.get(callback, follow_redirects=False).headers["location"] == "/login/?auth_error=google"
    assert not seen
    responses.append(httpx.Response(200, json={"url": NEON + "/sign-in/social/init?ref=test"},
                                    headers={"set-cookie": "__Secure-neon-auth.session_challenge=one; "
                                             "Domain=auth.example.com; Secure; SameSite=None; Partitioned"}))
    start = client.post("/api/auth/google", json={"callbackURL": "https://evil.example"})
    assert start.status_code == 200
    assert b"https://proteinmind.cn/api/auth/callback" in seen[-1].content
    assert b"evil.example" not in seen[-1].content
    cookie = start.headers["set-cookie"]
    assert "Domain=" not in cookie and "HttpOnly" in cookie and "SameSite=lax" in cookie
    responses.append(httpx.Response(200, json=session(), headers={"set-cookie":
                                    "__Secure-neon-auth.session_token=secret; Secure; HttpOnly; Path=/"}))
    end = client.get(callback, follow_redirects=False)
    assert end.status_code == 303 and end.headers["location"] == "/workspace/"
    assert end.headers["referrer-policy"] == "no-referrer"
    exchange = seen[-1]
    assert exchange.url.path.endswith("/get-session")
    assert parse_qs(exchange.url.query.decode()) == {"neon_auth_session_verifier": ["verifier-from-provider"]}
    assert exchange.headers["x-neon-auth-middleware"] == "true"
    assert exchange.headers["cookie"] == "__Secure-neon-auth.session_challenge=one"
    assert client.cookies.get("__Host-pm-session") == "secret"
    responses.append(httpx.Response(200, json=session()))
    assert "token" not in client.get("/api/auth/session").text


def test_email_proxy_and_signout(auth):
    client, responses, seen = auth
    credentials = {"email": "qa@example.com", "password": "test-only-password"}
    responses.append(httpx.Response(200, json={"user": {"emailVerified": False}}))
    assert client.post("/api/auth/signup", json=dict(credentials, name="QA")).json() == {"verificationRequired": True}
    responses.append(httpx.Response(403, json={"code": "EMAIL_NOT_VERIFIED", "message": "Email not verified"}))
    error = client.post("/api/auth/signin", json=credentials)
    assert error.status_code == 403 and error.json()["code"] == "EMAIL_NOT_VERIFIED"
    responses.append(httpx.Response(200, json={"success": True}))
    assert client.post("/api/auth/resend", json={"email": credentials["email"]}).is_success
    assert seen[-1].url.path.endswith("/email-otp/send-verification-otp")
    assert b"email-verification" in seen[-1].content
    responses.append(httpx.Response(200, json={"token": "sensitive"}, headers={
        "set-cookie": "__Secure-neon-auth.session_token=session; Max-Age=900; HttpOnly; Secure; Partitioned"}))
    verified = client.post("/api/auth/verify", json={"email": credentials["email"], "otp": "123456"})
    assert verified.json() == {"ok": True}
    assert client.cookies.get("__Host-pm-session") == "session"
    assert seen[-1].url.path.endswith("/email-otp/verify-email")
    responses.append(httpx.Response(200, json={"success": True}))
    assert client.post("/api/auth/signout").is_success
    assert not client.cookies.get("__Host-pm-session")


def test_deployment_config(auth, monkeypatch):
    client, responses, seen = auth
    assert client.get("/api/auth/config").json()["mode"] == "neon"
    monkeypatch.delenv("NEON_AUTH_BASE_URL")
    assert not client.get("/api/auth/config").json()["configured"]
    assert client.get("/api/auth/session").status_code == 503
    client.app.state.settings.chat_auth_mode = "legacy"
    assert client.get("/api/auth/config").json()["mode"] == "access_code"
    assert client.post("/api/auth/google").status_code == 404
    assert not seen
