"""ProteinMind's Waffo Pancake subscription and entitlement routes."""

from __future__ import annotations

import os
import sqlite3
import time
import uuid
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, StrictBool

from app.db import connect_db
from app.identity import _origin, _same_origin, authenticated_user
from app.membership import membership_status, production_membership, time_now, waffo_expiry, write_transaction
from app.waffo_client import WaffoClient, WaffoError, verify_webhook

STORE = "STO_1VfbKI7y8Upjjrzv04I58u"
CHECKOUT_SECONDS = 1800
CHECKOUT_GRACE = 120
TERMS_VERSION = 1
TERMINAL = {"CANCELLED", "EXPIRED"}
CANCELLABLE = {"ACTIVE", "PAST_DUE"}
PROVIDER_STATES = {
    "pending": "APPROVAL_PENDING",
    "active": "ACTIVE",
    "canceling": "CANCELING",
    "canceled": "CANCELLED",
    "past_due": "PAST_DUE",
    "expired": "EXPIRED",
}
PERIOD_EVENTS = {"subscription.activated", "subscription.renewed", "subscription.recovered"}
EVENTS = PERIOD_EVENTS | {
    "subscription.payment_succeeded", "subscription.canceling", "subscription.uncanceled",
    "subscription.canceled", "subscription.past_due", "subscription.plan_changed", "refund.succeeded",
}
router = APIRouter(prefix="/api/billing")


class CheckoutRequest(BaseModel):
    terms_accepted: StrictBool


@dataclass(frozen=True)
class Billing:
    mode: str
    merchant_id: str
    product_id: str

    @classmethod
    def from_env(cls):
        return cls(os.getenv("WAFFO_MODE", "prod"), os.getenv("WAFFO_MERCHANT_ID", ""),
                   os.getenv("WAFFO_PRODUCT_ID", ""))

    def configured(self):
        return self.mode in {"test", "prod"} and all((
            self.merchant_id, self.product_id, private_key_available(),
        ))

    def permits(self, user):
        return self.configured() and (self.mode == "prod" or os.getenv("WAFFO_TEST_USER_ID") == user)

    def can_checkout(self, user):
        return self.permits(user) and os.getenv("WAFFO_ENABLE_CHECKOUT") == "1"


def private_key_available():
    path = os.getenv("WAFFO_PRIVATE_KEY_FILE")
    return bool(os.getenv("WAFFO_PRIVATE_KEY") or (path and Path(path).is_file()))


def checkout_enabled(user):
    return Billing.from_env().can_checkout(user)


def fail(status, code):
    raise HTTPException(status, detail={"code": code})


def private(data):
    return JSONResponse(data, headers={"Cache-Control": "no-store"})


@contextmanager
def database(request):
    try:
        with closing(connect_db(request.app.state.settings.db_path)) as db:
            yield db
    except sqlite3.Error as exc:
        raise HTTPException(503, detail={"code": "GATEWAY_UNAVAILABLE"}) from exc


def make_client(request, settings):
    path = os.getenv("WAFFO_PRIVATE_KEY_FILE")
    key = os.getenv("WAFFO_PRIVATE_KEY") or (Path(path).read_text() if path else "")
    return WaffoClient(settings.merchant_id, key, STORE,
                       transport=getattr(request.app.state, "waffo_transport", None), mode=settings.mode)


@contextmanager
def merchant(request, settings):
    if not settings.configured():
        fail(503, "BILLING_NOT_CONFIGURED")
    try:
        yield make_client(request, settings)
    except (WaffoError, ValueError, OSError) as exc:
        raise HTTPException(503, detail={"code": "WAFFO_UNAVAILABLE"}) from exc


def latest(db, user, mode):
    return db.execute(
        "SELECT * FROM waffo_subscriptions WHERE user_id=? AND mode=? "
        "ORDER BY status IN ('CANCELLED','EXPIRED'), created_at DESC, rowid DESC LIMIT 1",
        (user, mode),
    ).fetchone()


def status(db, user, settings):
    row = latest(db, user, settings.mode)
    state = row["status"] if row else "NONE"
    configured = settings.permits(user)
    if configured and settings.mode == "test":
        member, expires = membership_status(waffo_expiry(db, user, "test"))
    else:
        member, expires = production_membership(db, user)
    return {
        "provider": "waffo", "mode": settings.mode, "configured": configured,
        "member": member, "expires_at": expires, "subscription_status": state,
        "can_subscribe": settings.can_checkout(user) and state not in {"ACTIVE", "CANCELING", "PAST_DUE"},
        "can_cancel": configured and state in CANCELLABLE,
    }


