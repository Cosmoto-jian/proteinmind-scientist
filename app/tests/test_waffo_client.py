import asyncio
import base64
import hashlib
import json
import time

import httpx
import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from app.waffo_client import WaffoClient, WaffoError, verify_webhook

STORE = "STO_" + "a" * 22
MERCHANT = "MER_" + "b" * 22
PRODUCT = "PROD_" + "c" * 22
ORDER = "ORD_" + "d" * 22
SESSION = "cs_550e8400-e29b-41d4-a716-446655440000"
EXPIRY = "2030-01-01T00:00:00Z"
BUYER = "user-unique-id"
REFERENCE = "pk-ref-1234567890"
SUCCESS_URL = "https://proteinmind.cn/membership/?waffo=return"
SUBSCRIPTION_PRODUCT = {
    "id": PRODUCT,
    "billingPeriod": "monthly",
    "status": "active",
    "prices": [{"currency": "USD", "priceInfo": {"amount": "20.00", "taxCategory": "saas"}}],
}
STORE_RECORD = {"id": STORE, "slug": "proteinmind", "prodEnabled": True, "status": "active"}


@pytest.fixture(scope="module")
def keys():
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


def client(keys, handler, **kwargs):
    key = keys.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                             serialization.NoEncryption())
    return WaffoClient(MERCHANT, key, STORE, transport=httpx.MockTransport(handler), **kwargs)


def wire_response(data, mode="prod"):
    return httpx.Response(200, headers={"X-Waffo-Environment": mode}, json={"data": data})


def assert_signed(request, key):
    assert request.url.host == "api.waffo.ai"
    assert request.headers["X-Merchant-Id"] == MERCHANT
    assert "X-Environment" not in request.headers
    stamp = request.headers["X-Timestamp"]
    assert abs(int(stamp) - time.time()) < 5
    digest = base64.b64encode(hashlib.sha256(request.content).digest()).decode("ascii")
    canonical = f"POST\n{request.url.path}\n{stamp}\n{digest}".encode("ascii")
    key.public_key().verify(base64.b64decode(request.headers["X-Signature"]), canonical,
                           padding.PKCS1v15(), hashes.SHA256())


@pytest.mark.parametrize(("base", "mode"), [
    ("https://pancake.waffo.ai/store/proteinmind/checkout/", "prod"),
    ("https://checkout.waffo.ai/proteinmind/checkout/", "test"),
])
def test_checkout_matches_official_request_and_fragment(keys, base, mode):
    calls = []

    def upstream(request):
        assert_signed(request, keys)
        calls.append(request.url.path)
        payload = json.loads(request.content)
        if request.url.path == "/v1/graphql":
            assert payload["variables"]["store"] == STORE
            if "store(" in payload["query"]:
                return wire_response({"store": STORE_RECORD}, mode)
            return wire_response({"subscriptionProducts": [SUBSCRIPTION_PRODUCT]}, mode)
        if request.url.path.endswith("/issue-session-token"):
            assert payload == {"productId": PRODUCT, "buyerIdentity": BUYER}
            assert "X-Idempotency-Key" not in request.headers
            return wire_response({"token": "jwt.buyer.signed", "expiresAt": EXPIRY}, mode)
        assert request.url.path == "/v1/actions/checkout/create-session"
        assert request.headers["X-Idempotency-Key"] == REFERENCE
        assert payload == {
            "productId": PRODUCT,
            "currency": "USD",
            "buyerEmail": "buyer@example.test",
            "orderMerchantExternalId": REFERENCE,
            "successUrl": SUCCESS_URL,
            "withTrial": False,
            "allowPromotionCodes": False,
            "expiresInSeconds": 1800,
            "priceSnapshot": {"amount": "20.00", "taxCategory": "saas"},
        }
        return wire_response({"checkoutUrl": base + SESSION, "sessionId": SESSION, "expiresAt": EXPIRY}, mode)

    result = asyncio.run(client(keys, upstream, mode=mode).create_checkout(
        product_id=PRODUCT, buyer_identity=BUYER, reference=REFERENCE, success_url=SUCCESS_URL,
        buyer_email="buyer@example.test",
    ))
    query = "?test=true" if mode == "test" else ""
    assert result == {"checkoutUrl": base + SESSION + query + "#token=jwt.buyer.signed",
                      "sessionId": SESSION, "expiresAt": EXPIRY}
    assert len(calls) == 4


@pytest.mark.parametrize("unsafe", [
    "https://checkout.waffo.ai.evil.test/proteinmind/checkout/" + SESSION,
    "https://checkout.waffo.ai@evil.test/proteinmind/checkout/" + SESSION,
    "https://checkout.waffo.ai/other-store/checkout/" + SESSION,
    "https://checkout.waffo.ai/proteinmind/checkout/" + SESSION + "?test=true",
    "https://checkout.waffo.ai/proteinmind/checkout/" + SESSION + "#token=other.token.value",
])
def test_rejects_checkout_redirect_outside_verified_store(keys, unsafe):
    def upstream(request):
        if request.url.path == "/v1/graphql":
            payload = json.loads(request.content)
            return wire_response({"store": STORE_RECORD} if "store(" in payload["query"] else
                                 {"subscriptionProducts": [SUBSCRIPTION_PRODUCT]})
        if request.url.path.endswith("/issue-session-token"):
            return wire_response({"token": "jwt.buyer.signed"})
        return wire_response({"checkoutUrl": unsafe, "sessionId": SESSION, "expiresAt": EXPIRY})

    with pytest.raises(WaffoError, match="checkout URL"):
        asyncio.run(client(keys, upstream).create_checkout(
            product_id=PRODUCT, buyer_identity=BUYER, reference=REFERENCE, success_url=SUCCESS_URL,
        ))


