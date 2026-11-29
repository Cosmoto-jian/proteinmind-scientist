import json
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime

import httpx
import pytest
from fastapi.testclient import TestClient

from app.db import connect_db, init_db
from app.identity import authenticated_user
from app.membership import record_payment
from app.tests.test_account_gateway import OWNER, account_app, install_mock_bridge

CLAUDE = "claude-sonnet-5"


def receipt(db, transaction="txn-1", user=OWNER, days=1, amount=1250):
    return record_payment(db, provider="test", transaction_id=transaction, user_id=user,
                          amount_minor=amount, currency="CNY", days=days)


def test_model_catalog_and_denials_consume_no_quota(account_app, settings):
    account_app.dependency_overrides[authenticated_user] = lambda: OWNER
    install_mock_bridge(account_app, lambda _: pytest.fail("rejected model reached bridge"))
    with TestClient(account_app) as client, closing(connect_db(settings.db_path)) as db:
        receipt(db, user="other-account")
        catalog = client.get("/api/chat/models", headers={"X-PM-User": "other-account"})
        assert catalog.headers["cache-control"] == "no-store"
        data = catalog.json()
        assert data["default_model"] == "DeepSeek-V4.1-Flash-1017"
        assert data["member"] is False and data["expires_at"] is None
        assert data["checkout_url"] == "/membership/"
        assert [(m["id"], m["tier"], m["available"]) for m in data["models"]] == [
            ("DeepSeek-V4.1-Flash-1017", "standard", True),
            ("GLM-5.3-flash", "standard", True), ("hy4", "standard", True),
            ("claude-sonnet-5", "pro", True), ("claude-opus-5-5", "pro", True),
            ("gpt-6.2", "pro", False), ("gemini-neon", "pro", False),
        ]
        for model, status, code in [
            (CLAUDE, 403, "MEMBERSHIP_REQUIRED"), ("claude-opus-5-5", 403, "MEMBERSHIP_REQUIRED"),
            ("claude-sonnet", 422, "UNKNOWN_MODEL"), ("HY4", 422, "UNKNOWN_MODEL"),
            ("gemini-neon", 503, "MODEL_UNAVAILABLE"), ("gpt-6.2", 503, "MODEL_UNAVAILABLE"),
        ]:
            response = client.post("/api/chat/stream", headers={"X-PM-User": "other-account"},
                                   json={"message": "hi", "model": model, "member": True,
                                         "user_id": "other-account"})
            assert (response.status_code, response.json()["detail"]["code"]) == (status, code)
        assert db.execute("SELECT count(*) FROM rate_events").fetchone()[0] == 0


def test_expiration_and_exact_model_forwarding(account_app, settings, monkeypatch):
    account_app.dependency_overrides[authenticated_user] = lambda: OWNER
    clock = [1_800_000_000]
    monkeypatch.setattr("app.membership.time_now", lambda: clock[0])
    seen = []
    def handler(request):
        seen.append(json.loads(request.content)["model"])
        return httpx.Response(200, text='event: done\ndata: {"ok":true}\n\n')
    install_mock_bridge(account_app, handler)
    with TestClient(account_app) as client, closing(connect_db(settings.db_path)) as db:
        expiry = receipt(db)
        data = client.get("/api/chat/models").json()
        assert data["member"] and datetime.fromisoformat(data["expires_at"]).timestamp() == expiry
        for model in [CLAUDE, "claude-opus-5-5", "GLM-5.3-flash", "hy4"]:
            assert client.post("/api/chat/stream", json={"message": "hi", "model": model}).status_code == 200
        assert seen == [CLAUDE, "claude-opus-5-5", "GLM-5.3-flash", "hy4"]
        clock[0] = expiry
        assert client.get("/api/chat/models").json()["member"] is False
        assert client.post("/api/chat/stream", json={"message": "hi", "model": CLAUDE}).status_code == 403
        assert len(seen) == 4
        clock[0] += 60
        assert receipt(db, transaction="txn-2") == clock[0] + 86400


def test_payment_retry_and_conflict_are_atomic(settings):
    with closing(connect_db(settings.db_path)) as db:
        init_db(db, legacy_chat=False)
        with pytest.raises(ValueError):
            receipt(db, amount=0)
        with pytest.raises(ValueError):
            receipt(db, days=0)

    def record(transaction):
        with closing(connect_db(settings.db_path)) as db:
            return receipt(db, transaction=transaction)

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(record, ["first"] * 4))
        assert len(set(results)) == 1
        renewals = sorted(pool.map(record, ["second", "third"]))
    assert renewals == [results[0] + 86400, results[0] + 2 * 86400]
    with closing(connect_db(settings.db_path)) as db:
        with pytest.raises(ValueError):
            receipt(db, transaction="first", user="someone-else")
        assert receipt(db, transaction="first") == results[0]
        assert db.execute("SELECT count(*) FROM membership_payments").fetchone()[0] == 3


def test_ledger_unavailable_fails_closed(account_app, settings):
    account_app.dependency_overrides[authenticated_user] = lambda: OWNER
    install_mock_bridge(account_app, lambda _: pytest.fail("offline membership reached bridge"))
    with TestClient(account_app) as client, closing(connect_db(settings.db_path)) as db:
        db.execute("ALTER TABLE membership_payments RENAME TO unavailable")
        db.commit()
        for response in [client.get("/api/chat/models"),
                         client.post("/api/chat/stream", json={"message": "hi", "model": CLAUDE})]:
            assert response.status_code == 503
            assert response.json()["detail"]["code"] == "GATEWAY_UNAVAILABLE"
        assert db.execute("SELECT count(*) FROM rate_events").fetchone()[0] == 0
