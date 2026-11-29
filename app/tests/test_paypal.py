import json
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timezone

import httpx
import pytest
from fastapi.testclient import TestClient

from app.db import connect_db
from app.identity import authenticated_user
from app.main import create_app
from app.membership import membership, record_payment, revoke_payment
from app.paypal import router as paypal_router, utc
from app.tests.test_account_gateway import OWNER

ORIGIN = {"Origin": "https://proteinmind.cn"}
WEBHOOK = {"paypal-" + k: "test-value" for k in ("transmission-id", "transmission-time", "transmission-sig",
                                                  "cert-url", "auth-algo")}
PLAN = "P-TEST"
SID = "I-TEST"
APPROVE = "https://www.sandbox.paypal.com/webapps/billing/subscriptions?token=test"


class Merchant:
    def __init__(self):
        self.plan = {"id": PLAN, "status": "ACTIVE", "billing_cycles": [{
            "frequency": {"interval_unit": "MONTH", "interval_count": 1}, "total_cycles": 0,
            "tenure_type": "REGULAR", "pricing_scheme": {"fixed_price": {"currency_code": "USD", "value": "20.00"}}
        }]}
        self.sub = {"id": SID, "plan_id": PLAN, "status": "APPROVAL_PENDING",
                    "links": [{"rel": "approve", "href": APPROVE}]}
        self.tx = []
        self.verification = "SUCCESS"
        self.create_ids = []
        self.interrupt_create = False

    def request(self, request):
        path = request.url.path
        assert request.url.host == "api-m.sandbox.paypal.com"
        if path == "/v1/oauth2/token":
            assert request.headers["authorization"].startswith("Basic ")
            return httpx.Response(200, json={"access_token": "fixture"})
        assert request.headers["authorization"] == "Bearer fixture"
        if path == "/v1/notifications/verify-webhook-signature":
            assert json.loads(request.content)["webhook_id"] == "WH-TEST"
            return httpx.Response(200, json={"verification_status": self.verification})
        if path == "/v1/billing/plans/" + PLAN:
            return httpx.Response(200, json=self.plan)
        if path == "/v1/billing/subscriptions" and request.method == "POST":
            data = json.loads(request.content)
            assert data["plan_id"] == PLAN
            assert data["application_context"]["return_url"] == "https://proteinmind.cn/membership/?paypal=return"
            assert data["custom_id"] == request.headers["paypal-request-id"] and OWNER not in request.content.decode()
            self.sub["custom_id"] = data["custom_id"]
            self.create_ids.append(data["custom_id"])
            if self.interrupt_create:
                self.interrupt_create = False
                raise httpx.ReadTimeout("lost response")
            return httpx.Response(201, json=self.sub)
        if path == "/v1/billing/subscriptions/" + SID:
            return httpx.Response(200, json=self.sub)
        if path == "/v1/billing/subscriptions/" + SID + "/transactions":
            assert request.url.params.get("start_time") and request.url.params.get("end_time")
            return httpx.Response(200, json={"transactions": self.tx})
        if path == "/v1/billing/subscriptions/" + SID + "/cancel":
            self.sub["status"] = "CANCELLED"
            return httpx.Response(204)
        pytest.fail("unexpected PayPal route " + path)


@pytest.fixture
def account_app(settings, monkeypatch):
    # Load the retained legacy adapter only in its own tests.
    monkeypatch.setattr("app.main.billing_router", paypal_router)
    settings.chat_auth_mode = "neon"
    return create_app(settings)


@pytest.fixture
def billing(account_app, monkeypatch):
    for name, value in {"PAYPAL_ENV": "sandbox", "PAYPAL_CLIENT_SECRET": "fixture", "PAYPAL_CLIENT_ID": "fixture",
                        "PAYPAL_WEBHOOK_ID": "WH-TEST", "PAYPAL_PLAN_ID": PLAN,
                        "PROTEINMIND_PUBLIC_ORIGIN": ORIGIN["Origin"]}.items():
        monkeypatch.setenv(name, value)
    pp = Merchant()
    account_app.state.paypal_transport = httpx.MockTransport(pp.request)
    account_app.dependency_overrides[authenticated_user] = lambda: OWNER
    with TestClient(account_app) as client:
        yield client, pp


def post(c, route, data=None):
    return c.post("/api/billing/" + route, headers=ORIGIN, json=data or {})


