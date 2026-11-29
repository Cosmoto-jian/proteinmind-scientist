# ProteinMind Waffo Pancake

ProteinMind Pro 的基础月费为 USD 20，续费周期为月，取消后保留已付账期。公开结账页要求用户确认计费与退款条款后才能创建结账会话。

## 核验商户

目标店铺是 `STO_1VfbKI7y8Upjjrzv04I58u`。在 Waffo 后台核对该店铺的经营者、客服邮箱、网站、退款政策和 KYB 状态。使用 API 与开发区域的 Merchant ID 和与所需环境一致的 RSA 私钥。测试密钥和正式密钥分别保存，服务仅加载当前环境。凭据通过安全通道传输并以 root 所有、0600 保存。正式启用前需确认后台生产状态已通过。[Waffo 生产审核](https://docs.waffo.ai/settings/business-details.md)

应用从 `/etc/proteinmind/waffo.env` 读取 `WAFFO_MODE`、`WAFFO_MERCHANT_ID`、`WAFFO_PRIVATE_KEY`、`WAFFO_PRODUCT_ID`。私钥使用单行 Base64 或包含字面 `\n` 的 PEM。配置 `WAFFO_ENABLE_CHECKOUT=1` 会开放新订阅。初次配置时保持该值为 0，测试环境另设 `WAFFO_TEST_USER_ID`，使用已验证的独立账号。

可先把对应环境的凭据保存在 root 的 `/etc/proteinmind/waffo-test.env` 或 `/etc/proteinmind/waffo-prod.env`，再从 AWS 执行以下核对。按需使用 `--provision` 创建缺少的专用产品和 webhook。它会复用匹配的配置，并拒绝已有价格、周期、作用域或事件不匹配的资源。

```sh
sudo systemd-run --wait --pipe --collect --quiet \
  --property=EnvironmentFile=/etc/proteinmind/waffo-test.env \
  /usr/bin/env PYTHONPATH=/srv/proteinmind/src /srv/proteinmind/.venv/bin/python \
  /srv/proteinmind/src/deploy/aws/setup-waffo.py --mode test --provision
```

测试回调路径为 `/api/billing/waffo/webhook/test`，正式为 `/api/billing/waffo/webhook/prod`。服务进程仅处理匹配环境的回调。测试店铺应先实际验证第一次付款、续费状态、取消和退款授权。确认店铺正式审核通过后，在正式配置下用同样流程核对产品和 webhook。收到正式验证结果后，再使用正式资源 ID 与 `WAFFO_ENABLE_CHECKOUT=1` 启动服务。测试支付与正式权限按环境隔离。[Waffo Webhook 说明](https://docs.waffo.ai/api-reference/webhooks)

## 公网校验

- [服务条款](https://proteinmind.cn/terms/) 和 [隐私政策](https://proteinmind.cn/privacy/) 可在未登录状态打开。
- [支持中心](https://proteinmind.cn/support/) 的请求进入管理员申请队列。Waffo 后台和收据使用同一公开支持邮箱。
- 在会员页核对登录、条款确认、托管结账、验签回调和权限。通过回跳网址传入的参数不能开通会员。
- 如需暂停新订阅，设 `WAFFO_ENABLE_CHECKOUT=0` 并重启 `proteinmind-api`，已配置的回调与取消入口仍可处理。