def test_blocks_checkout_for_wrong_product_plan(keys):
    def upstream(request):
        assert request.url.path == "/v1/graphql"
        payload = json.loads(request.content)
        return wire_response({"store": STORE_RECORD} if "store(" in payload["query"] else
                             {"subscriptionProducts": [{**SUBSCRIPTION_PRODUCT, "billingPeriod": "yearly"}]})

    with pytest.raises(WaffoError, match="subscription product"):
        asyncio.run(client(keys, upstream).create_checkout(
            product_id=PRODUCT, buyer_identity=BUYER, reference=REFERENCE, success_url=SUCCESS_URL,
        ))


def test_blocks_checkout_until_store_is_approved_for_production(keys):
    def upstream(request):
        assert request.url.path == "/v1/graphql"
        body = json.loads(request.content)
        if "store(" in body["query"]:
            return wire_response({"store": {**STORE_RECORD, "prodEnabled": False}})
        return wire_response({"subscriptionProducts": [SUBSCRIPTION_PRODUCT]})

    with pytest.raises(WaffoError, match="not approved for production"):
        asyncio.run(client(keys, upstream).create_checkout(
            product_id=PRODUCT, buyer_identity=BUYER, reference=REFERENCE, success_url=SUCCESS_URL,
        ))


@pytest.mark.parametrize("response_mode", ["prod", ""])
def test_test_mode_rejects_unverified_environment_before_signed_writes(keys, response_mode):
    def upstream(request):
        assert request.url.path == "/v1/graphql"
        return wire_response({"store": STORE_RECORD}, response_mode)

    with pytest.raises(WaffoError, match="configured environment"):
        asyncio.run(client(keys, upstream, mode="test").register_webhook(
            url="https://proteinmind.cn/api/billing/waffo/webhook/test",
            events=["subscription.activated"], idempotency_key=REFERENCE,
        ))


def test_subscription_lookup_is_pinned_to_store_and_reference(keys):
    row = {"id": ORDER, "status": "canceling", "store": {"id": STORE}, "billingPeriod": "monthly",
           "subscriptionProduct": {"id": PRODUCT}, "orderMerchantExternalId": REFERENCE,
           "currentPeriodEnd": EXPIRY}

    def upstream(request):
        assert_signed(request, keys)
        body = json.loads(request.content)
        if "subscriptionOrders(" in body["query"]:
            assert body["variables"] == {"store": STORE, "reference": REFERENCE}
            assert "limit: 2" in body["query"]
            return wire_response({"subscriptionOrders": [row]})
        assert body["variables"] == {"id": ORDER}
        return wire_response({"subscriptionOrder": row})

    waffo = client(keys, upstream)
    assert asyncio.run(waffo.get_subscription_by_reference(REFERENCE)) == row
    assert asyncio.run(waffo.get_subscription(ORDER)) == row
    row["store"]["id"] = "STO_" + "x" * 22
    with pytest.raises(WaffoError, match="subscription scope"):
        asyncio.run(waffo.get_subscription(ORDER))


def signed_header(payload, key, when=None):
    stamp = str(round(time.time() * 1000) if when is None else when)
    signature = key.sign(stamp.encode() + b"." + payload, padding.PKCS1v15(), hashes.SHA256())
    return f"t={stamp},v1={base64.b64encode(signature).decode()}"


def test_webhook_verifies_exact_raw_bytes_timestamp_and_scope(keys):
    pubkey = keys.public_key().public_bytes(serialization.Encoding.PEM,
                                           serialization.PublicFormat.SubjectPublicKeyInfo)
    event = {"eventType": "subscription.renewed", "eventId": ORDER, "storeId": STORE,
             "mode": "prod", "data": {"productName": "蛋白研究 · Pro"}}
    raw = json.dumps(event, ensure_ascii=False, indent=2).encode()
    sign = signed_header(raw, keys)
    assert verify_webhook(raw, sign, mode="prod", store_id=STORE, public_key=pubkey) == event
    with pytest.raises(ValueError):
        verify_webhook(json.dumps(event).encode(), sign, mode="prod", store_id=STORE, public_key=pubkey)
    with pytest.raises(ValueError):
        verify_webhook(raw, sign, mode="test", store_id=STORE, public_key=pubkey)
    with pytest.raises(ValueError):
        verify_webhook(raw, sign, mode="prod", store_id="STO_" + "0" * 22, public_key=pubkey)
    with pytest.raises(ValueError):
        verify_webhook(raw, signed_header(raw, keys, round((time.time() - 3000) * 1000)),
                       mode="prod", store_id=STORE, public_key=pubkey)
