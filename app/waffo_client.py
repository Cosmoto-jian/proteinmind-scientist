"""Server-side Waffo Pancake protocol for the ProteinMind subscription."""

from __future__ import annotations

import asyncio
import base64
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, InvalidOperation
import hashlib
import json
import re
import time
from urllib.parse import urlsplit

import httpx
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa


_API = "https://api.waffo.ai"
_PRICE = "20.00"
_TAX_CATEGORY = "saas"
_PRODUCT_FIELDS = "id name status billingPeriod metadata prices { currency priceInfo { amount taxCategory } }"
_SUBSCRIPTION_FIELDS = """
    id status billingPeriod currentPeriodNumber currentPeriodStart currentPeriodEnd
    orderMerchantExternalId updatedAt subscriptionProduct { id } store { id }
    priceSnapshot { currency regularPhase { subtotal taxAmount total } }
    payments {
      id status refundStatus periodNumber createdAt
      snapshotAmountDetails { currency subtotal taxAmount total phase }
    }
"""
# Waffo's platform keys from @waffo/pancake-ts 0.28.0 (src/webhooks.ts).
_WEBHOOK_KEYS = {
    "test": b"""-----BEGIN PUBLIC KEY-----
MIIBIjANBgkqhkiG9w0BAQEFAAOCAQ8AMIIBCgKCAQEAxnmRY6yMMA3lVqmAU6ZG
b1sjL/+r/z6E+ZjkXaDAKiqOhk9rpazni0bNsGXwmftTPk9jy2wn+j6JHODD/WH/
SCnSfvKkLIjy4Hk7BuCgB174C0ydan7J+KgXLkOwgCAxxB68t2tezldwo74ZpXgn
F49opzMvQ9prEwIAWOE+kV9iK6gx/AckSMtHIHpUesoPDkldpmFHlB2qpf1vsFTZ
5kD6DmGl+2GIVK01aChy2lk8pLv0yUMu18v44sLkO5M44TkGPJD9qG09wrvVG2wp
OTVCn1n5pP8P+HRLcgzbUB3OlZVfdFurn6EZwtyL4ZD9kdkQ4EZE/9inKcp3c1h4
xwIDAQAB
-----END PUBLIC KEY-----""",
    "prod": b"""-----BEGIN PUBLIC KEY-----
MIIBIjANBgkqhkiG9w0BAQEFAAOCAQ8AMIIBCgKCAQEAz+xApdTIb4ua+DgZKQ54
iBsD82ybyhGCLRETONW4Jgbb3A8DUM1LqBk6r/CmTOCHqLalTQHNigvP3R5zkDNX
iRJz6gA4MJ/+8K0+mnEE2RISQzN+Qu65TNd6svb+INm/kMaftY4uIXr6y6kchtTJ
dwnQhcKdAL2v7h7IFnkVelQsKxDdb2PqX8xX/qwd01iXvMcpCCaXovUwZsxH2QN5
ZKBTseJivbhUeyJCco4fdUyxOMHe2ybCVhyvim2uxAl1nkvL5L8RCWMCAV55LLo0
9OhmLahz/DYNu13YLVP6dvIT09ZFBYU6Owj1NxdinTynlJCFS9VYwBgmftosSE1U
dwIDAQAB
-----END PUBLIC KEY-----""",
}


class WaffoError(RuntimeError):
    """A safe error to report without propagating checkout credentials."""

    def __init__(self, message: str, status: int = 502):
        super().__init__(message)
        self.status = status


def _short_id(value: str, prefix: str) -> str:
    if not isinstance(value, str) or not re.fullmatch(prefix + r"_[0-9A-Za-z]{22}", value):
        raise ValueError(f"Expected {prefix} identifier")
    return value


def _read_private_key(key: str | bytes) -> rsa.RSAPrivateKey:
    raw = key.encode() if isinstance(key, str) else key
    if not isinstance(raw, bytes):
        raise ValueError("Expected a Waffo RSA private key")
    raw = raw.replace(b"\\n", b"\n").strip()
    try:
        if raw.startswith(b"-----BEGIN"):
            private_key = serialization.load_pem_private_key(raw, password=None)
        else:
            private_key = serialization.load_der_private_key(base64.b64decode(b"".join(raw.split()), validate=True), password=None)
    except (TypeError, ValueError) as exc:
        raise ValueError("Invalid Waffo RSA private key") from exc
    if not isinstance(private_key, rsa.RSAPrivateKey) or private_key.key_size < 2048:
        raise ValueError("Expected a Waffo RSA private key of at least 2048 bits")
    return private_key


