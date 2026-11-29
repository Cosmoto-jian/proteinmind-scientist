import json
import time
from datetime import datetime, timedelta, timezone
from contextlib import closing

import pytest
from fastapi.testclient import TestClient

from app.db import connect_db
from app.identity import authenticated_user
from app.membership import record_payment
from app.tests.test_account_gateway import OWNER, account_app

ORIGIN = {"Origin": "https://proteinmind.cn"}
CHECKOUT = "https://pancake.waffo.ai/checkout#checkout-fixture"
PRODUCT = "PROD_fixture"
STORE = "STO_1VfbKI7y8Upjjrzv04I58u"
ORDER = "ORD_fixture"
BASE = "/api/billing"


class Merchant:
    def __init__(self):
        self.sub = None
        self.calls = []

    async def verify_product(self, product_id):
        assert product_id == PRODUCT

    async def create_checkout(self, **kwargs):
        self.calls.append(kwargs)
        self.ref = kwargs["reference"]
        return {"checkoutUrl": CHECKOUT, "sessionId": "CS_fixture", "expiresAt": stamp(1800)}

    async def get_subscription(self, order_id):
        assert order_id == ORDER
        return self.sub

    async def get_subscription_by_reference(self, reference):
        assert reference == self.ref
        return self.sub

    async def cancel_subscription(self, order_id, *, idempotency_key):
        assert order_id == ORDER and idempotency_key
        self.sub["status"] = "canceled" if self.sub["status"] == "pending" else "canceling"
        return {"orderId": ORDER, "status": self.sub["status"]}

    def activate(self, status="active"):
        self.sub = {"id": ORDER, "orderMerchantExternalId": self.ref, "merchantProvidedBuyerIdentity": OWNER,
                    "subscriptionProduct": {"id": PRODUCT}, "billingPeriod": "monthly", "status": status}


def stamp(delta=0):
    return (datetime.now(timezone.utc) + timedelta(seconds=delta)).isoformat()


def verify(body, signature, *, mode, store_id):
    event = json.loads(body)
    if signature != "valid-test-signature" or event["mode"] != mode or event["storeId"] != store_id:
        raise ValueError
    return event


@pytest.fixture
def billing(account_app, monkeypatch):
    for name, value in {"WAFFO_MODE": "prod", "WAFFO_ENABLE_CHECKOUT": "1", "WAFFO_MERCHANT_ID": "MER_fixture",
                        "WAFFO_PRIVATE_KEY": "mock", "WAFFO_PRODUCT_ID": PRODUCT,
                        "PROTEINMIND_PUBLIC_ORIGIN": ORIGIN["Origin"]}.items():
        monkeypatch.setenv(name, value)
    merchant = Merchant()
    monkeypatch.setattr("app.waffo.make_client", lambda *args: merchant)
    monkeypatch.setattr("app.waffo.verify_webhook", verify)
    account_app.dependency_overrides[authenticated_user] = lambda: OWNER
    with TestClient(account_app) as client:
        yield client, merchant


def post(client, route, payload=None):
    data = {"terms_accepted": True} if route == "subscribe" else {}
    return client.post(BASE + "/" + route, headers=ORIGIN, json={**data, **(payload or {})})


def event(client, merchant, event_type, event_id, *, mode="prod", signature="valid-test-signature", **payload):
    return client.post(f"{BASE}/waffo/webhook/{mode}", headers={"X-Waffo-Signature": signature}, json={
        "eventType": event_type, "eventId": event_id, "mode": mode, "storeId": STORE, "timestamp": stamp(),
        "data": {"orderId": ORDER, "orderMerchantExternalId": merchant.ref,
                 "merchantProvidedBuyerIdentity": OWNER, "currency": "USD", "periodNumber": 1, **payload},
    })


def period(client, merchant, *, mode="prod", period_number=1, event_type="subscription.activated", offset=0):
    return event(client, merchant, event_type, f"period-{period_number}", mode=mode, billingPeriod="monthly",
                 orderStatus="active", periodNumber=period_number,
                 currentPeriodStart=stamp((period_number - 1) * 30 * 86400 - 3 + offset),
                 currentPeriodEnd=stamp(period_number * 30 * 86400 - 3 + offset))