def timestamp(value, *, allow_date=False, milliseconds=False):
    try:
        date = datetime.fromisoformat(value)
        if date.tzinfo is None:
            if not (allow_date and len(value) == 10):
                raise ValueError
            date = date.replace(tzinfo=timezone.utc)
        return int(date.timestamp() * (1000 if milliseconds else 1))
    except (TypeError, ValueError, OverflowError):
        fail(422, "INVALID_WAFFO_TIMESTAMP")


def identifier(value, prefix="", *, punctuation="_:-"):
    if (not isinstance(value, str) or not value.startswith(prefix) or not value or len(value) > 180
            or not all(char.isascii() and (char.isalnum() or char in punctuation) for char in value)):
        fail(422, "INVALID_WAFFO_IDENTIFIER")
    return value


def money(value):
    try:
        amount = Decimal(str(value))
        cents = amount * 100
        if not (cents.is_finite() and 0 <= cents <= 100_000_000 and cents == cents.to_integral_value()):
            raise InvalidOperation
        return int(cents)
    except InvalidOperation:
        fail(422, "INVALID_WAFFO_AMOUNT")


def check_order(row, order, *, expected_id=None):
    if not order:
        fail(503, "WAFFO_ORDER_PENDING")
    oid = identifier(order.get("id"), "ORD_")
    product = order.get("subscriptionProduct") or {}
    if ((expected_id is not None and oid != expected_id) or row["order_id"] not in (None, oid)
            or order.get("orderMerchantExternalId") != row["reference"]
            or product.get("id") != row["product_id"] or order.get("billingPeriod") != "monthly"
            or order.get("merchantProvidedBuyerIdentity") not in (None, row["user_id"])):
        fail(409, "WAFFO_ORDER_MISMATCH")
    return oid


def bind_order(db, row, oid):
    changed = db.execute(
        "UPDATE waffo_subscriptions SET order_id=? WHERE reference=? AND (order_id IS NULL OR order_id=?)",
        (oid, row["reference"], oid),
    ).rowcount
    if not changed:
        fail(409, "WAFFO_ORDER_MISMATCH")


def update_status(db, row, state, updated):
    if state not in PROVIDER_STATES:
        fail(422, "INVALID_WAFFO_STATUS")
    db.execute(
        "UPDATE waffo_subscriptions SET status=?,status_at=? WHERE reference=? AND status_at<=? "
        "AND status NOT IN ('CANCELLED','EXPIRED')",
        (PROVIDER_STATES[state], updated, row["reference"], updated),
    )


def put_period(db, reference, period, starts_at, ends_at, billing_period):
    if type(period) is not int or period < 1 or billing_period != "monthly":
        fail(422, "INVALID_WAFFO_PERIOD")
    start, end = timestamp(starts_at, allow_date=True), timestamp(ends_at, allow_date=True)
    if not 0 < end - start <= 32 * 86400:
        fail(422, "INVALID_WAFFO_PERIOD")
    db.execute("INSERT OR IGNORE INTO waffo_periods VALUES(?,?,?,?)", (reference, period, start, end))
    recorded = db.execute("SELECT starts_at,ends_at FROM waffo_periods WHERE reference=? AND period=?",
                          (reference, period)).fetchone()
    if tuple(recorded) != (start, end):
        fail(409, "WAFFO_PERIOD_MISMATCH")


async def refresh(db, api, row):
    order = (await api.get_subscription(row["order_id"]) if row["order_id"]
             else await api.get_subscription_by_reference(row["reference"]))
    if not order:
        if row["order_id"]:
            fail(503, "WAFFO_ORDER_PENDING")
        return None
    oid = check_order(row, order)
    updated = timestamp(order["updatedAt"], milliseconds=True) if order.get("updatedAt") else time.time_ns() // 1_000_000
    with write_transaction(db):
        bind_order(db, row, oid)
        update_status(db, row, order.get("status"), updated)
        if order.get("currentPeriodNumber") and order.get("currentPeriodStart") and order.get("currentPeriodEnd"):
            put_period(db, row["reference"], order["currentPeriodNumber"], order["currentPeriodStart"],
                       order["currentPeriodEnd"], order["billingPeriod"])
    return order


