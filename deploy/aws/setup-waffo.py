"""Verify or provision the approved US$20 Pancake plan and webhook."""
from __future__ import annotations

import argparse
import asyncio
import os
import re
from pathlib import Path

from app.waffo import EVENTS, STORE
from app.waffo_client import WaffoClient, WaffoError

ORIGIN = "https://proteinmind.cn"
PLAN_NAME = "ProteinMind Pro"


async def setup(mode, product_id, write):
    raw_key = os.getenv("WAFFO_PRIVATE_KEY", "")
    if not raw_key and os.getenv("WAFFO_PRIVATE_KEY_FILE"):
        raw_key = Path(os.environ["WAFFO_PRIVATE_KEY_FILE"]).read_text()
    client = WaffoClient(os.environ["WAFFO_MERCHANT_ID"], raw_key, STORE, mode=mode)
    store = await client.get_store()
    if store.get("status") != "active" or (mode == "prod" and store.get("prodEnabled") is not True):
        raise ValueError("Store is not active for the requested environment")

    if not product_id:
        candidates = [p for p in await client.list_products() if p.get("name") == PLAN_NAME]
        if len(candidates) > 1:
            raise ValueError("More than one ProteinMind Pro product. Configure the intended WAFFO_PRODUCT_ID.")
        if candidates:
            product_id = candidates[0]["id"]
        elif write:
            product = await client.create_subscription_product(
                name=PLAN_NAME, description="US$20 monthly access to ProteinMind Pro research models.",
                idempotency_key=f"proteinmind-pro-monthly-{mode}-v1",
            )
            product_id = product["id"]
        else:
            raise ValueError("No ProteinMind Pro product found")
    await client.verify_product(product_id)

    callback = f"{ORIGIN}/api/billing/waffo/webhook/{mode}"
    webhooks = [h for h in await client.list_webhooks() if h.get("url") == callback]
    if not webhooks and write:
        await client.register_webhook(url=callback, events=sorted(EVENTS),
                                      idempotency_key=f"proteinmind-pro-webhook-{mode}-v1")
        webhooks = [h for h in await client.list_webhooks() if h.get("url") == callback]
    if (len(webhooks) != 1 or webhooks[0].get("channel") != "http"
            or webhooks[0].get("testMode") is not (mode == "test")
            or set(webhooks[0].get("events", [])) != EVENTS):
        raise ValueError("Configure the documented Waffo webhook events and environment for this URL")
    hook = webhooks[0].get("id", "")
    if not re.fullmatch(r"WBH_[A-Za-z0-9]{22}|[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", hook):
        raise ValueError("Waffo did not confirm the registered webhook")
    print(f"Verified {mode} monthly US$20 product and webhook.")
    print("WAFFO_PRODUCT_ID=" + product_id)
    print("Webhook ID " + hook)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", required=True, choices=("test","prod"))
    parser.add_argument("--product", default=os.getenv("WAFFO_PRODUCT_ID", ""))
    parser.add_argument("--provision", action="store_true", help="Create a missing dedicated product and webhook")
    args = parser.parse_args()
    try:
        asyncio.run(setup(args.mode, args.product, args.provision))
    except WaffoError as exc:
        parser.exit(1, f"Waffo verification failed ({exc.status}). {exc}\n")
    except KeyError:
        parser.exit(1, "Waffo merchant ID or provider resource missing.\n")
    except (ValueError, OSError) as exc:
        parser.exit(1, f"Verification failed. {exc}\n")


if __name__ == "__main__":
    main()