def event(c, name, data, resource_type="sale"):
    return c.post("/api/billing/webhook", headers=WEBHOOK, json={
        "id": "event-fixture", "event_type": name, "resource_type": resource_type, "resource": data,
    })


def paid(sale_id="sale-1", amount="20.00", currency="USD"):
    return {"id": sale_id, "amount": {"total": amount, "currency": currency}, "billing_agreement_id": SID,
            "create_time": utc(int(time.time())), "state": "completed"}


def test_subscription_lifecycle_and_duplicate_protection(billing, settings, monkeypatch):
    client, pp = billing
    assert client.get("/api/billing/status").json()["can_subscribe"]
    # A forged account, plan, sale or price in the body has no authority.
    assert post(client, "subscribe", {"user_id": "other", "plan_id": "P-FREE"}).json() == {"url": APPROVE}
    assert post(client, "subscribe").json() == {"url": APPROVE}
    assert len(pp.create_ids) == 1
    assert not client.get("/api/billing/status").json()["can_cancel"]
    assert post(client, "cancel").status_code == 409
    pp.sub["status"] = "ACTIVE"
    assert event(client, "BILLING.SUBSCRIPTION.ACTIVATED", pp.sub).status_code == 200
    assert post(client, "subscribe").status_code == 409
    assert not client.get("/api/chat/models").json()["member"]

    for sale in [paid(amount="19.99"), paid(currency="EUR"), {**paid(), "state": "pending"}]:
        assert event(client, "PAYMENT.SALE.COMPLETED", sale).status_code == 200
    assert not client.get("/api/billing/status").json()["member"]

    assert event(client, "PAYMENT.SALE.COMPLETED", paid()).status_code == 200
    first = client.get("/api/billing/status").json()
    assert first["member"] and first["can_cancel"] and first["subscription_status"] == "ACTIVE"
    pp.tx = [{"id": "sale-1", "time": utc(int(time.time())), "status": "COMPLETED",
              "amount_with_breakdown": {"gross_amount": {"value": "20.00", "currency_code": "USD"}}},
             {"id": "sale-2", "time": utc(int(time.time())), "status": "COMPLETED",
              "amount_with_breakdown": {"gross_amount": {"value": "20.00", "currency_code": "USD"}}}]
    renewed = post(client, "sync").json()
    assert renewed["expires_at"] > first["expires_at"]
    assert post(client, "sync").json()["expires_at"] == renewed["expires_at"]
    cancelled = post(client, "cancel").json()
    assert cancelled["subscription_status"] == "CANCELLED" and cancelled["member"]
    assert post(client, "cancel").json()["expires_at"] == renewed["expires_at"]
    assert event(client, "PAYMENT.SALE.REFUNDED", {"id": "refund-id", "sale_id": "sale-2"}, "refund").status_code == 200
    assert client.get("/api/billing/status").json()["expires_at"] == first["expires_at"]
    assert event(client, "PAYMENT.SALE.REVERSED", {"id": "sale-1"}).status_code == 200
    assert not post(client, "sync").json()["member"]
    with closing(connect_db(settings.db_path)) as db:
        assert db.execute("SELECT count(*) FROM membership_payments").fetchone()[0] == 2


def test_wrong_signature_origin_plan_and_owner(billing, settings, account_app, monkeypatch):
    c, pp = billing
    assert c.post("/api/billing/subscribe", json={}).status_code == 403
    pp.plan["billing_cycles"][0]["frequency"]["interval_unit"] = "DAY"
    assert post(c, "subscribe").json()["detail"]["code"] == "PAYPAL_PLAN_MISMATCH"
    assert not pp.create_ids
    pp.plan["billing_cycles"][0]["frequency"]["interval_unit"] = "MONTH"
    assert post(c, "subscribe").status_code == 200
    assert c.post("/api/billing/webhook", json={"resource": paid()}).status_code == 400
    pp.verification = "FAILURE"
    assert event(c, "PAYMENT.SALE.COMPLETED", paid()).status_code == 403
    pp.verification = "SUCCESS"
    pp.sub["plan_id"] = "wrong-plan"
    assert event(c, "PAYMENT.SALE.COMPLETED", paid()).status_code == 409
    pp.sub["plan_id"] = PLAN
    assert c.get("/api/billing/status").json()["member"] is False
    account_app.dependency_overrides[authenticated_user] = lambda: "unrelated-account"
    assert post(c, "cancel", {"subscription_id": SID}).json()["subscription_status"] == "NONE"
    assert post(c, "sync", {"subscription_id": SID}).json()["member"] is False
    assert pp.sub["status"] == "APPROVAL_PENDING"
    account_app.dependency_overrides.clear()
    monkeypatch.setenv("NEON_AUTH_BASE_URL", "https://auth.example.invalid")
    assert c.get("/api/billing/status").status_code == 401