@router.get("/status")
async def billing_status(request: Request, user: str = Depends(authenticated_user)):
    with database(request) as db:
        return private(status(db, user, Billing.from_env()))


@router.post("/subscribe", dependencies=[Depends(_same_origin)])
async def subscribe(payload: CheckoutRequest, request: Request, user: str = Depends(authenticated_user)):
    if not payload.terms_accepted:
        fail(422, "TERMS_ACKNOWLEDGMENT_REQUIRED")
    settings = Billing.from_env()
    if not settings.can_checkout(user):
        fail(503, "BILLING_NOT_CONFIGURED")

    with database(request) as db, merchant(request, settings) as api:
        row = latest(db, user, settings.mode)
        if row and row["status"] in {"CREATING", "APPROVAL_PENDING"} and row["checkout_expires_at"] <= time_now():
            await refresh(db, api, row)
            row = latest(db, user, settings.mode)
            if row["status"] in {"CREATING", "APPROVAL_PENDING"}:
                if row["checkout_expires_at"] + CHECKOUT_GRACE > time_now():
                    fail(409, "WAFFO_CHECKOUT_PENDING")
                if row["order_id"]:
                    await cancel_order(db, api, row, pending_only=True)
                with write_transaction(db):
                    db.execute("UPDATE waffo_subscriptions SET status='EXPIRED' WHERE reference=? "
                               "AND order_id IS NULL AND status IN ('CREATING','APPROVAL_PENDING')",
                               (row["reference"],))

        with write_transaction(db):
            row = latest(db, user, settings.mode)
            if not row or row["status"] in TERMINAL:
                now = time_now()
                db.execute("INSERT INTO waffo_subscriptions(reference,user_id,mode,product_id,status,created_at,"
                           "accepted_terms_version,checkout_expires_at) VALUES(?,?,?,?,?,?,?,?)",
                           ("PM_" + uuid.uuid4().hex, user, settings.mode, settings.product_id,
                            "CREATING", now, TERMS_VERSION, now + CHECKOUT_SECONDS))
                row = latest(db, user, settings.mode)
            if row["status"] not in {"CREATING", "APPROVAL_PENDING"} or row["product_id"] != settings.product_id:
                fail(409, "SUBSCRIPTION_EXISTS")
            reference = row["reference"]

        result = await api.create_checkout(product_id=row["product_id"], buyer_identity=user, reference=reference,
                                           success_url=_origin() + "/membership/?checkout=return",
                                           expires_in_seconds=CHECKOUT_SECONDS)
        with write_transaction(db):
            db.execute("UPDATE waffo_subscriptions SET checkout_expires_at=?,status='APPROVAL_PENDING' "
                       "WHERE reference=? AND status='CREATING'",
                       (timestamp(result["expiresAt"]), reference))
            current = latest(db, user, settings.mode)
            if current["reference"] != reference or current["status"] != "APPROVAL_PENDING":
                fail(409, "SUBSCRIPTION_EXISTS")
        return private({"url": result["checkoutUrl"]})


