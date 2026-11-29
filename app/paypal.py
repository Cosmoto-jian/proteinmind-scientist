"""PayPal subscriptions. Only verified, settled monthly sales grant model access."""
from __future__ import annotations

import os
import re
import sqlite3
import time
import uuid
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from urllib.parse import urlsplit

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse

from app.db import connect_db
from app.identity import _origin, _same_origin, authenticated_user
from app.membership import checkout_enabled, membership, record_payment, revoke_payment, write_transaction

router = APIRouter(prefix="/api/billing")
TERMINAL = {"CANCELLED", "EXPIRED"}
PENDING = {"CREATING", "APPROVAL_PENDING"}
CANCELLABLE = {"ACTIVE", "SUSPENDED"}
STATES = TERMINAL | {"APPROVAL_PENDING", "APPROVED", "ACTIVE", "SUSPENDED"}
EVENTS = {"BILLING.SUBSCRIPTION." + name for name in (
    "CREATED", "ACTIVATED", "UPDATED", "EXPIRED", "CANCELLED", "SUSPENDED", "PAYMENT.FAILED",
)}
SUBSCRIPTIONS = "/v1/billing/subscriptions"
DAY = 86400


def fail(status, code):
    raise HTTPException(status, detail={"code": code})


def private(data):
    return JSONResponse(data, headers={"Cache-Control": "no-store"})


def env():
    return os.getenv("PAYPAL_ENV", "")


def sale_provider():
    return "paypal-" + env()


def identifier(value):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9-]{1,128}", value):
        fail(502, "INVALID_PAYPAL_RESPONSE")
    return value


def timestamp(value):
    try:
        date = datetime.fromisoformat(value)
        if date.tzinfo is None:
            raise ValueError
        return int(date.timestamp())
    except (ValueError, TypeError, OverflowError):
        fail(502, "INVALID_PAYPAL_RESPONSE")


