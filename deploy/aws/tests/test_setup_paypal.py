import base64
import json
import runpy
from pathlib import Path
from urllib.parse import parse_qs

import httpx
import pytest

S = runpy.run_path(str(Path(__file__).resolve().parents[1] / "setup-paypal.py"))
PRODUCTS, PLANS, HOOKS = (S[k] for k in ("PRODUCTS", "PLANS", "HOOKS"))
PLAN_ID, HOOK_ID = "P-" + "A" * 24, "7S12345678901059A"
ENV = {"PAYPAL_ENV": "sandbox", "PAYPAL_CLIENT_ID": "mock-app", "PAYPAL_CLIENT_SECRET": "mock-secret"}


class Merchant:
    def __init__(self):
        self.rows = {p: {} for p in (PRODUCTS, PLANS, HOOKS)}
        self.mutations = []
        self.drop = None

    def handle(self, req):
        path = req.url.path
        assert req.url.host == "api-m.sandbox.paypal.com"
        if path == "/v1/oauth2/token":
            assert req.headers["authorization"].startswith("Basic ")
            assert base64.b64decode(req.headers["authorization"][6:]).decode().endswith(":mock-secret")
            return httpx.Response(200, json={"token_type": "Bearer", "access_token": "mock-access"})
        assert req.headers["authorization"] == "Bearer mock-access"
        resource = next(p for p in self.rows if path == p or path.startswith(p + "/"))
        rows = self.rows[resource]
        key = path[len(resource):].lstrip("/")
        if req.method == "GET":
            if key:
                return httpx.Response(200 if key in rows else 404, json=rows.get(key, {}))
            data = list(rows.values())
            if resource == HOOKS:
                return httpx.Response(200, json={"webhooks": data})
            params = parse_qs(req.url.query.decode())
            if resource == PLANS:
                data = [p for p in data if p["product_id"] == params["product_id"][0]]
            page = int(params["page"][0])
            return httpx.Response(200, json={resource.split("/")[-1]: data[(page-1)*20:page*20],
                                              "total_pages": (len(data)+19)//20})
        body = json.loads(req.content)
        if req.method == "PATCH":
            assert resource == HOOKS and key == HOOK_ID and body[0]["op"] == "replace"
            rows[key]["event_types"] = body[0]["value"]
            self.mutations.append(("PATCH", key))
            return httpx.Response(200, json=rows[key])
        assert req.method == "POST" and not key
        self.mutations.append((resource, req.headers["PayPal-Request-Id"]))
        if resource == PRODUCTS:
            assert "id" not in body  # PayPal assigns IDs with the PROD- prefix.
        new_id = {PRODUCTS: "PROD-" + "B"*17, PLANS: PLAN_ID, HOOKS: HOOK_ID}[resource]
        assert new_id not in rows
        rows[new_id] = {**body, "id": new_id}
        if self.drop == resource:
            self.drop = None
            raise httpx.ReadTimeout("lost reply")
        return httpx.Response(201, json=rows[new_id])

    def run(self, path, env=ENV):
        return S["setup"](env, path, httpx.MockTransport(self.handle))


@pytest.mark.parametrize("drop", [PRODUCTS, PLANS, HOOKS])
def test_reconcile_remote_commit_after_process_interruption(tmp_path, drop):
    merchant = Merchant()
    path = tmp_path / "paypal.env"
    merchant.drop = drop
    with pytest.raises(httpx.ReadTimeout):
        merchant.run(path)
    assert merchant.run(path) == {"PAYPAL_PLAN_ID": PLAN_ID, "PAYPAL_WEBHOOK_ID": HOOK_ID}
    assert merchant.run(path)["PAYPAL_PLAN_ID"] == PLAN_ID
    assert [p for p, _ in merchant.mutations] == [PRODUCTS, PLANS, HOOKS]
    assert path.stat().st_mode & 0o777 == 0o600
    assert "mock-" not in path.read_text()
    names = {e["name"] for e in merchant.rows[HOOKS][HOOK_ID]["event_types"]}
    assert names == set(S["EVENTS"]) and len(names) == 10


def test_deterministic_ids_and_app_environment_binding(tmp_path):
    first, other = Merchant(), Merchant()
    path = tmp_path / "resource.env"
    first.run(path)
    other.run(tmp_path / "repeat.env")
    assert first.mutations == other.mutations and first.rows == other.rows
    for env in ({**ENV, "PAYPAL_CLIENT_ID": "different"}, {**ENV, "PAYPAL_ENV": "sandbox",
                "PROTEINMIND_PUBLIC_ORIGIN": "https://sandbox.example.com"},
                {**ENV, "PAYPAL_PLAN_ID": "P-" + "Z"*24}):
        with pytest.raises(S["SetupError"]):
            first.run(path, env)
    assert len(first.mutations) == 3


@pytest.mark.parametrize("field", ["price", "currency", "setup", "trial", "limited", "frequency",
                                    "quantity", "tax", "inactive", "tiered"])
def test_reject_nonmatching_price_or_terms_even_with_pinned_plan(tmp_path, field):
    merchant = Merchant()
    path = tmp_path / "state"
    merchant.run(path)
    plan = merchant.rows[PLANS][PLAN_ID]
    c = plan["billing_cycles"][0]
    changes = {"price": (c["pricing_scheme"]["fixed_price"], "value", "21"),
               "currency": (c["pricing_scheme"]["fixed_price"], "currency_code", "EUR"),
               "setup": (plan["payment_preferences"], "setup_fee", {"value":"1", "currency_code":"USD"}),
               "trial": (c, "tenure_type", "TRIAL"), "limited": (c, "total_cycles", 1),
               "frequency": (c["frequency"], "interval_count", 2), "quantity": (plan, "quantity_supported", True),
               "tax": (plan, "taxes", {"percentage":"20"}), "inactive": (plan, "status", "INACTIVE"),
               "tiered": (c["pricing_scheme"], "pricing_model", "VOLUME")}
    obj, key, value = changes[field]
    obj[key] = value
    with pytest.raises(S["SetupError"]):
        merchant.run(path)
    assert len(merchant.mutations) == 3


def test_dedicated_hook_repairs_missing_events_preserves_other_hooks(tmp_path):
    merchant = Merchant()
    merchant.rows[HOOKS]["RANDOM123"] = {"id": "RANDOM123", "url": "https://elsewhere.example/hook",
                                          "event_types": [{"name": "*"}]}
    path = tmp_path / "state"
    merchant.run(path)
    merchant.rows[HOOKS][HOOK_ID]["event_types"].pop()
    merchant.run(path)
    assert [op for op, _ in merchant.mutations] == [PRODUCTS, PLANS, HOOKS, "PATCH"]
    assert merchant.rows[HOOKS]["RANDOM123"]["event_types"] == [{"name": "*"}]
    merchant.rows[HOOKS][HOOK_ID]["event_types"].append({"name": "*"})
    with pytest.raises(S["SetupError"]):
        merchant.run(path)
    assert len(merchant.mutations) == 4


def test_pagination_finds_dedicated_product_and_plan(tmp_path):
    merchant = Merchant()
    for i in range(20):
        merchant.rows[PRODUCTS][str(i)] = {"id": str(i), "name": "Unrelated"}
    merchant.run(tmp_path / "first")
    product_id = merchant.rows[PLANS][PLAN_ID]["product_id"]
    plan = merchant.rows[PLANS].pop(PLAN_ID)
    for i in range(20):
        merchant.rows[PLANS][str(i)] = {"id": str(i), "product_id": product_id, "name": "Unrelated"}
    merchant.rows[PLANS][PLAN_ID] = plan
    merchant.run(tmp_path / "second")
    assert len(merchant.mutations) == 3


def test_bad_pin_or_existing_product_fails_before_mutation(tmp_path):
    merchant = Merchant()
    path = tmp_path / "first"
    for env in ({**ENV, "PAYPAL_PLAN_ID": PLAN_ID}, {**ENV, "PAYPAL_WEBHOOK_ID": HOOK_ID}):
        with pytest.raises(S["SetupError"]):
            merchant.run(path, env)
    assert not merchant.mutations
    pid = "PROD-" + "A"*17
    merchant.rows[PRODUCTS][pid] = {"id":pid, "name":S["PRODUCT_NAME"], "type":"PHYSICAL"}
    with pytest.raises(S["SetupError"]):
        merchant.run(path)
    assert not merchant.mutations


def test_trial_provisioning_rejects_live_merchant(tmp_path):
    merchant = Merchant()
    with pytest.raises(S["SetupError"], match="sandbox"):
        merchant.run(tmp_path / "resource.env", {**ENV, "PAYPAL_ENV": "live"})
    assert merchant.mutations == []
