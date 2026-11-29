# ProteinMind PayPal setup

The ProteinMind trial uses PayPal Sandbox on the public site. Sandbox buyers authorize a simulated USD 20 monthly subscription. PayPal does not transfer real funds in this environment. The public callback is `https://proteinmind.cn/api/billing/webhook`.

## AWS configuration

Store `PAYPAL_ENV=sandbox`, `PAYPAL_CLIENT_ID` and `PAYPAL_CLIENT_SECRET` from the same Sandbox business application in `/etc/proteinmind/paypal-sandbox.env` (root, 0600). The setup script records the app fingerprint, environment and callback origin and checks them on later runs.

Run on AWS as root from a checkout containing the setup script. The application virtual environment supplies HTTPX.

```bash
install -d -o root -g root -m 0700 /etc/proteinmind
systemd-run --wait --pipe --collect --quiet \
  --property=EnvironmentFile=/etc/proteinmind/paypal-sandbox.env \
  /srv/proteinmind/.venv/bin/python /srv/proteinmind/src/deploy/aws/setup-paypal.py \
  --output-env /etc/proteinmind/paypal-sandbox-resources.env
```

The command prints the two resource ID assignments after it verifies them with PayPal. Its dedicated mode-0600 output contains `PAYPAL_PLAN_ID`, `PAYPAL_WEBHOOK_ID` and the binding comment. The service unit loads both files. Restart `proteinmind-api` after provisioning. The script checks previously supplied plan and webhook IDs against the authenticated merchant's resources.

## Merchant resources

The service product is **ProteinMind Pro**. Its active **ProteinMind Pro Monthly** plan simulates a USD 20 charge on a repeating monthly billing cycle until cancellation. It has one fixed price, no trial, zero setup fee and zero additional plan tax. Newly created plans suspend after one failed-payment threshold and disable automatic collection of outstanding balances. [PayPal catalog products](https://developer.paypal.com/api/catalog-products/v1/products-create) and [subscription plans](https://developer.paypal.com/api/subscriptions/v1/plans-create).

The dedicated webhook uses `/api/billing/webhook`. It subscribes to sale completion, refund and reversal and to subscription creation, activation, updates, expiry, cancellation, suspension and payment failure. Existing webhooks at this exact URL can gain missing events. An unrelated subscription on the same listener or conflicting product or plan details require merchant review. [PayPal webhook management](https://developer.paypal.com/api/webhooks/v1).

After a timeout or interrupted run, repeat the same command with the same output path. It reconciles remote resources before creation and writes the verified IDs together. The script contacts only the OAuth, product, plan and webhook endpoints. Buyer checkout and cancellation use the application's billing routes.

## Local verification

```bash
python -m pytest -q deploy/aws/tests/test_setup_paypal.py
```

The suite runs against an in-memory PayPal merchant. It exercises pricing and identity mismatches, pagination, webhook repair, file permissions and recovery after each resource creation.
