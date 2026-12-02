# ProcureAI AP SaaS Billing Foundation

## Status

This is the first billing foundation milestone. Subscription records and trial entitlements are stored in the existing ProcureAI master SQLite database and keyed to the existing `procureai_tenants.tenant_id`. The existing per-tenant operational databases remain unchanged.

**Bachs integration is sandbox-only.** Checkout is disabled by default and the adapter rejects live keys and non-sandbox API URLs. No live payment credentials, production checkout, or production deployment is enabled.

## Product and initial plan catalogue

ProcureAI AP is a product under the ProcureAI brand, serving Nigerian and international businesses.

| Plan | NGN/month | USD/month | Invoice allowance | Users | Client workspaces |
|---|---:|---:|---:|---:|---:|
| Starter | ₦25,000 | $19 | 100 | 3 | 1 |
| Professional | ₦75,000 | $59 | 750 | 15 | 1 |
| Accounting Firm | ₦150,000 | $129 | 1,500 | 10 internal | 5 |
| Enterprise | Custom | Custom | Custom | Custom | Custom |

Prices are initial product assumptions and must be confirmed before public sale. Prices are represented as minor currency units in application configuration.

## Trial rules

- A newly registered workspace receives a 14-day Professional trial in the same master-database transaction that creates its tenant and first administrator.
- Trial state is stored in UTC.
- Expired trials transition to `expired` when subscription state is next read.
- A canceled trial is not automatically restarted.
- Existing business data is retained if a subscription expires.
- Existing workspaces without a subscription retain a one-time lazy trial fallback when they first request subscription state; this does not restart an existing or canceled trial.

## Architecture

- `billing.py` owns the plan catalogue, master-database schema, subscription/trial helpers, usage-credit helper and authenticated billing API.
- Billing data lives in the existing master database, not in each tenant's operational database. This lets the platform associate subscription state with the existing tenant registry.
- The request middleware already authenticates browser sessions and selects the tenant database. Billing API handlers use the authenticated `request.state.auth_tenant_id` and master DB for billing records.
- `consume_invoice_credit(tenant_id)` reserves one monthly credit atomically in the master database. The current approved-PO invoice creation endpoint (`POST /api/orders/{order_id}/invoice`) consumes one credit and compensates the reservation if the operational database write fails.
- The repository currently has no supplier invoice upload/OCR intake endpoint. When that dedicated AP ingestion flow is added, it must use the same quota helper at its accepted-processing boundary; the PO invoice record is not an OCR/extraction event.
- `/billing` is the customer billing page. It uses the authenticated billing API and displays plan, trial, usage and payment history.

## API

All endpoints below require the existing ProcureAI browser session. Mutating endpoints also pass through the existing CSRF middleware.

- `GET /api/billing/plans`: public plan catalogue data within the authenticated API surface.
- `GET /api/billing/subscription`: current organisation subscription; creates the 14-day trial if none exists.
- `GET /api/billing/usage`: current calendar-month invoice usage and allowance.
- `GET /api/billing/history`: latest 100 payment records for the authenticated organisation.
- `POST /api/billing/checkout`: creates a Bachs sandbox checkout session when sandbox configuration is enabled; monthly only.
- `POST /api/billing/cancel`: cancels the local trial, requests Bachs period-end cancellation for recurring USD subscriptions, or ends an NGN one-off plan.
- `POST /api/billing/webhooks/bachs`: verifies the signed raw-body webhook, deduplicates the event, and applies supported payment/subscription lifecycle updates.

## Bachs sandbox integration

The current adapter follows the official Bachs API contract and deliberately supports sandbox only.

