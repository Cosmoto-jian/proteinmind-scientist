"""Provision the merchant's ProteinMind subscription plan and webhook."""
import argparse
from contextlib import contextmanager
from decimal import Decimal, InvalidOperation
import fcntl
import hashlib
import os
from pathlib import Path
import re
import stat
import sys
import tempfile
import uuid

import httpx


class SetupError(RuntimeError):
    pass


SANDBOX_API = "https://api-m.sandbox.paypal.com"
LIVE_ORIGIN = "https://proteinmind.cn"
PRODUCTS = "/v1/catalogs/products"
PLANS = "/v1/billing/plans"
HOOKS = "/v1/notifications/webhooks"
PRODUCT_NAME = "ProteinMind Pro"
PLAN_NAME = "ProteinMind Pro Monthly"
EVENTS = sorted(
    ["PAYMENT.SALE." + suffix for suffix in ("COMPLETED", "REFUNDED", "REVERSED")]
    + ["BILLING.SUBSCRIPTION." + suffix for suffix in
       ("CREATED", "ACTIVATED", "UPDATED", "EXPIRED", "CANCELLED", "SUSPENDED", "PAYMENT.FAILED")]
)
ID_PATTERNS = {"product": r"PROD-[A-Z0-9]{17}", "plan": r"P-[A-Z0-9]{24}", "webhook": r"[A-Z0-9]{1,64}"}


def check(condition, message):
    if not condition:
        raise SetupError(message)


def resource_id(value, kind):
    check(isinstance(value, str) and re.fullmatch(ID_PATTERNS[kind], value),
          f"Invalid {kind} resource ID")
    return value


def api_json(response):
    if not response.is_success:
        try:
            body = response.json()
        except ValueError:
            body = {}
        issues = []
        for entry in body.get("details", []) if isinstance(body, dict) else []:
            if not isinstance(entry, dict):
                continue
            issue, field = entry.get("issue", ""), entry.get("field", "")
            if re.fullmatch(r"[A-Z0-9_]{1,80}", issue):
                issues.append(issue + (" " + field if re.fullmatch(r"/?[a-zA-Z0-9_/.-]{1,100}", field) else ""))
        suffix = " " + ", ".join(issues) if issues else ""
        raise SetupError(f"PayPal {response.request.method} {response.request.url.path} returned HTTP {response.status_code}{suffix}")
    return response.json() if response.content else {}


class PayPal:
    def __init__(self, client, mode, client_id, secret):
        self.client = client
        self.binding = mode + "-" + hashlib.sha256(client_id.encode()).hexdigest()
        auth = api_json(client.post("/v1/oauth2/token", auth=(client_id, secret),
                                    data={"grant_type": "client_credentials"}))
        check(auth.get("token_type", "").lower() == "bearer" and auth.get("access_token"),
              "PayPal did not issue an access token")
        self.client.headers["Authorization"] = "Bearer " + auth["access_token"]

    def get(self, path, **params):
        return api_json(self.client.get(path, params=params))

    def create(self, path, payload, key):
        request_id = uuid.uuid5(uuid.NAMESPACE_URL, self.binding + ":" + key)
        return api_json(self.client.post(path, json=payload, headers={
            "PayPal-Request-Id": str(request_id), "Prefer": "return=representation"}))

    def entries(self, path, field, **filters):
        page = 1
        while True:
            data = self.get(path, page=page, page_size=20, total_required="true", **filters)
            yield from data[field]
            if page >= data["total_pages"]:
                return
            page += 1


def exact_money(money, amount):
    return money.get("currency_code") == "USD" and Decimal(money["value"]) == amount