def charge(client, merchant, *, mode="prod", period_number=1, amount="21.50", **extra):
    pay_id = f"PAY_fixture-{period_number}"
    return event(client, merchant, "subscription.payment_succeeded", pay_id, mode=mode, paymentId=pay_id,
                 paymentStatus="succeeded", paymentTimestamp=stamp(), periodNumber=period_number,
                 chargedAmount=amount, listPrice={"total": "21.50", "subtotal": "20.00",
                                                 "taxAmount": "1.50", "discountAmount": "0"}, **extra)


def test_checkout_is_account_bound_and_retries_same_session(billing):
    client, merchant = billing
    assert client.get(BASE + "/status").json()["provider"] == "waffo"
    assert client.post(BASE + "/subscribe", json={"terms_accepted": True}).status_code == 403
    assert client.post(BASE + "/subscribe", headers=ORIGIN, json={}).status_code == 422
    assert post(client, "subscribe", {"terms_accepted": False}).status_code == 422
    assert post(client, "subscribe", {"terms_accepted": "true"}).status_code == 422
    forged = {"buyerIdentity": "other", "productId": "cheap", "amount": "0.01"}
    assert post(client, "subscribe", forged).json() == {"url": CHECKOUT}
    assert post(client, "subscribe").json() == {"url": CHECKOUT}
    assert len(merchant.calls) == 2
    assert merchant.calls[0]["reference"] == merchant.calls[1]["reference"]
    assert merchant.calls[0]["buyer_identity"] == OWNER
    assert merchant.calls[0]["product_id"] == PRODUCT
    assert client.get(BASE + "/status").json()["member"] is False


def test_recovery_event_and_payment_without_channel_amount(billing):
    client, merchant = billing
    post(client, "subscribe").raise_for_status()
    merchant.activate()
    recovered = ORDER + "-2026-04-12T08:30:00.000Z"
    event(client, merchant, "subscription.recovered", recovered, billingPeriod="monthly",
          orderStatus="active", currentPeriodStart=stamp(-60),
          currentPeriodEnd=stamp(30 * 86400 - 60)).raise_for_status()
    event(client, merchant, "subscription.payment_succeeded", "PAY_fallback", paymentId="PAY_fallback",
          paymentStatus="succeeded", amount="21.50",
          listPrice={"total": "21.50", "subtotal": "20.00", "taxAmount": "1.50"}).raise_for_status()
    assert client.get(BASE + "/status").json()["member"]


def test_verified_renewals_and_refunds_apply_once(billing, monkeypatch):
    client, merchant = billing
    post(client, "subscribe").raise_for_status()
    merchant.activate()
    status = lambda: client.get(BASE + "/status").json()
    charge(client, merchant).raise_for_status()
    assert not status()["member"]
    period(client, merchant).raise_for_status()
    expiry = status()["expires_at"]
    assert status()["member"] and expiry
    charge(client, merchant).raise_for_status()
    period(client, merchant).raise_for_status()
    assert status()["expires_at"] == expiry
    period(client, merchant, period_number=2, event_type="subscription.renewed").raise_for_status()
    assert status()["expires_at"] == expiry
    charge(client, merchant, period_number=2).raise_for_status()
    during_renewal = int(time.time()) + 30 * 86400
    monkeypatch.setattr("app.membership.time_now", lambda: during_renewal)
    assert status()["expires_at"] > expiry
    assert post(client, "cancel").json()["subscription_status"] == "CANCELING"
    assert status()["member"]
    for _ in range(2):
        event(client, merchant, "refund.succeeded", "first", paymentId="PAY_fixture-2",
              refundStatus="succeeded", refundedAmount="10.75").raise_for_status()
    assert status()["expires_at"] > expiry
    event(client, merchant, "refund.succeeded", "second", paymentId="PAY_fixture-2",
          refundStatus="succeeded", refundedAmount="10.75").raise_for_status()
    assert status()["expires_at"] == expiry