async def cancel_order(db, api, row, *, pending_only=False):
    result = await api.cancel_subscription(row["order_id"], idempotency_key="cancel-" + row["reference"])
    state = result.get("status")
    if result.get("orderId") != row["order_id"] or state not in {"canceling", "canceled"}:
        fail(503, "WAFFO_CANCEL_UNCONFIRMED")
    with write_transaction(db):
        update_status(db, row, state, time.time_ns() // 1_000_000)
    if pending_only and state != "canceled":
        fail(409, "SUBSCRIPTION_EXISTS")


@router.post("/cancel", dependencies=[Depends(_same_origin)])
async def cancel(request: Request, user: str = Depends(authenticated_user)):
    settings = Billing.from_env()
    if not settings.permits(user):
        fail(503, "BILLING_NOT_CONFIGURED")
    with database(request) as db, merchant(request, settings) as api:
        row = latest(db, user, settings.mode)
        if row and row["status"] not in TERMINAL:
            order = await refresh(db, api, row)
            row = latest(db, user, settings.mode)
            if order and row["status"] in CANCELLABLE | {"APPROVAL_PENDING"}:
                await cancel_order(db, api, row)
        return private(status(db, user, settings))


@router.post("/sync", dependencies=[Depends(_same_origin)])
async def sync(request: Request, user: str = Depends(authenticated_user)):
    settings = Billing.from_env()
    if not settings.permits(user):
        fail(503, "BILLING_NOT_CONFIGURED")
    with database(request) as db, merchant(request, settings) as api:
        row = latest(db, user, settings.mode)
        if row and row["status"] not in TERMINAL:
            await refresh(db, api, row)
        return private(status(db, user, settings))


def apply_payment(db, reference, event_id, data):
    payment = identifier(data.get("paymentId"), "PAY_")
    price = data.get("listPrice") or {}
    subtotal, tax, total = (money(price.get(field)) for field in ("subtotal", "taxAmount", "total"))
    charged = money(data.get("chargedAmount", data.get("amount")))
    period = data.get("periodNumber")
    if (event_id != payment or data.get("paymentStatus") != "succeeded" or type(period) is not int or period < 1
            or min(subtotal, total) <= 0 or 2000 not in (subtotal, total)
            or subtotal + tax != total or charged != total or money(price.get("discountAmount", "0"))):
        fail(422, "WAFFO_AMOUNT_MISMATCH")
    db.execute("INSERT OR IGNORE INTO waffo_charges VALUES(?,?,?,?)", (reference, payment, period, charged))


def apply_event(db, row, data, kind, event_id, updated):
    reference = row["reference"]
    if kind in PERIOD_EVENTS:
        put_period(db, reference, data.get("periodNumber"), data.get("currentPeriodStart"),
                   data.get("currentPeriodEnd"), data.get("billingPeriod"))
    if kind == "subscription.payment_succeeded":
        apply_payment(db, reference, event_id, data)
    elif kind == "refund.succeeded":
        if data.get("refundStatus") != "succeeded":
            fail(422, "INVALID_WAFFO_REFUND")
        payment = identifier(data.get("paymentId"), "PAY_")
        amount = money(data.get("refundedAmount"))
        db.execute("INSERT OR IGNORE INTO waffo_refunds VALUES(?,?,?,?)", (reference, event_id, payment, amount))
    else:
        update_status(db, row, data.get("orderStatus"), updated)


@router.post("/waffo/webhook/{mode}")
async def webhook(request: Request, mode: str):
    settings = Billing.from_env()
    if not settings.configured() or mode != settings.mode:
        fail(404, "WAFFO_WEBHOOK_DISABLED")
    try:
        event = verify_webhook(await request.body(), request.headers.get("X-Waffo-Signature", ""), mode=mode, store_id=STORE)
    except ValueError:
        fail(400, "INVALID_WAFFO_WEBHOOK")
    kind = event.get("eventType")
    if kind not in EVENTS:
        return {"ok": True}
    event_id = identifier(event.get("eventId"), punctuation="_:.-")
    data = event.get("data")
    if not isinstance(data, dict):
        fail(422, "INVALID_WAFFO_EVENT")
    oid = identifier(data.get("orderId"), "ORD_")

    with database(request) as db:
        duplicate = db.execute("SELECT 1 FROM waffo_events WHERE mode=? AND kind=? AND event_id=?",
                               (mode, kind, event_id)).fetchone()
        if duplicate:
            return {"ok": True}
        row = db.execute("SELECT * FROM waffo_subscriptions WHERE mode=? AND (reference=? OR order_id=?)",
                         (mode, data.get("orderMerchantExternalId"), oid)).fetchone()
        if not row:
            return {"ok": True}
        if (data.get("currency") != "USD" or data.get("orderMerchantExternalId") not in (None, row["reference"])
                or data.get("merchantProvidedBuyerIdentity") not in (None, row["user_id"])):
            fail(409, "WAFFO_ORDER_MISMATCH")
        with merchant(request, settings) as api:
            check_order(row, await api.get_subscription(oid), expected_id=oid)
        updated = timestamp(event.get("timestamp"), milliseconds=True)
        with write_transaction(db):
            if not db.execute("INSERT OR IGNORE INTO waffo_events VALUES(?,?,?)", (mode, kind, event_id)).rowcount:
                return {"ok": True}
            bind_order(db, row, oid)
            apply_event(db, row, data, kind, event_id, updated)
        return {"ok": True}