def check_plan(plan, product_id):
    cycles = plan.get("billing_cycles", [])
    check(plan.get("product_id") == product_id and plan.get("name") == PLAN_NAME
          and plan.get("status") == "ACTIVE" and len(cycles) == 1,
          "Configured plan does not match the dedicated active monthly plan")
    cycle = cycles[0]
    scheme = cycle.get("pricing_scheme", {})
    prefs = plan["payment_preferences"]
    check(cycle.get("tenure_type") == "REGULAR" and cycle.get("total_cycles") == 0
          and cycle.get("sequence") == 1 and cycle["frequency"]["interval_unit"] == "MONTH"
          and cycle["frequency"].get("interval_count", 1) == 1
          and not (scheme.get("tiers") or scheme.get("pricing_model") or plan.get("quantity_supported"))
          and exact_money(scheme.get("fixed_price", {}), 20)
          and ("setup_fee" not in prefs or exact_money(prefs["setup_fee"], 0))
          and Decimal(plan.get("taxes", {}).get("percentage", "0")) == 0,
          "Plan price, fees, tax, quantity or renewal terms do not match USD 20 monthly")


def plan_body(product_id):
    return {"product_id": product_id, "name": PLAN_NAME, "status": "ACTIVE",
            "description": "ProteinMind Pro, USD 20 per month. Renews monthly until cancelled.",
            "billing_cycles": [{"frequency": {"interval_unit": "MONTH", "interval_count": 1},
                                "tenure_type": "REGULAR", "sequence": 1, "total_cycles": 0,
                                "pricing_scheme": {"fixed_price": {"value": "20.00", "currency_code": "USD"}}}],
            "quantity_supported": False,
            "payment_preferences": {"auto_bill_outstanding": False, "payment_failure_threshold": 1}}


def one_match(rows, field, value, kind):
    matches = [resource_id(row["id"], kind) for row in rows if row.get(field) == value]
    check(len(matches) <= 1, f"Multiple matching {kind} resources require merchant review")
    return matches[0] if matches else None


def provision(api, origin, pins):
    url = origin + "/api/billing/webhook"
    # Verify all existing pins and candidates before creating merchant resources.
    webhook_id = one_match(api.get(HOOKS)["webhooks"], "url", url, "webhook")
    if pins.get("PAYPAL_WEBHOOK_ID"):
        check(webhook_id == pins["PAYPAL_WEBHOOK_ID"], "Configured webhook does not match this app and URL")
    def hook_events(hook_id):
        hook = api.get(f"{HOOKS}/{hook_id}")
        check(hook["id"] == hook_id and hook.get("url") == url, "Configured webhook URL is incorrect")
        names = {x["name"] for x in hook["event_types"]}
        check(names <= set(EVENTS), "Dedicated webhook has unrelated subscriptions")
        return names

    existing_events = hook_events(webhook_id) if webhook_id else set()
    product_id = one_match(api.entries(PRODUCTS, "products"), "name", PRODUCT_NAME, "product")
    pinned_plan = pins.get("PAYPAL_PLAN_ID")
    if pinned_plan:
        pinned_plan = resource_id(pinned_plan, "plan")
        check(product_id is not None, "Configured plan has no dedicated product in this merchant account")
        check_plan(api.get(f"{PLANS}/{pinned_plan}"), product_id)

    product_fields = {"name": PRODUCT_NAME, "type": "SERVICE", "home_url": origin}
    if not product_id:
        product_id = resource_id(api.create(PRODUCTS, product_fields, "product")["id"], "product")
    product = api.get(f"{PRODUCTS}/{product_id}")
    check(product["id"] == product_id and product.get("name") == PRODUCT_NAME
          and product.get("type") == "SERVICE" and product.get("home_url", "").rstrip("/") == origin,
          "Existing product has a different identity or home URL")
    plan_id = one_match(api.entries(PLANS, "plans", product_id=product_id), "name", PLAN_NAME, "plan")
    if pinned_plan:
        check(plan_id == pinned_plan, "Configured plan does not match the dedicated product")
    if not plan_id:
        plan_id = resource_id(api.create(PLANS, plan_body(product_id), "plan:" + product_id)["id"], "plan")
    plan = api.get(f"{PLANS}/{plan_id}")
    check(plan["id"] == plan_id, "PayPal returned an unexpected plan ID")
    check_plan(plan, product_id)
    event_types = [{"name": n} for n in EVENTS]
    if not webhook_id:
        webhook_id = resource_id(api.create(HOOKS, {"url": url, "event_types": event_types},
                                            "webhook:" + url)["id"], "webhook")
    elif existing_events != set(EVENTS):
        api_json(api.client.patch(f"{HOOKS}/{webhook_id}", json=[
            {"op": "replace", "path": "/event_types", "value": event_types}
        ]))
    check(hook_events(webhook_id) == set(EVENTS), "PayPal did not confirm all required webhook events")
    return {"PAYPAL_PLAN_ID": plan_id, "PAYPAL_WEBHOOK_ID": webhook_id}