def _is_https_url(value: str) -> bool:
    try:
        parsed = urlsplit(value)
        return bool(parsed.scheme == "https" and parsed.hostname and not parsed.username
                    and not parsed.password and not parsed.fragment and parsed.port in {None, 443})
    except (ValueError, TypeError, AttributeError):
        return False


def _model_object(value: object, message: str) -> dict:
    if not isinstance(value, dict):
        raise WaffoError(message)
    return value


def _checked_token(data: dict) -> str:
    token = data.get("token")
    if not isinstance(token, str) or len(token) > 4096 or not re.fullmatch(r"[\w-]+\.[\w-]+\.[\w-]+", token, re.ASCII):
        raise WaffoError("Waffo did not return a valid buyer token")
    return token


def _reference(value: str) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}", value):
        raise ValueError("Invalid Waffo merchant order reference")
    return value


@dataclass(frozen=True)
class _Plan:
    product: dict
    slug: str


class WaffoClient:
    def __init__(self, merchant_id: str, private_key: str | bytes, store_id: str,
                 *, mode: str = "prod", transport: httpx.AsyncBaseTransport | None = None):
        self.merchant_id = _short_id(merchant_id, "MER")
        self.store_id = _short_id(store_id, "STO")
        if mode not in _WEBHOOK_KEYS:
            raise ValueError("Expected Waffo mode prod or test")
        self.mode = mode
        self._private_key = _read_private_key(private_key)
        self._transport = transport
        self._environment_verified = False

    async def _post(self, path: str, data: dict, *, idempotency_key: str | None = None) -> dict:
        if path != "/v1/graphql" and not self._environment_verified:
            await self.get_store()
        body = json.dumps(data, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()
        timestamp = str(int(time.time()))
        body_digest = base64.b64encode(hashlib.sha256(body).digest()).decode("ascii")
        canonical = f"POST\n{path}\n{timestamp}\n{body_digest}".encode("ascii")
        signature = self._private_key.sign(canonical, padding.PKCS1v15(), hashes.SHA256())
        headers = {
            "Content-Type": "application/json",
            "X-Merchant-Id": self.merchant_id,
            "X-Timestamp": timestamp,
            "X-Signature": base64.b64encode(signature).decode("ascii"),
        }
        if idempotency_key is not None:
            headers["X-Idempotency-Key"] = _reference(idempotency_key)
        try:
            async with httpx.AsyncClient(base_url=_API, timeout=12.0, follow_redirects=False,
                                         trust_env=False, transport=self._transport) as client:
                response = await client.post(path, content=body, headers=headers)
        except httpx.RequestError as exc:
            raise WaffoError("Waffo API is temporarily unavailable", 503) from exc
        if not response.is_success:
            raise WaffoError("Waffo rejected the request", response.status_code)
        if response.headers.get("X-Waffo-Environment") != self.mode:
            raise WaffoError("Waffo API credentials are not verified for the configured environment")
        try:
            envelope = response.json()
        except ValueError as exc:
            raise WaffoError("Waffo returned malformed JSON") from exc
        if not isinstance(envelope, dict) or envelope.get("errors"):
            raise WaffoError("Waffo returned an error envelope")
        result = _model_object(envelope.get("data"), "Waffo returned no response data")
        self._environment_verified = True
        return result

    async def _query(self, query: str, **variables) -> dict:
        return await self._post("/v1/graphql", {"query": query, "variables": variables})

    async def get_store(self) -> dict:
        data = await self._query("""
            query ProteinMindStore($store: String!) {
              store(id: $store) { id name slug status website prodEnabled }
            }
        """, store=self.store_id)
        store = _model_object(data.get("store"), "Waffo store is unavailable for these credentials")
        if store.get("id") != self.store_id:
            raise WaffoError("Unexpected Waffo store scope")
        return store

    async def list_products(self) -> list[dict]:
        data = await self._query(f"""
            query ProteinMindProducts($store: String!) {{
              subscriptionProducts(storeId: $store) {{ {_PRODUCT_FIELDS} }}
            }}
        """, store=self.store_id)
        rows = data.get("subscriptionProducts")
        if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
            raise WaffoError("Invalid Waffo product catalog")
        return rows

    async def _plan(self, product_id: str) -> _Plan:
        _short_id(product_id, "PROD")
        store, products = await asyncio.gather(self.get_store(), self.list_products())
        if self.mode == "prod" and store.get("prodEnabled") is not True:
            raise WaffoError("Waffo store is not approved for production payments", 503)
        slug = store.get("slug")
        if store.get("status") != "active" or not isinstance(slug, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", slug):
            raise WaffoError("Waffo store is not active", 503)
        matches = [product for product in products if product.get("id") == product_id]
        if len(matches) == 1:
            product = matches[0]
            prices = product.get("prices")
            if (product.get("status") == "active" and product.get("billingPeriod") == "monthly"
                    and isinstance(prices, list) and _expected_price(prices)):
                return _Plan(product, slug)
        raise WaffoError("Waffo subscription product is not an active US$20 monthly plan", 503)

    async def verify_product(self, product_id: str) -> dict:
        return (await self._plan(product_id)).product

    async def create_checkout(self, *, product_id: str, buyer_identity: str, reference: str,
                              success_url: str, buyer_email: str | None = None,
                              expires_in_seconds: int = 1800) -> dict:
        _reference(reference)
        if not buyer_identity or not _is_https_url(success_url) or not 60 <= expires_in_seconds <= 86400:
            raise ValueError("Invalid authenticated Waffo checkout request")
        plan = await self._plan(product_id)
        payload = {
            "productId": product_id, "currency": "USD", "orderMerchantExternalId": reference,
            "successUrl": success_url, "withTrial": False, "allowPromotionCodes": False,
            "expiresInSeconds": expires_in_seconds,
            "priceSnapshot": {"amount": _PRICE, "taxCategory": _TAX_CATEGORY},
        }
        if buyer_email:
            payload["buyerEmail"] = buyer_email
        token_data, session = await asyncio.gather(
            self._post("/v1/actions/auth/issue-session-token", {"productId": product_id, "buyerIdentity": buyer_identity}),
            self._post("/v1/actions/checkout/create-session", payload, idempotency_key=reference),
        )
        return self._checkout_result(session, _checked_token(token_data), plan.slug)

    def _checkout_result(self, session: dict, token: str, slug: str) -> dict:
        session_id = session.get("sessionId")
        if not isinstance(session_id, str) or not re.fullmatch(r"cs_[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", session_id):
            raise WaffoError("Invalid Waffo checkout session ID")
        expiry = session.get("expiresAt")
        try:
            if datetime.fromisoformat(expiry).tzinfo is None:
                raise ValueError("Expected timezone")
        except (TypeError, ValueError) as exc:
            raise WaffoError("Invalid Waffo checkout session expiry") from exc
        url = session.get("checkoutUrl")
        if not _is_https_url(url):
            raise WaffoError("Invalid Waffo checkout URL")
        parsed = urlsplit(url)
        paths = {
            "pancake.waffo.ai": f"/store/{slug}/checkout/{session_id}",
            "checkout.waffo.ai": f"/{slug}/checkout/{session_id}",
        }
        if paths.get(parsed.netloc) != parsed.path or parsed.query not in ({"", "test=true"} if self.mode == "test" else {""}):
            raise WaffoError("Invalid Waffo checkout URL")
        query = "?test=true" if self.mode == "test" else ""
        return {"checkoutUrl": f"https://{parsed.netloc}{parsed.path}{query}#token={token}",
                "sessionId": session_id, "expiresAt": expiry}

    def _check_subscription(self, value: object) -> dict:
        row = _model_object(value, "Invalid Waffo subscription")
        store = _model_object(row.get("store"), "Missing Waffo subscription store")
        if store.get("id") != self.store_id:
            raise WaffoError("Unexpected Waffo subscription scope")
        return row

    async def get_subscription(self, order_id: str) -> dict | None:
        _short_id(order_id, "ORD")
        data = await self._query(f"""
            query ProteinMindSubscription($id: String!) {{
              subscriptionOrder(id: $id) {{ {_SUBSCRIPTION_FIELDS} }}
            }}
        """, id=order_id)
        row = data.get("subscriptionOrder")
        if row is None:
            return None
        row = self._check_subscription(row)
        if row.get("id") != order_id:
            raise WaffoError("Unexpected Waffo subscription ID")
        return row

    async def get_subscription_by_reference(self, reference: str) -> dict | None:
        _reference(reference)
        data = await self._query(f"""
            query ProteinMindSubscriptionReference($store: String!, $reference: String!) {{
              subscriptionOrders(storeId: $store, filter: {{orderMerchantExternalId: {{eq: $reference}}}}, limit: 2) {{
                {_SUBSCRIPTION_FIELDS}
              }}
            }}
        """, store=self.store_id, reference=reference)
        rows = data.get("subscriptionOrders")
        if rows == []:
            return None
        if not isinstance(rows, list) or len(rows) != 1:
            raise WaffoError("Waffo subscription reference is not unique")
        row = self._check_subscription(rows[0])
        if row.get("orderMerchantExternalId") != reference:
            raise WaffoError("Unexpected Waffo subscription reference")
        return row

    async def cancel_subscription(self, order_id: str, *, idempotency_key: str) -> dict:
        _short_id(order_id, "ORD")
        result = await self._post("/v1/actions/subscription-order/cancel-order", {"orderId": order_id},
                                  idempotency_key=idempotency_key)
        if result.get("orderId") != order_id or result.get("status") not in {"canceling", "canceled"}:
            raise WaffoError("Unexpected Waffo cancellation response")
        return result

    async def create_portal_link(self, buyer_identity: str) -> str:
        if not buyer_identity:
            raise ValueError("Waffo portal requires an authenticated buyer")
        result = await self._post("/v1/actions/auth/issue-session-token", {
            "storeId": self.store_id, "buyerIdentity": buyer_identity, "purpose": "portal",
        })
        url = result.get("portalUrl")
        expected = f"https://pancake.waffo.ai/consumer/portal/store/{self.store_id}"
        if url != expected:
            raise WaffoError("Invalid Waffo customer portal URL")
        return f"{expected}#token={_checked_token(result)}"

    async def create_subscription_product(self, *, name: str, idempotency_key: str,
                                          description: str | None = None) -> dict:
        fields = {"storeId": self.store_id, "name": name, "billingPeriod": "monthly",
                  "prices": {"USD": {"amount": _PRICE, "taxCategory": _TAX_CATEGORY}}}
        if description:
            fields["description"] = description
        result = await self._post("/v1/actions/subscription-product/create-product", fields,
                                  idempotency_key=idempotency_key)
        return _model_object(result.get("product"), "Invalid Waffo product creation response")

    async def list_webhooks(self) -> list[dict]:
        data = await self._query("""
            query ProteinMindWebhooks($store: String!) {
              store(id: $store) { id storeWebhooks { id url events testMode channel } }
            }
        """, store=self.store_id)
        store = _model_object(data.get("store"), "Cannot list Waffo webhooks")
        if store.get("id") != self.store_id or not isinstance(store.get("storeWebhooks"), list):
            raise WaffoError("Unexpected Waffo webhook scope")
        return store["storeWebhooks"]

    async def register_webhook(self, *, url: str, events: list[str], idempotency_key: str) -> dict:
        if not _is_https_url(url) or not events:
            raise ValueError("Expected an HTTPS webhook URL and Waffo events")
        result = await self._post("/v1/actions/store/add-webhook", {
            "storeId": self.store_id, "channel": "http", "url": url,
            "events": events, "testMode": self.mode == "test",
        }, idempotency_key=idempotency_key)
        return _model_object(result.get("webhook"), "Invalid Waffo webhook creation response")


def _expected_price(prices: list) -> bool:
    usd = [row.get("priceInfo") for row in prices if isinstance(row, dict) and row.get("currency") == "USD"]
    if len(usd) != 1 or not isinstance(usd[0], dict):
        return False
    try:
        return usd[0].get("taxCategory") == _TAX_CATEGORY and Decimal(str(usd[0].get("amount"))) == Decimal(_PRICE)
    except InvalidOperation:
        return False


def verify_webhook(body: bytes, header: str, *, mode: str, store_id: str,
                   public_key: bytes | None = None) -> dict:
    """Verify Waffo's exact signed timestamp/body pair and the intended scope."""
    if mode not in _WEBHOOK_KEYS or not isinstance(header, str) or len(header) > 8192:
        raise ValueError("Invalid Waffo webhook signature")
    fields = {}
    for piece in header.split(","):
        name, _, value = piece.strip().partition("=")
        if name in {"t", "v1"}:
            if name in fields:
                raise ValueError("Ambiguous Waffo webhook signature")
            fields[name] = value.strip()
    stamp = fields.get("t", "")
    if not re.fullmatch(r"[0-9]{13}", stamp) or not fields.get("v1"):
        raise ValueError("Invalid Waffo webhook signature")
    age_ms = int(time.time() * 1000) - int(stamp)
    if not -60_000 <= age_ms <= 45 * 60_000:
        raise ValueError("Stale Waffo webhook signature")
    try:
        signature = base64.b64decode(fields["v1"], validate=True)
        key = serialization.load_pem_public_key(public_key or _WEBHOOK_KEYS[mode])
        if not isinstance(key, rsa.RSAPublicKey):
            raise ValueError("Unexpected Waffo public key type")
        key.verify(signature, stamp.encode("ascii") + b"." + body, padding.PKCS1v15(), hashes.SHA256())
        event = json.loads(body)
    except (ValueError, InvalidSignature) as exc:
        raise ValueError("Invalid Waffo webhook signature or body") from exc
    if (not isinstance(event, dict) or event.get("mode") != mode or event.get("storeId") != store_id
            or not isinstance(event.get("data"), dict)
            or not all(isinstance(event.get(k), str) and event[k] for k in ("eventType", "eventId"))):
        raise ValueError("Unexpected Waffo webhook scope or event")
    return event
