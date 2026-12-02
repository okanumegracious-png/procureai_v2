# ProcureAI AP SaaS Billing Foundation

## Status

This is the first billing foundation milestone. Subscription records and trial entitlements are stored in the existing ProcureAI master SQLite database and keyed to the existing `procureai_tenants.tenant_id`. The existing per-tenant operational databases remain unchanged.

**No live Bachs integration is enabled.** Checkout is disabled by default. The checkout route returns a clear unavailable response until a verified provider adapter is implemented. There is no webhook route in this milestone because the exact current Bachs signature and event contract must be verified before accepting payment notifications.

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
- `POST /api/billing/checkout`: disabled by default; does not create a payment.
- `POST /api/billing/cancel`: records a trial cancellation or schedules active subscription cancellation at period end.

## Bachs boundary

`BACHS_CHECKOUT_ENABLED` defaults to `false`. Setting it to true does not enable checkout by itself: the endpoint deliberately returns HTTP 501 until a verified adapter is implemented. Do not set this flag in production during this milestone.

Before implementing the adapter, verify from current official Bachs docs and the merchant account:
1. Exact checkout/session creation API and SDK version.
2. NGN recurring subscription availability for the merchant account.
3. USD recurring subscription and trial support.
4. Exact webhook event names, signature header, signature algorithm, raw-body requirements and retry behaviour.
5. Refund/dispute events and reconciliation API.
6. Settlement currency, fees and supported customer countries.

Do not invent endpoint names, event names or signature schemes. Never store card number or CVV. Do not activate paid entitlements from browser redirects. A future webhook handler must verify signatures over the raw body, be idempotent, validate provider object/customer/amount/currency against the expected tenant subscription, and durably record the event before acknowledging it.

## Nigeria and international billing assumptions

- Nigeria: NGN one-time checkout/manual renewal can be supported once the adapter is verified. Do not promise automated NGN recurring until Bachs enables and documents it for the merchant.
- International: USD recurring subscriptions may be implemented if the merchant account and customer geography are eligible.
- Display and reconcile each currency separately. Do not aggregate NGN and USD without a documented FX rate and reporting timestamp.
- Enterprise contracts may initially be invoiced and activated by an authorised platform administrator after payment is independently confirmed.

## Environment variables

- `BACHS_CHECKOUT_ENABLED=false`: provider checkout remains disabled. No live credentials are read by this milestone.
- Future adapter variables should use server-side secret storage only, e.g. a sandbox secret key and a separate sandbox webhook secret. Never expose them to browser code or commit them to source control.

## Production activation checklist

- Confirm Bachs account approval, supported markets, payment methods, fees and settlement.
- Implement and test exact sandbox checkout and webhook contracts.
- Add event idempotency, retries, reconciliation and audit logs.
- Integrate quota consumption with every invoice ingestion/processing path.
- Integrate trial creation at organisation registration, not first billing-page visit.
- Add plan upgrade/downgrade proration and cancellation semantics.
- Add customer receipts, refund/dispute handling and tax treatment.
- Add tenant-isolation and role-based billing-admin tests.
- Complete security review and sandbox end-to-end QA.
- Only then enable live checkout through managed production secrets.