def read_pins(path, binding):
    if not path.exists():
        return {}
    info = path.lstat()
    check(stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid() and info.st_mode & 0o077 == 0,
          "Resource env file must be a private, owned regular file")
    lines = path.read_text().splitlines()
    check(lines and lines[0] == "# paypal-app " + binding,
          "Resource env file belongs to a different app or environment")
    values = {}
    for line in lines[1:]:
        name, sep, value = line.partition("=")
        check(sep and name in {"PAYPAL_PLAN_ID", "PAYPAL_WEBHOOK_ID"} and name not in values,
              "Unexpected data in dedicated resource env file")
        values[name] = resource_id(value, "plan" if name == "PAYPAL_PLAN_ID" else "webhook")
    return values


def save(path, binding, values):
    fd, tmp = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, "w") as stream:
            stream.write("# paypal-app " + binding + "\n")
            for k, v in values.items():
                stream.write(f"{k}={v}\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp, path)
        directory = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        Path(tmp).unlink(missing_ok=True)


@contextmanager
def locked_output(path):
    parent = path.parent.stat()
    check(parent.st_uid == os.geteuid() and not parent.st_mode & 0o022,
          "Use a private, owned directory for the dedicated resource env file")
    with os.fdopen(os.open(str(path) + ".lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600), "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def setup(env, output, transport=None):
    mode = env.get("PAYPAL_ENV", "")
    check(mode == "sandbox", "ProteinMind trial uses PAYPAL_ENV=sandbox")
    origin = env.get("PROTEINMIND_PUBLIC_ORIGIN", LIVE_ORIGIN).rstrip("/")
    check(re.fullmatch(r"https://[a-z0-9.-]+", origin), "Set the public HTTPS webhook origin")
    client_id, secret = env.get("PAYPAL_CLIENT_ID", ""), env.get("PAYPAL_CLIENT_SECRET", "")
    check(client_id and secret, "Set both PayPal application credentials")
    with locked_output(output):
        with httpx.Client(base_url=SANDBOX_API, timeout=30, follow_redirects=False,
                          trust_env=False, transport=transport) as client:
            api = PayPal(client, mode, client_id, secret)
            binding = api.binding + " " + origin
            pins = read_pins(output, binding)
            for k, kind in (("PAYPAL_PLAN_ID", "plan"), ("PAYPAL_WEBHOOK_ID", "webhook")):
                if env.get(k):
                    check(k not in pins or pins[k] == env[k], "Environment disagrees with saved resource IDs")
                    pins[k] = resource_id(env[k], kind)
            if not output.exists():
                save(output, binding, {})
            values = provision(api, origin, pins)
            save(output, binding, values)
            return values


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-env", type=Path, required=True,
                        help="Dedicated private resource env file inside an existing root-owned directory")
    args = parser.parse_args()
    try:
        check(os.geteuid() == 0, "Run as root on the merchant host")
        values = setup(os.environ, args.output_env)
    except SetupError as error:
        sys.exit(str(error))
    except (ValueError, TypeError, KeyError, AttributeError, InvalidOperation, OSError, httpx.HTTPError):
        sys.exit("PayPal provisioning could not be verified. Check connectivity, file permissions and resource settings, then rerun.")
    for k, v in values.items():
        print(f"{k}={v}")


if __name__ == "__main__":
    main()