def test_retry_returns_existing_checkout_refund_before_sale(billing, settings, monkeypatch):
    c, pp = billing
    pp.interrupt_create = True
    assert post(c, "subscribe").status_code == 503
    with ThreadPoolExecutor(max_workers=3) as pool:
        assert all(r.status_code == 200 for r in pool.map(lambda _: post(c, "subscribe"), range(3)))
    assert len(set(pp.create_ids)) == 1
    assert event(c, "PAYMENT.SALE.REFUNDED", {"sale_id": "sale-1", "id": "refund-1"}, "refund").status_code == 200
    assert event(c, "PAYMENT.SALE.COMPLETED", paid()).status_code == 200
    assert not c.get("/api/billing/status").json()["member"]
    assert event(c, "PAYMENT.SALE.COMPLETED", paid("sale-2")).status_code == 200
    assert c.get("/api/billing/status").json()["member"]
    monkeypatch.setenv("PAYPAL_ENV", "live")
    assert not c.get("/api/billing/status").json()["member"]


def test_monthly_settlements_are_order_independent(settings, account_app, monkeypatch):
    def stamp(month, day):
        return int(datetime(2024, month, day, 16, 2, 30, tzinfo=timezone.utc).timestamp())
    with TestClient(account_app), closing(connect_db(settings.db_path)) as db:
        def apply(tx, when):
            return record_payment(db, provider="test", transaction_id=tx, user_id=OWNER, amount_minor=2000,
                                  currency="USD", months=1, paid_at=when)
        assert apply("b", stamp(2, 29)) == stamp(3, 29)
        assert apply("a", stamp(1, 31)) == stamp(2, 29)
        assert apply("b", stamp(2, 29)) == stamp(3, 29)
        assert revoke_payment(db, provider="test", transaction_id="b")
        assert not revoke_payment(db, provider="test", transaction_id="b")
        assert apply("b", stamp(2, 29)) is None
        assert membership(db, OWNER)[1] == datetime.fromtimestamp(stamp(2, 29), timezone.utc).isoformat()


def test_disabled_checkout_is_informational(billing, monkeypatch):
    c, _ = billing
    monkeypatch.delenv("PAYPAL_WEBHOOK_ID")
    data = c.get("/api/billing/status").json()
    assert not data["configured"] and not data["can_subscribe"]
    assert post(c, "subscribe").status_code == 503
    assert not c.get("/api/chat/models").json()["checkout_enabled"]


def test_lost_old_checkout_is_reconciled_before_recreating(billing, settings):
    c, merchant = billing
    merchant.interrupt_create = True
    assert post(c, "subscribe").status_code == 503
    with closing(connect_db(settings.db_path)) as db:
        db.execute("UPDATE paypal_subscriptions SET created_at=created_at-?", (4 * 86400,))
        db.commit()
    previous = merchant.request
    def recovered(req):
        if req.method == "GET" and req.url.path == "/v1/billing/subscriptions":
            assert req.url.params["plan_ids"] == PLAN
            return httpx.Response(200, json={"subscriptions": [merchant.sub]})
        return previous(req)
    c.app.state.paypal_transport = httpx.MockTransport(recovered)
    assert post(c, "subscribe").json() == {"url": APPROVE}
    assert len(merchant.create_ids) == 1


def test_approval_url_must_belong_to_paypal(billing):
    c, merchant = billing
    merchant.sub["links"] = [{"rel": "approve", "href": "https://www.sandbox.paypal.com.example.invalid"}]
    assert post(c, "subscribe").status_code == 502


def test_public_trial_refuses_live_credentials(billing, monkeypatch):
    client, merchant = billing
    monkeypatch.setenv("PAYPAL_ENV", "live")
    status = client.get("/api/billing/status").json()
    assert status["mode"] == "sandbox" and not status["configured"]
    assert post(client, "subscribe").status_code == 503
    assert not merchant.create_ids