- API base URL: `https://sandbox-api.bachs.io`.
- API key must begin with `sk_sandbox_`; the adapter rejects `sk_live_` keys and any non-sandbox base URL.
- Products are created lazily and idempotently from the ProcureAI plan catalogue.
- Checkout uses `POST /v1/checkout-sessions`; the browser receives only the hosted `checkout_url`.
- The tenant ID, plan code and interval are sent as signed checkout metadata. The browser never supplies a price.
- Webhooks are received at `POST /api/billing/webhooks/bachs`.
- Signature verification uses `X-Bachs-Signature-V2`, HMAC-SHA256 over `{timestamp}.{raw_body}`, a 300-second tolerance, and every `v1` signature during key rotation.
- Event IDs are persisted for idempotency. The handler grants access from verified payment/subscription events, not the success redirect.
- NGN monthly plans use one-off checkout and expire after 30 days. USD monthly plans use recurring USD card subscriptions. Annual checkout is intentionally disabled until annual plan prices are confirmed.
- Scheduled cancellation is sent to Bachs for recurring subscriptions. NGN one-off plans end at their paid-through date.

Bachs currently documents USD cards as the only recurring subscription rail. NGN card and bank transfer support one-off payments, not recurring subscriptions or card-on-file trials. ProcureAI's 14-day no-card trial therefore remains locally managed; it is not represented as a Bachs card-saving trial.

### Server environment

Set these in Railway Variables (never in source control or browser code):

- `BACHS_CHECKOUT_ENABLED=true`
- `BACHS_API_KEY=sk_sandbox_...`
- `BACHS_API_URL=https://sandbox-api.bachs.io` (optional; this is the default and only accepted value)
- `BACHS_WEBHOOK_SECRET=whsec_...`
- `BACHS_SUCCESS_URL=https://your-public-app/billing` (optional)
- `BACHS_CANCEL_URL=https://your-public-app/billing` (optional)

The sandbox key needs Bachs scopes for product creation, checkout/payment creation and customer checkout. Create the sandbox webhook destination in Bachs Developer Portal → Webhooks and subscribe to:
- `collection.succeeded` (NGN one-off plan payments)
- `customer.subscription.created`
- `customer.subscription.updated`
- `customer.subscription.deleted` (USD recurring lifecycle)
- `invoice.paid` (record successful recurring renewals)
- `invoice.payment_failed` (move a failed renewal into `past_due`)

Set its generated signing secret as `BACHS_WEBHOOK_SECRET`. Register the deployed HTTPS URL `/api/billing/webhooks/bachs`; do not register a localhost or preview URL that cannot receive provider webhooks.

Never store card number or CVV. Never activate paid access from the browser return URL. Keep sandbox and live keys/secrets separate. The adapter must receive a separate security review before any live mode is considered.

## Nigeria and international billing assumptions

- Nigeria: NGN one-time checkout/manual monthly renewal is implemented for sandbox. Do not promise automated NGN recurring until Bachs enables and documents it for the merchant.
- International: USD recurring subscriptions are implemented for sandbox, subject to the merchant account and customer geography being eligible.
- Display and reconcile each currency separately. Do not aggregate NGN and USD without a documented FX rate and reporting timestamp.
- Enterprise contracts may initially be invoiced and activated by an authorised platform administrator after payment is independently confirmed.

## Environment variables

- `BACHS_CHECKOUT_ENABLED=false`: sandbox checkout remains disabled until explicitly enabled.
- The adapter is sandbox-only. Keep the sandbox API key and webhook signing secret in Railway Variables. Never expose them to browser code or commit them to source control.

## Production activation checklist

- Confirm Bachs account approval, supported markets, payment methods, fees and settlement.
- Add sandbox credentials and a registered webhook destination, then run an end-to-end payment test.
- Verify product creation, checkout, signed events, duplicate delivery, failed renewals, cancellation and payment history against the real sandbox.
- Add quota consumption to the future supplier invoice upload/OCR intake route when that workflow is implemented.
- Add plan upgrade/downgrade proration and cancellation semantics.
- Add customer receipts, refund/dispute handling and tax treatment.
- Add tenant-isolation and role-based billing-admin tests.
- Complete security review and sandbox end-to-end QA.
- Only then enable live checkout through managed production secrets.