def utc(stamp):
    return datetime.fromtimestamp(stamp, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def exact(amount, currency, value):
    try:
        return currency == "USD" and Decimal(str(amount)) == Decimal(value)
    except InvalidOperation:
        return False


@contextmanager
def database(request):
    try:
        with closing(connect_db(request.app.state.settings.db_path)) as db:
            yield db
    except sqlite3.Error as exc:
        raise HTTPException(503, detail={"code": "GATEWAY_UNAVAILABLE"}) from exc


class PayPal:
    def __init__(self, client):
        self.client = client

    def call(self, method, path, **kwargs):
        response = self.client.request(method, path, **kwargs)
        if not response.is_success:
            fail(503, "PAYPAL_UNAVAILABLE")
        data = response.json() if response.content else {}
        if not isinstance(data, dict):
            fail(502, "INVALID_PAYPAL_RESPONSE")
        return data


@contextmanager
def paypal(request):
    if not checkout_enabled():
        fail(503, "BILLING_NOT_CONFIGURED")
    host = "api-m.sandbox.paypal.com"
    transport = getattr(request.app.state, "paypal_transport", None)
    try:
        with httpx.Client(base_url="https://" + host, transport=transport, timeout=12, trust_env=False) as client:
            pp = PayPal(client)
            token = pp.call("POST", "/v1/oauth2/token", auth=(os.environ["PAYPAL_CLIENT_ID"],
                            os.environ["PAYPAL_CLIENT_SECRET"]), data={"grant_type": "client_credentials"})
            if not isinstance(token.get("access_token"), str) or not token["access_token"]:
                fail(502, "INVALID_PAYPAL_RESPONSE")
            client.headers["Authorization"] = "Bearer " + token["access_token"]
            yield pp
    except (httpx.HTTPError, ValueError) as exc:
        raise HTTPException(503, detail={"code": "PAYPAL_UNAVAILABLE"}) from exc


def latest(db, user):
    return db.execute("SELECT * FROM paypal_subscriptions WHERE user_id=? AND environment=? "
                      "ORDER BY created_at DESC, rowid DESC LIMIT 1", (user, env())).fetchone()


def status(db, user):
    row = latest(db, user)
    state = row["status"] if row else "NONE"
    member, expires = membership(db, user)
    configured = checkout_enabled()
    result = {"mode": "sandbox", "configured": configured, "member": member, "expires_at": expires,
              "subscription_status": state, "can_subscribe": configured and state in TERMINAL | PENDING | {"NONE"},
              "can_cancel": configured and state in CANCELLABLE}
    if state == "APPROVAL_PENDING" and row["approval_url"]:
        result["approval_url"] = row["approval_url"]
    return result


def validate_plan(pp, plan_id):
    plan = pp.call("GET", "/v1/billing/plans/" + identifier(plan_id))
    cycles = plan.get("billing_cycles") or []
    if len(cycles) != 1:
        fail(503, "PAYPAL_PLAN_MISMATCH")
    cycle = cycles[0]
    freq = cycle.get("frequency", {})
    price = cycle.get("pricing_scheme", {}).get("fixed_price", {})
    fee = plan.get("payment_preferences", {}).get("setup_fee", {})
    if (plan.get("id") != plan_id or plan.get("status") != "ACTIVE"
            or cycle.get("tenure_type") != "REGULAR" or cycle.get("total_cycles") != 0
            or freq.get("interval_unit") != "MONTH" or freq.get("interval_count", 1) != 1
            or not exact(price.get("value"), price.get("currency_code"), "20")
            or not exact(fee.get("value", "0"), fee.get("currency_code", "USD"), "0")
            or not exact(plan.get("taxes", {}).get("percentage", "0"), "USD", "0")):
        fail(503, "PAYPAL_PLAN_MISMATCH")


def approval(info):
    host = "www.sandbox.paypal.com"
    for link in info.get("links", []):
        if link.get("rel") == "approve":
            url = link.get("href", "")
            parsed = urlsplit(url)
            if parsed.scheme != "https" or parsed.netloc != host:
                fail(502, "INVALID_PAYPAL_RESPONSE")
            return url
    return None


def bind(db, info):
    """Bind only an existing opaque checkout reference for this plan and merchant environment."""
    sid = identifier(info.get("id"))
    state = info.get("status")
    if state not in STATES:
        fail(502, "INVALID_PAYPAL_RESPONSE")
    row = db.execute("SELECT * FROM paypal_subscriptions WHERE reference=? AND environment=?",
                     (info.get("custom_id"), env())).fetchone()
    if not row:
        return None
    if info.get("plan_id") != row["plan_id"] or row["subscription_id"] not in {None, sid}:
        fail(409, "SUBSCRIPTION_MISMATCH")
    stamp = info.get("status_update_time") or info.get("update_time") or info.get("create_time")
    updated = timestamp(stamp) if stamp else 0
    url = approval(info)
    with write_transaction(db):
        db.execute("UPDATE paypal_subscriptions SET subscription_id=?, status=?, "
                   "approval_url=COALESCE(?,approval_url), synced_at=?, remote_updated=MAX(remote_updated,?) "
                   "WHERE reference=? AND (subscription_id IS NULL OR subscription_id=?) "
                   "AND status NOT IN ('CANCELLED','EXPIRED') AND (remote_updated<=? OR ?) "
                   "AND (? != 'APPROVAL_PENDING' OR status IN ('CREATING','APPROVAL_PENDING')) "
                   "AND (? != 'APPROVED' OR status NOT IN ('ACTIVE','SUSPENDED'))",
                   (sid, state, url, int(time.time()), updated, row["reference"], sid, updated,
                    state in TERMINAL, state, state))
        result = db.execute("SELECT * FROM paypal_subscriptions WHERE reference=?", (row["reference"],)).fetchone()
        if result["subscription_id"] != sid:
            fail(409, "SUBSCRIPTION_MISMATCH")
        return result


def details(db, pp, sid, expected=None):
    info = pp.call("GET", SUBSCRIPTIONS + "/" + identifier(sid))
    if info.get("id") != sid or (expected and info.get("custom_id") != expected):
        fail(409, "SUBSCRIPTION_MISMATCH")
    return bind(db, info)


def apply_sale(db, row, sid, amount, currency, when):
    if exact(amount, currency, "20"):
        record_payment(db, provider=sale_provider(), transaction_id=identifier(sid), user_id=row["user_id"],
                       amount_minor=2000, currency="USD", months=1, paid_at=timestamp(when))


def sync_transactions(db, pp, row):
    # Overlap the previous window to catch delayed settlements. Receipt IDs absorb repeats.
    start = max(row["created_at"] - 60, row["transactions_at"] - 30 * DAY)
    end = int(time.time())
    while start < end:
        stop = min(end, start + 30 * DAY)
        while True:
            records = pp.call("GET", SUBSCRIPTIONS + "/" + row["subscription_id"] + "/transactions",
                              params={"start_time": utc(start), "end_time": utc(stop)})
            sales = records.get("transactions", [] if records.get("total_items") == 0 else None)
            if not isinstance(sales, list):
                fail(502, "INVALID_PAYPAL_RESPONSE")
            if records.get("total_pages", 1) <= 1 and records.get("total_items", len(sales)) <= len(sales):
                break
            # The transaction API accepts date bounds. Split large result sets without skipping receipts.
            if stop - start < 2:
                fail(502, "INVALID_PAYPAL_RESPONSE")
            stop = (start + stop) // 2
        with write_transaction(db):
            for sale in sales:
                state = sale.get("status")
                if state == "COMPLETED":
                    amount = sale.get("amount_with_breakdown", {}).get("gross_amount", {})
                    apply_sale(db, row, sale.get("id"), amount.get("value"), amount.get("currency_code"), sale.get("time"))
                elif state in {"REFUNDED", "PARTIALLY_REFUNDED", "REVERSED"}:
                    revoke_payment(db, provider=sale_provider(), transaction_id=identifier(sale.get("id")))
            db.execute("UPDATE paypal_subscriptions SET transactions_at=MAX(transactions_at,?) WHERE reference=?",
                       (stop, row["reference"]))
        start = stop


def recover_unbound(db, pp, row):
    # The create response may have been lost. After 72 hours PayPal forgets its request ID.
    # Search the merchant's complete creation window before releasing the local checkout.
    page = 1
    start = row["created_at"]
    while True:
        result = pp.call("GET", SUBSCRIPTIONS, params={
            "plan_ids": row["plan_id"], "created_after": utc(start - 300),
            "created_before": utc(start + 72 * 3600 + 300), "page": page, "page_size": 20,
        })
        candidates = result.get("subscriptions")
        if not isinstance(candidates, list):
            fail(502, "INVALID_PAYPAL_RESPONSE")
        for candidate in candidates:
            sid = identifier(candidate.get("id"))
            if not candidate.get("custom_id"):
                candidate = pp.call("GET", SUBSCRIPTIONS + "/" + sid)
            if candidate.get("custom_id") == row["reference"]:
                return details(db, pp, sid, row["reference"])
        if not any(link.get("rel") == "next" for link in result.get("links", [])):
            break
        page += 1
    with write_transaction(db):
        db.execute("UPDATE paypal_subscriptions SET status='EXPIRED' WHERE reference=? "
                   "AND status='CREATING' AND subscription_id IS NULL", (row["reference"],))
    return latest(db, row["user_id"])


def create_subscription(db, pp, row):
    info = pp.call("POST", SUBSCRIPTIONS, headers={
        "PayPal-Request-Id": row["reference"], "Prefer": "return=representation",
    }, json={"plan_id": row["plan_id"], "custom_id": row["reference"],
             "application_context": {"brand_name": "ProteinMind", "user_action": "SUBSCRIBE_NOW",
                                     "shipping_preference": "NO_SHIPPING",
                                     "return_url": _origin() + "/membership/?paypal=return",
                                     "cancel_url": _origin() + "/membership/?paypal=cancel"}})
    sid = identifier(info.get("id"))
    if info.get("custom_id") != row["reference"] or not info.get("plan_id"):
        return details(db, pp, sid, row["reference"])
    return bind(db, info)


@router.get("/status")
def billing_status(request: Request, user: str = Depends(authenticated_user)):
    with database(request) as db:
        row = latest(db, user)
        if (checkout_enabled() and row and row["subscription_id"] and row["status"] not in TERMINAL
                and row["synced_at"] < time.time() - 60):
            try:
                with paypal(request) as pp:
                    details(db, pp, row["subscription_id"], row["reference"])
            except HTTPException as exc:
                if exc.status_code != 503:
                    raise
                return private({**status(db, user), "sync_pending": True})
        return private(status(db, user))


@router.post("/subscribe", dependencies=[Depends(_same_origin)])
def subscribe(request: Request, user: str = Depends(authenticated_user)):
    with database(request) as db, paypal(request) as pp:
        row = latest(db, user)
        if row and row["subscription_id"] and row["status"] not in TERMINAL:
            details(db, pp, row["subscription_id"], row["reference"])
        if row and row["status"] == "CREATING" and row["created_at"] <= time.time() - 72 * 3600:
            recover_unbound(db, pp, row)
        row = latest(db, user)
        plan = None
        if not row or row["status"] in TERMINAL | {"CREATING"}:
            plan = row["plan_id"] if row and row["status"] == "CREATING" else os.environ["PAYPAL_PLAN_ID"]
            validate_plan(pp, plan)
        with write_transaction(db):
            row = latest(db, user)
            if not row or row["status"] in TERMINAL:
                db.execute("INSERT INTO paypal_subscriptions(reference,user_id,environment,plan_id,status,created_at) "
                           "VALUES(?,?,?,?,'CREATING',?)", (str(uuid.uuid4()), user, env(),
                           os.environ["PAYPAL_PLAN_ID"], int(time.time())))
                row = latest(db, user)
        if row["status"] == "CREATING":
            if plan != row["plan_id"]:
                validate_plan(pp, row["plan_id"])
            row = create_subscription(db, pp, row)
        if row["status"] != "APPROVAL_PENDING":
            fail(409, "SUBSCRIPTION_EXISTS")
        if not row["approval_url"]:
            fail(503, "PAYPAL_UNAVAILABLE")
        return private({"url": row["approval_url"]})


@router.post("/cancel", dependencies=[Depends(_same_origin)])
def cancel(request: Request, user: str = Depends(authenticated_user)):
    with database(request) as db, paypal(request) as pp:
        row = latest(db, user)
        if row and row["status"] not in TERMINAL:
            if not row["subscription_id"]:
                fail(409, "SUBSCRIPTION_PENDING")
            row = details(db, pp, row["subscription_id"], row["reference"])
            if row["status"] not in TERMINAL:
                if row["status"] not in CANCELLABLE:
                    fail(409, "SUBSCRIPTION_PENDING")
                pp.call("POST", SUBSCRIPTIONS + "/" + row["subscription_id"] + "/cancel",
                        json={"reason": "Cancelled at the account holder's request."})
                with write_transaction(db):
                    db.execute("UPDATE paypal_subscriptions SET status='CANCELLED' WHERE reference=?", (row["reference"],))
        return private(status(db, user))


@router.post("/sync", dependencies=[Depends(_same_origin)])
def sync(request: Request, user: str = Depends(authenticated_user)):
    with database(request) as db, paypal(request) as pp:
        row = latest(db, user)
        if row and row["status"] == "CREATING" and row["created_at"] <= time.time() - 72 * 3600:
            row = recover_unbound(db, pp, row)
        if row and row["subscription_id"]:
            row = details(db, pp, row["subscription_id"], row["reference"])
            if row["status"] != "APPROVAL_PENDING":
                sync_transactions(db, pp, row)
        return private(status(db, user))


@router.post("/webhook")
def webhook(request: Request, event: dict):
    keys = ("auth_algo", "cert_url", "transmission_id", "transmission_sig", "transmission_time")
    verification = {key: request.headers.get("paypal-" + key.replace("_", "-")) for key in keys}
    if not all(verification.values()):
        fail(400, "INVALID_WEBHOOK")
    with paypal(request) as pp:
        verified = pp.call("POST", "/v1/notifications/verify-webhook-signature", json={
            **verification, "webhook_id": os.environ["PAYPAL_WEBHOOK_ID"], "webhook_event": event,
        })
        if verified.get("verification_status") != "SUCCESS":
            fail(403, "INVALID_WEBHOOK")
        event_type = event.get("event_type")
        resource = event.get("resource", {})
        with database(request) as db:
            if event_type in EVENTS:
                # Fetch the current resource, so a late lifecycle event cannot reopen a cancelled subscription.
                if db.execute("SELECT 1 FROM paypal_subscriptions WHERE environment=? "
                              "AND (reference=? OR subscription_id=?)",
                              (env(), resource.get("custom_id"), resource.get("id"))).fetchone():
                    details(db, pp, resource.get("id"))
            elif event_type == "PAYMENT.SALE.COMPLETED" and resource.get("state") == "completed":
                agreement = resource.get("billing_agreement_id")
                if agreement:
                    row = details(db, pp, agreement)
                    if row:
                        amount = resource.get("amount", {})
                        apply_sale(db, row, resource.get("id"), amount.get("total"), amount.get("currency"),
                                   resource.get("create_time") or event.get("create_time"))
            elif event_type in {"PAYMENT.SALE.REFUNDED", "PAYMENT.SALE.REVERSED"}:
                sale_id = resource.get("sale_id")
                if not sale_id and (event.get("resource_type") == "sale" or event_type == "PAYMENT.SALE.REVERSED"):
                    sale_id = resource.get("id")
                revoke_payment(db, provider=sale_provider(), transaction_id=identifier(sale_id))
    return {"ok": True}