def test_offline_or_unverified_events_cannot_grant(billing):
    client, merchant = billing
    post(client, "subscribe").raise_for_status()
    merchant.activate()
    assert event(client, merchant, "subscription.payment_succeeded", "PAY_wrong", signature="bad").status_code == 400
    merchant.sub["subscriptionProduct"]["id"] = "PROD_wrong"
    assert period(client, merchant).status_code == 409
    merchant.sub["subscriptionProduct"]["id"] = PRODUCT
    period(client, merchant).raise_for_status()
    assert charge(client, merchant, amount="0.00").status_code == 422
    assert not client.get(BASE + "/status").json()["member"]


def test_public_gateway_never_honors_test_payments(billing, account_app, monkeypatch):
    client, merchant = billing
    monkeypatch.setenv("WAFFO_MODE", "test")
    assert not client.get(BASE + "/status").json()["configured"]
    assert post(client, "subscribe").status_code == 503
    monkeypatch.setenv("WAFFO_TEST_USER_ID", OWNER)
    post(client, "subscribe").raise_for_status()
    merchant.activate()
    period(client, merchant, mode="test").raise_for_status()
    charge(client, merchant, mode="test").raise_for_status()
    assert client.get(BASE + "/status").json()["member"]
    assert not client.get("/api/chat/models").json()["member"]
    assert client.post("/api/chat/stream", json={"message": "test", "model": "claude-sonnet-5"}).status_code == 403
    account_app.dependency_overrides[authenticated_user] = lambda: "other-account"
    assert not client.get(BASE + "/status").json()["configured"]


def test_renewal_can_arrive_before_or_after_refund_and_never_counts_twice(billing):
    client, merchant = billing
    post(client, "subscribe").raise_for_status()
    merchant.activate()
    status = lambda: client.get(BASE + "/status").json()
    event(client, merchant, "refund.succeeded", "REF_fully-refunded", paymentId="PAY_fixture-1",
          refundStatus="succeeded", refundedAmount="21.50").raise_for_status()
    charge(client, merchant).raise_for_status()
    period(client, merchant).raise_for_status()
    assert not status()["member"]
    for payment_id in ["PAY_duplicate-1", "PAY_duplicate-2"]:
        event(client, merchant, "subscription.payment_succeeded", payment_id, paymentId=payment_id,
              paymentStatus="succeeded", paymentTimestamp=stamp(), periodNumber=1, chargedAmount="20",
              listPrice={"total": "20", "subtotal": "20", "taxAmount": "0"}).raise_for_status()
        assert status()["member"]
        expiry = status()["expires_at"]
        assert abs(datetime.fromisoformat(expiry).timestamp() - (time.time() + 30 * 86400)) < 10


def test_gateway_ignores_paypal_sandbox_after_cutover(billing, settings, monkeypatch):
    client, _ = billing
    monkeypatch.setenv("PAYPAL_ENV", "sandbox")
    with closing(connect_db(settings.db_path)) as db:
        record_payment(db, provider="paypal-sandbox", transaction_id="old-test", user_id=OWNER,
                       amount_minor=2000, currency="USD", months=1)
    assert not client.get(BASE + "/status").json()["member"]
    assert not client.get("/api/chat/models").json()["member"]
    assert client.post(BASE + "/webhook", json={}).status_code == 404


def test_retry_after_expiration_reconciles_and_cancels_only_pending_order(billing, settings):
    client, merchant = billing
    post(client, "subscribe").raise_for_status()
    old_reference = merchant.ref
    merchant.activate(status="pending")
    with closing(connect_db(settings.db_path)) as db, db:
        db.execute("UPDATE waffo_subscriptions SET checkout_expires_at=? WHERE reference=?",
                   (int(time.time()) - 600, old_reference))
    post(client, "subscribe").raise_for_status()
    assert merchant.sub["status"] == "canceled"
    assert merchant.ref != old_reference
