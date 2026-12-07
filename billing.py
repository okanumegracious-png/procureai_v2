"""ProcureAI AP SaaS billing and sandbox payment integration.

Billing records live in the master database and are keyed by the existing
ProcureAI tenant_id. Bachs checkout is sandbox-only until a separate live
security review and explicit production approval.
"""
from __future__ import annotations

import os
import json
import sqlite3
import uuid
import hashlib
import hmac
import time
import urllib.request
import urllib.error
from decimal import Decimal, InvalidOperation
from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from procureai_store import connect_master

router = APIRouter(prefix="/api/billing", tags=["billing"])
TRIAL_DAYS = 14
BACHS_CHECKOUT_ENABLED = os.getenv("BACHS_CHECKOUT_ENABLED", "false").strip().lower() in {"1", "true", "yes", "on"}

PLANS: dict[str, dict[str, Any]] = {
    "starter": {
        "name": "Starter", "description": "For small teams getting AP under control.",
        "limits": {"invoices_per_month": 100, "users": 3, "client_workspaces": 1},
        "features": ["Purchase-order payable invoice records", "Monthly invoice usage tracking", "Supplier and purchase-order records", "Basic procurement reporting"],
        "prices": {"NGN": {"amount_minor": 2500000, "display": "₦25,000"}, "USD": {"amount_minor": 1900, "display": "$19"}},
    },
    "professional": {
        "name": "Professional", "description": "For growing finance and operations teams.",
        "limits": {"invoices_per_month": 750, "users": 15, "client_workspaces": 1},
        "features": ["Everything in Starter", "Purchase-order approval workflows", "Audit history", "Billing and payment history", "Advanced procurement dashboards"],
        "prices": {"NGN": {"amount_minor": 7500000, "display": "₦75,000"}, "USD": {"amount_minor": 5900, "display": "$59"}},
    },
    "accounting_firm": {
        "name": "Accounting Firm", "description": "For outsourced finance teams managing multiple clients.",
        "limits": {"invoices_per_month": 1500, "users": 10, "client_workspaces": 5},
        "features": ["Central client management", "Isolated client workspaces", "Client-specific policies", "Multi-client reporting"],
        "prices": {"NGN": {"amount_minor": 15000000, "display": "₦150,000"}, "USD": {"amount_minor": 12900, "display": "$129"}},
    },
    "enterprise": {
        "name": "Enterprise", "description": "Custom controls, volume and integrations.",
        "limits": {"invoices_per_month": None, "users": None, "client_workspaces": None},
        "features": ["Custom approval hierarchies", "ERP integrations", "Advanced governance", "Dedicated support"],
        "prices": {"NGN": None, "USD": None},
    },
}


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def init_billing_store() -> None:
    """Create additive, idempotent billing tables in the existing master DB."""
    with connect_master() as db:
        db.executescript("""
        CREATE TABLE IF NOT EXISTS billing_subscriptions (
            id TEXT PRIMARY KEY,
            tenant_id TEXT NOT NULL UNIQUE,
            plan_code TEXT NOT NULL,
            status TEXT NOT NULL,
            currency TEXT NOT NULL DEFAULT 'NGN',
            billing_interval TEXT NOT NULL DEFAULT 'month',
            trial_started_at TEXT,
            trial_ends_at TEXT,
            current_period_start TEXT,
            current_period_end TEXT,
            cancel_at_period_end INTEGER NOT NULL DEFAULT 0,
            provider TEXT NOT NULL DEFAULT 'manual',
            provider_customer_id TEXT,
            provider_subscription_id TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            FOREIGN KEY(tenant_id) REFERENCES procureai_tenants(tenant_id)
        );
        CREATE INDEX IF NOT EXISTS idx_billing_subscriptions_status ON billing_subscriptions(status);
        CREATE TABLE IF NOT EXISTS billing_payments (
            id TEXT PRIMARY KEY,
            tenant_id TEXT NOT NULL,
            subscription_id TEXT,
            provider TEXT NOT NULL DEFAULT 'manual',
            provider_payment_id TEXT,
            amount_minor INTEGER NOT NULL,
            currency TEXT NOT NULL,
            status TEXT NOT NULL,
            description TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            UNIQUE(provider, provider_payment_id)
        );
        CREATE INDEX IF NOT EXISTS idx_billing_payments_tenant ON billing_payments(tenant_id, created_at);
        CREATE TABLE IF NOT EXISTS billing_events (
            provider_event_id TEXT PRIMARY KEY,
            provider TEXT NOT NULL,
            tenant_id TEXT,
            event_type TEXT NOT NULL,
            payload_hash TEXT NOT NULL,
            processed_at TEXT,
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS billing_usage (
            id TEXT PRIMARY KEY,
            tenant_id TEXT NOT NULL,
            period_start TEXT NOT NULL,
            period_end TEXT NOT NULL,
            invoices_processed INTEGER NOT NULL DEFAULT 0,
            updated_at TEXT NOT NULL,
            UNIQUE(tenant_id, period_start)
        );
        CREATE TABLE IF NOT EXISTS billing_products (
            id TEXT PRIMARY KEY,
            plan_code TEXT NOT NULL,
            currency TEXT NOT NULL,
            billing_interval TEXT NOT NULL,
            provider_product_id TEXT NOT NULL UNIQUE,
            amount_minor INTEGER NOT NULL,
            recurring INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL,
            UNIQUE(plan_code,currency,billing_interval)
        );
        CREATE TABLE IF NOT EXISTS billing_checkouts (
            checkout_id TEXT PRIMARY KEY,
            tenant_id TEXT NOT NULL,
            plan_code TEXT NOT NULL,
            currency TEXT NOT NULL,
            billing_interval TEXT NOT NULL,
            product_id TEXT NOT NULL,
            amount_minor INTEGER NOT NULL,
            recurring INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'open',
            checkout_url TEXT,
            created_at TEXT NOT NULL,
            expires_at TEXT
        );
        """)
        db.execute("CREATE INDEX IF NOT EXISTS idx_billing_usage_tenant ON billing_usage(tenant_id, period_start)")


def _tenant_id(request: Request) -> str:
    tenant_id = getattr(request.state, "auth_tenant_id", "")
    if not tenant_id:
        raise HTTPException(status_code=401, detail="Authenticated workspace required")
    return str(tenant_id)


def _currency_for_current_workspace() -> str:
    # The authenticated request middleware has selected this tenant's database.
    try:
        from procureai_store import connect
        with connect() as db:
            row = db.execute("SELECT currency FROM company_profile WHERE id=1").fetchone()
        currency = (row["currency"] if row else "NGN") or "NGN"
        return currency.upper() if currency.upper() in {"NGN", "USD"} else "NGN"
    except Exception:
        return "NGN"


def create_trial_in_transaction(db: sqlite3.Connection, tenant_id: str, currency: str = "NGN",
                                now: datetime | None = None) -> sqlite3.Row:
    """Create the initial Professional trial using the caller's master-DB transaction.

    Called during tenant registration so tenant and subscription commit or roll back
    together. Existing subscriptions are never reset or restarted.
    """
    current = now or _now()
    existing = db.execute("SELECT * FROM billing_subscriptions WHERE tenant_id=?", (tenant_id,)).fetchone()
    if existing:
        return existing
    start, end = _iso(current), _iso(current + timedelta(days=TRIAL_DAYS))
    db.execute("""INSERT INTO billing_subscriptions
        (id,tenant_id,plan_code,status,currency,billing_interval,trial_started_at,trial_ends_at,
         current_period_start,current_period_end,provider,created_at,updated_at)
        VALUES(?,?,?,'trialing',?,'month',?,?,?,?, 'manual',?,?)
        ON CONFLICT(tenant_id) DO NOTHING""",
        (str(uuid.uuid4()), tenant_id, "professional", currency.upper() if currency.upper() in {"NGN", "USD"} else "NGN",
         start, end, start, end, start, start))
    return db.execute("SELECT * FROM billing_subscriptions WHERE tenant_id=?", (tenant_id,)).fetchone()


def _expire_trial_if_needed(db: sqlite3.Connection, tenant_id: str, now: datetime) -> sqlite3.Row:
    row = db.execute("SELECT * FROM billing_subscriptions WHERE tenant_id=?", (tenant_id,)).fetchone()
    if row:
        expiry = row["trial_ends_at"] if row["status"] == "trialing" else (
            row["current_period_end"] if row["status"] == "active" and
            (row["cancel_at_period_end"] or (row["provider"] == "bachs" and not row["provider_subscription_id"])) else None
        )
        if expiry:
            try:
                expired = datetime.fromisoformat(expiry.replace("Z", "+00:00")) <= now
            except (ValueError, TypeError):
                expired = True
            if expired:
                db.execute("UPDATE billing_subscriptions SET status='expired',updated_at=? WHERE tenant_id=?",
                           (_iso(now), tenant_id))
                row = db.execute("SELECT * FROM billing_subscriptions WHERE tenant_id=?", (tenant_id,)).fetchone()
    return row


def _ensure_trial(tenant_id: str, currency: str, now: datetime | None = None) -> sqlite3.Row:
    current = (now or _now()).astimezone(timezone.utc)
    with connect_master() as db:
        create_trial_in_transaction(db, tenant_id, currency, current)
        return _expire_trial_if_needed(db, tenant_id, current)


def _subscription_payload(row: sqlite3.Row) -> dict[str, Any]:
    plan = PLANS.get(row["plan_code"], PLANS["starter"])
    return {
        "id": row["id"], "plan_code": row["plan_code"], "plan_name": plan["name"],
        "status": row["status"], "currency": row["currency"],
        "billing_interval": row["billing_interval"], "trial_started_at": row["trial_started_at"],
        "trial_ends_at": row["trial_ends_at"], "current_period_start": row["current_period_start"],
        "current_period_end": row["current_period_end"], "cancel_at_period_end": bool(row["cancel_at_period_end"]),
        "limits": plan["limits"], "features": plan["features"],
    }


def get_subscription_for_tenant(tenant_id: str, currency: str = "NGN") -> dict[str, Any]:
    row = _ensure_trial(tenant_id, currency)
    return _subscription_payload(row)


def consume_invoice_credit(tenant_id: str, at: datetime | None = None) -> dict[str, Any]:
    """Atomically consume one monthly invoice credit for this tenant."""
    now = (at or _now()).astimezone(timezone.utc)
    # Keep legacy/default workspaces eligible for their one-time initial trial.
    # Evaluate trial expiry against the same instant used for the usage period.
    _ensure_trial(tenant_id, "NGN", now)
    month_start = datetime(now.year, now.month, 1, tzinfo=timezone.utc)
    next_month = datetime(now.year + (now.month == 12), 1 if now.month == 12 else now.month + 1, 1, tzinfo=timezone.utc)
    start, end = _iso(month_start), _iso(next_month)
    with connect_master() as db:
        db.execute("BEGIN IMMEDIATE")
        subscription = db.execute("SELECT * FROM billing_subscriptions WHERE tenant_id=?", (tenant_id,)).fetchone()
        if not subscription:
            raise ValueError("Subscription has not been initialized")
        subscription = _expire_trial_if_needed(db, tenant_id, now)
        if not subscription or subscription["status"] not in {"trialing", "active"}:
            raise ValueError("Subscription is not active. Choose a plan to continue.")
        plan = PLANS.get(subscription["plan_code"], PLANS["starter"])
        limit = plan["limits"]["invoices_per_month"]
        usage = db.execute("SELECT * FROM billing_usage WHERE tenant_id=? AND period_start=?", (tenant_id, start)).fetchone()
        current = int(usage["invoices_processed"]) if usage else 0
        if limit is not None and current >= limit:
            raise ValueError("Monthly invoice allowance exceeded. Upgrade your plan to process more invoices.")
        if usage:
            db.execute("UPDATE billing_usage SET invoices_processed=invoices_processed+1,updated_at=? WHERE id=?",
                       (_iso(now), usage["id"]))
        else:
            db.execute("INSERT INTO billing_usage(id,tenant_id,period_start,period_end,invoices_processed,updated_at) VALUES(?,?,?,?,1,?)",
                       (str(uuid.uuid4()), tenant_id, start, end, _iso(now)))
        updated = db.execute("SELECT invoices_processed FROM billing_usage WHERE tenant_id=? AND period_start=?",
                             (tenant_id, start)).fetchone()
        return {"invoices_processed": int(updated["invoices_processed"]), "invoice_limit": limit,
                "period_start": start, "period_end": end}


def release_invoice_credit(
    tenant_id: str,
    at: datetime | None = None,
    period_start: str | None = None,
) -> None:
    """Compensate the exact monthly reservation if the operational invoice write fails.

    Pass the period_start returned by consume_invoice_credit. This avoids leaking
    a credit when a failed invoice write crosses a UTC month boundary.
    """
    now = (at or _now()).astimezone(timezone.utc)
    start = period_start or _iso(datetime(now.year, now.month, 1, tzinfo=timezone.utc))
    with connect_master() as db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("""UPDATE billing_usage SET invoices_processed=invoices_processed-1,updated_at=?
            WHERE tenant_id=? AND period_start=? AND invoices_processed>0""", (_iso(now), tenant_id, start))


def _bachs_checkout_ready() -> bool:
    api_key = os.getenv("BACHS_API_KEY", "").strip()
    base_url = os.getenv("BACHS_API_URL", "https://sandbox-api.bachs.io").strip().rstrip("/")
    webhook_secret = os.getenv("BACHS_WEBHOOK_SECRET", "").strip()
    return bool(BACHS_CHECKOUT_ENABLED and api_key.startswith("sk_sandbox_")
                and base_url == "https://sandbox-api.bachs.io" and webhook_secret)


def _bachs_config() -> tuple[str, str]:
    api_key = os.getenv("BACHS_API_KEY", "").strip()
    base_url = os.getenv("BACHS_API_URL", "https://sandbox-api.bachs.io").strip().rstrip("/")
    # This first implementation is intentionally sandbox-only. A live key cannot
    # accidentally be sent to the sandbox, or a sandbox key to production.
    if not api_key or not api_key.startswith("sk_sandbox_"):
        raise HTTPException(status_code=503, detail="Add a Bachs sandbox secret key to the server environment before enabling checkout.")
    if base_url != "https://sandbox-api.bachs.io":
        raise HTTPException(status_code=503, detail="Bachs integration is locked to the official sandbox API URL.")
    return api_key, base_url


def _bachs_request(method: str, path: str, payload: dict[str, Any] | None = None,
                   idempotency_key: str | None = None) -> dict[str, Any]:
    api_key, base_url = _bachs_config()
    body = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
    if idempotency_key:
        headers["Idempotency-Key"] = idempotency_key
    req = urllib.request.Request(base_url + path, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=25) as response:
            raw = response.read().decode("utf-8")
        return json.loads(raw) if raw else {}
    except urllib.error.HTTPError as exc:
        try:
            detail = json.loads(exc.read().decode("utf-8", "replace")).get("detail", "")
        except Exception:
            detail = ""
        raise HTTPException(status_code=502, detail=f"Bachs sandbox request failed (HTTP {exc.code}). {str(detail)[:180]}")
    except (urllib.error.URLError, TimeoutError, OSError):
        raise HTTPException(status_code=502, detail="Could not reach the Bachs sandbox. Check server connectivity and try again.")
    except (ValueError, json.JSONDecodeError):
        raise HTTPException(status_code=502, detail="Bachs sandbox returned an unreadable response.")


def _bachs_object(payload: dict[str, Any]) -> dict[str, Any]:
    data = payload.get("data")
    return data if isinstance(data, dict) else payload


def _money_string(amount_minor: int) -> str:
    return f"{(Decimal(int(amount_minor)) / Decimal(100)):.2f}"


def _ensure_bachs_product(plan_code: str, currency: str, interval: str) -> tuple[str, int, bool]:
    plan = PLANS.get(plan_code)
    price = plan.get("prices", {}).get(currency) if plan else None
    if not price:
        raise HTTPException(status_code=400, detail="This plan is not available in the selected currency.")
    amount_minor = int(price["amount_minor"])
    recurring = currency == "USD"
    if currency not in {"NGN", "USD"} or interval != "month":
        raise HTTPException(status_code=422, detail="Only monthly NGN one-off and USD recurring checkout are currently supported.")
    with connect_master() as db:
        row = db.execute("""SELECT provider_product_id,amount_minor,recurring FROM billing_products
            WHERE plan_code=? AND currency=? AND billing_interval=?""", (plan_code,currency,interval)).fetchone()
        if row:
            if int(row["amount_minor"]) != amount_minor or bool(row["recurring"]) != recurring:
                raise HTTPException(status_code=409, detail="The saved Bachs product price differs from the current plan catalogue. Contact ProcureAI before checkout.")
            return row["provider_product_id"], amount_minor, recurring
    product_payload: dict[str, Any] = {
        "name": f"ProcureAI {plan['name']} monthly",
        "description": plan["description"],
        "price": {"price_type": "fixed", "currency": currency, "amount": _money_string(amount_minor)},
        "metadata": {"procureai_plan": plan_code, "billing_currency": currency, "billing_interval": interval},
    }
    if recurring:
        product_payload["billing_cycle"] = {"interval": "month", "frequency": 1}
    response = _bachs_object(_bachs_request(
        "POST", "/v1/products", product_payload,
        idempotency_key=f"procureai-product-{plan_code}-{currency.lower()}-{interval}-v1",
    ))
    product_id = response.get("id") or response.get("product_id")
    if not product_id:
        raise HTTPException(status_code=502, detail="Bachs created no product ID. Check the sandbox request log.")
    with connect_master() as db:
        db.execute("""INSERT OR IGNORE INTO billing_products
            (id,plan_code,currency,billing_interval,provider_product_id,amount_minor,recurring,created_at)
            VALUES(?,?,?,?,?,?,?,?)""",
            (str(uuid.uuid4()),plan_code,currency,interval,product_id,amount_minor,int(recurring),_iso(_now())))
        saved = db.execute("""SELECT provider_product_id,amount_minor,recurring FROM billing_products
            WHERE plan_code=? AND currency=? AND billing_interval=?""", (plan_code,currency,interval)).fetchone()
    return saved["provider_product_id"], int(saved["amount_minor"]), bool(saved["recurring"])


def verify_bachs_signature(raw_body: bytes, signature_v2: str, secret: str,
                            tolerance_seconds: int = 300) -> bool:
    """Verify Bachs X-Bachs-Signature-V2 against the unmodified request bytes."""
    if not signature_v2 or not secret:
        return False
    timestamp = None
    signatures = []
    for part in signature_v2.split(","):
        if "=" not in part:
            continue
        key, value = part.strip().split("=", 1)
        if key == "t":
            timestamp = value
        elif key == "v1":
            signatures.append(value)
    try:
        stamp = int(timestamp or "")
    except ValueError:
        return False
    if abs(time.time() - stamp) > tolerance_seconds or not signatures:
        return False
    message = str(stamp).encode("ascii") + b"." + raw_body
    expected = hmac.new(secret.encode("utf-8"), message, hashlib.sha256).hexdigest()
    return any(hmac.compare_digest(expected, candidate) for candidate in signatures)


def _minor_units(value: Any) -> int | None:
    try:
        amount = Decimal(str(value))
        minor = amount * 100
        if not amount.is_finite() or minor != minor.to_integral_value():
            return None
        return int(minor)
    except (InvalidOperation, TypeError, ValueError):
        return None


def process_bachs_event(event: dict[str, Any]) -> dict[str, Any]:
    """Idempotently apply verified Bachs sandbox events to tenant billing state."""
    event_id = str(event.get("id") or "")
    event_type = str(event.get("type") or "")
    event_created = str(event.get("created_at") or _iso(_now()))
    data = event.get("data") if isinstance(event.get("data"), dict) else {}
    if not event_id or not event_type:
        raise ValueError("Bachs event is missing its ID or type")
    payload_hash = hashlib.sha256(json.dumps(event, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    now = _iso(_now())
    with connect_master() as db:
        db.execute("BEGIN IMMEDIATE")
        inserted = db.execute("""INSERT OR IGNORE INTO billing_events
            (provider_event_id,provider,tenant_id,event_type,payload_hash,created_at)
            VALUES(?,'bachs',NULL,?,?,?)""", (event_id,event_type,payload_hash,now))
        if inserted.rowcount != 1:
            return {"received": True, "duplicate": True}
        if event_type == "collection.succeeded":
            checkout_id = str(data.get("checkout_id") or "")
            checkout = db.execute("SELECT * FROM billing_checkouts WHERE checkout_id=?", (checkout_id,)).fetchone()
            if checkout and not checkout["recurring"] and data.get("status") == "SUCCEEDED":
                amount_minor = _minor_units(data.get("amount"))
                currency = str(data.get("currency") or "").upper()
                cart = data.get("product_cart") if isinstance(data.get("product_cart"), list) else []
                product_ids = {str(item.get("product_id")) for item in cart if isinstance(item, dict)}
                # The signed checkout ID and product ID tie this collection to the
                # server-priced plan. A customer-borne processing fee can make the
                # gross amount larger than the catalogue amount.
                if (amount_minor is not None and amount_minor >= int(checkout["amount_minor"])
                        and currency == checkout["currency"] and checkout["product_id"] in product_ids):
                    period_start = _now()
                    period_end = period_start + timedelta(days=30)
                    db.execute("""UPDATE billing_subscriptions SET plan_code=?,status='active',currency=?,
                        billing_interval=?,provider='bachs',provider_customer_id=?,provider_subscription_id=NULL,
                        current_period_start=?,current_period_end=?,cancel_at_period_end=0,updated_at=?
                        WHERE tenant_id=?""",
                        (checkout["plan_code"],currency,checkout["billing_interval"],
                         (data.get("customer") or {}).get("id") if isinstance(data.get("customer"),dict) else None,
                         _iso(period_start),_iso(period_end),event_created,checkout["tenant_id"]))
                    db.execute("UPDATE billing_checkouts SET status='paid' WHERE checkout_id=?", (checkout_id,))
                    payment_id = str(data.get("charge_id") or event_id)
                    db.execute("""INSERT OR IGNORE INTO billing_payments
                        (id,tenant_id,subscription_id,provider,provider_payment_id,amount_minor,currency,status,description,created_at)
                        VALUES(?,?,NULL,'bachs',?,?,?,'succeeded',?,?)""",
                        (str(uuid.uuid4()),checkout["tenant_id"],payment_id,amount_minor,currency,
                         f"ProcureAI {checkout['plan_code']} monthly plan",event_created))
        elif event_type in {"customer.subscription.created","customer.subscription.updated","customer.subscription.deleted"}:
            metadata = data.get("metadata") if isinstance(data.get("metadata"),dict) else {}
            tenant_id = str(metadata.get("tenant_id") or "")
            plan_code = str(metadata.get("plan_code") or "")
            interval = str(metadata.get("billing_interval") or "month")
            product_id = str(data.get("product_id") or "")
            product = db.execute("SELECT * FROM billing_products WHERE provider_product_id=?", (product_id,)).fetchone()
            currency = str(data.get("currency") or "").upper()
            amount_minor = _minor_units(data.get("amount"))
            if (tenant_id and plan_code in PLANS and product and product["plan_code"] == plan_code
                    and product["currency"] == currency and int(product["amount_minor"]) == amount_minor
                    and product["billing_interval"] == interval):
                current = db.execute("SELECT updated_at FROM billing_subscriptions WHERE tenant_id=?", (tenant_id,)).fetchone()
                if current and (not current["updated_at"] or current["updated_at"] <= event_created):
                    status = "canceled" if event_type == "customer.subscription.deleted" else str(data.get("status") or "active")
                    if status not in {"trialing","active","past_due","unpaid","canceled","paused"}:
                        status = "unpaid"
                    customer = data.get("customer") if isinstance(data.get("customer"),dict) else {}
                    db.execute("""UPDATE billing_subscriptions SET plan_code=?,status=?,currency=?,
                        billing_interval=?,provider='bachs',provider_customer_id=?,provider_subscription_id=?,
                        current_period_start=?,current_period_end=?,cancel_at_period_end=?,updated_at=?
                        WHERE tenant_id=?""",
                        (plan_code,status,str(data.get("currency") or product["currency"]),interval,
                         customer.get("customer_id") or customer.get("id"),data.get("subscription_id"),
                         data.get("current_period_start"),data.get("current_period_end"),
                         int(bool(data.get("cancel_at_period_end"))),event_created,tenant_id))
        elif event_type == "invoice.paid":
            subscription_data = data.get("subscription") if isinstance(data.get("subscription"),dict) else {}
            provider_subscription_id = str(subscription_data.get("subscription_id") or "")
            subscription = db.execute("SELECT tenant_id,updated_at FROM billing_subscriptions WHERE provider_subscription_id=?",
                                      (provider_subscription_id,)).fetchone()
            amount_minor = _minor_units(data.get("amount_paid") or data.get("total"))
            if subscription and data.get("status") == "paid" and amount_minor is not None:
                if not subscription["updated_at"] or subscription["updated_at"] <= event_created:
                    currency = str(data.get("currency") or "USD").upper()
                    db.execute("""UPDATE billing_subscriptions SET status='active',currency=?,
                        current_period_start=?,current_period_end=?,updated_at=? WHERE tenant_id=?""",
                        (currency,data.get("period_start"),data.get("period_end"),event_created,subscription["tenant_id"]))
                    db.execute("""INSERT OR IGNORE INTO billing_payments
                        (id,tenant_id,subscription_id,provider,provider_payment_id,amount_minor,currency,status,description,created_at)
                        VALUES(?,?,?,'bachs',?,?,?,'succeeded',?,?)""",
                        (str(uuid.uuid4()),subscription["tenant_id"],provider_subscription_id,
                         str(data.get("invoice_id") or event_id),amount_minor,currency,
                         "ProcureAI subscription renewal",event_created))
        elif event_type == "invoice.payment_failed":
            subscription_data = data.get("subscription") if isinstance(data.get("subscription"),dict) else {}
            provider_subscription_id = str(subscription_data.get("subscription_id") or "")
            subscription = db.execute("SELECT tenant_id,updated_at FROM billing_subscriptions WHERE provider_subscription_id=?",
                                      (provider_subscription_id,)).fetchone()
            if subscription and (not subscription["updated_at"] or subscription["updated_at"] <= event_created):
                db.execute("UPDATE billing_subscriptions SET status='past_due',updated_at=? WHERE tenant_id=?",
                           (event_created,subscription["tenant_id"]))
        event_metadata = data.get("metadata") if isinstance(data.get("metadata"), dict) else {}
        db.execute("UPDATE billing_events SET processed_at=?,tenant_id=? WHERE provider_event_id=?",
                   (now, str(event_metadata.get("tenant_id") or "") or None, event_id))
    return {"received": True, "duplicate": False}


class CheckoutRequest(BaseModel):
    plan_code: str = Field(pattern=r"^(starter|professional|accounting_firm|enterprise)$")
    currency: str = Field(default="NGN", pattern=r"^(NGN|USD)$")
    interval: str = Field(default="month", pattern=r"^(month|year)$")


@router.get("/plans")
def list_plans():
    return {"plans": [{"code": code, **plan} for code, plan in PLANS.items()],
            "trial_days": TRIAL_DAYS, "checkout_enabled": _bachs_checkout_ready()}


@router.get("/subscription")
def current_subscription(request: Request):
    tenant_id = _tenant_id(request)
    return {"subscription": get_subscription_for_tenant(tenant_id, _currency_for_current_workspace())}


@router.get("/usage")
def current_usage(request: Request):
    tenant_id = _tenant_id(request)
    subscription = get_subscription_for_tenant(tenant_id, _currency_for_current_workspace())
    now = _now()
    start = _iso(datetime(now.year, now.month, 1, tzinfo=timezone.utc))
    with connect_master() as db:
        row = db.execute("SELECT invoices_processed,period_end FROM billing_usage WHERE tenant_id=? AND period_start=?", (tenant_id, start)).fetchone()
    limit = subscription["limits"]["invoices_per_month"]
    used = int(row["invoices_processed"]) if row else 0
    return {"invoices_processed": used, "invoice_limit": limit, "remaining": None if limit is None else max(0, limit-used),
            "period_start": start, "period_end": row["period_end"] if row else None}


@router.get("/history")
def billing_history(request: Request):
    tenant_id = _tenant_id(request)
    with connect_master() as db:
        rows = db.execute("""SELECT id,amount_minor,currency,status,description,provider_payment_id,created_at
            FROM billing_payments WHERE tenant_id=? ORDER BY created_at DESC LIMIT 100""", (tenant_id,)).fetchall()
    return {"payments": [dict(row) for row in rows]}


@router.post("/checkout")
def create_checkout(payload: CheckoutRequest, request: Request):
    tenant_id = _tenant_id(request)
    if not _bachs_checkout_ready():
        raise HTTPException(status_code=503, detail="Bachs sandbox checkout is disabled or incomplete. Configure the sandbox key, webhook secret and enable the sandbox flag.")
    if payload.interval != "month":
        raise HTTPException(status_code=422, detail="Annual checkout is not configured yet. Monthly billing is available while annual prices are confirmed.")
    if payload.plan_code == "enterprise":
        raise HTTPException(status_code=400, detail="Enterprise pricing is arranged directly with ProcureAI.")
    if payload.plan_code == "accounting_firm":
        raise HTTPException(status_code=409, detail="Accounting Firm multi-client workspaces are not available yet.")
    email = str(getattr(request.state, "auth_user", "") or "").strip()
    if "@" not in email:
        raise HTTPException(status_code=400, detail="A valid workspace email is required for Bachs checkout. Sign in with the organisation email address.")
    subscription = get_subscription_for_tenant(tenant_id, _currency_for_current_workspace())
    if subscription["status"] == "active" or (
        subscription["provider_subscription_id"] and subscription["status"] in {"past_due","unpaid","paused"}
    ):
        raise HTTPException(status_code=409, detail="This workspace already has a live Bachs subscription. Resolve or cancel it before starting another plan.")
    cutoff = _iso(_now() - timedelta(minutes=30))
    with connect_master() as db:
        pending = db.execute("""SELECT checkout_id,checkout_url,plan_code,currency,billing_interval,recurring
            FROM billing_checkouts WHERE tenant_id=? AND status='open' AND created_at>=?
            AND (expires_at IS NULL OR expires_at>?) AND checkout_url IS NOT NULL
            ORDER BY created_at DESC LIMIT 1""", (tenant_id,cutoff,_iso(_now()))).fetchone()
    if pending:
        if (pending["plan_code"],pending["currency"],pending["billing_interval"]) != (
            payload.plan_code,payload.currency,payload.interval
        ):
            raise HTTPException(status_code=409, detail="Another plan checkout is already open for this workspace. Finish or let it expire before choosing a different plan.")
        return {"checkout_url": pending["checkout_url"], "checkout_id": pending["checkout_id"],
                "currency": pending["currency"], "billing_interval": pending["billing_interval"],
                "recurring": bool(pending["recurring"]), "provider": "bachs_sandbox"}
    product_id, amount_minor, recurring = _ensure_bachs_product(payload.plan_code, payload.currency, payload.interval)
    checkout_payload: dict[str, Any] = {
        "product_cart": [{"product_id": product_id, "quantity": 1}],
        "customer": {"email": email},
        "billing_currency": payload.currency,
        "metadata": {"tenant_id": tenant_id, "plan_code": payload.plan_code, "billing_interval": payload.interval},
    }
    success_url = os.getenv("BACHS_SUCCESS_URL", "").strip()
    cancel_url = os.getenv("BACHS_CANCEL_URL", "").strip()
    if success_url:
        checkout_payload["success_url"] = success_url
    if cancel_url:
        checkout_payload["cancel_url"] = cancel_url
    checkout = _bachs_object(_bachs_request(
        "POST", "/v1/checkout-sessions", checkout_payload,
        # A stable 30-minute key makes retries safe if Bachs created the session
        # but the response was lost before we persisted its checkout ID.
        idempotency_key=f"procureai-checkout-{tenant_id}-{payload.plan_code}-{payload.currency.lower()}-{int(time.time() // 1800)}",
    ))
    checkout_id = str(checkout.get("checkout_id") or checkout.get("id") or "")
    checkout_url = str(checkout.get("checkout_url") or "")
    if not checkout_id or not checkout_url.startswith("https://checkout.bachs.io/"):
        raise HTTPException(status_code=502, detail="Bachs did not return a valid hosted checkout session URL.")
    with connect_master() as db:
        db.execute("""INSERT INTO billing_checkouts
            (checkout_id,tenant_id,plan_code,currency,billing_interval,product_id,amount_minor,recurring,status,checkout_url,created_at,expires_at)
            VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
            (checkout_id,tenant_id,payload.plan_code,payload.currency,payload.interval,product_id,
             amount_minor,int(recurring),str(checkout.get("status") or "open"),checkout_url,_iso(_now()),checkout.get("expires_at")))
    return {"checkout_url": checkout_url, "checkout_id": checkout_id, "currency": payload.currency,
            "billing_interval": payload.interval, "recurring": recurring, "provider": "bachs_sandbox"}


@router.post("/webhooks/bachs")
async def bachs_webhook(request: Request):
    secret = os.getenv("BACHS_WEBHOOK_SECRET", "").strip()
    if not secret:
        raise HTTPException(status_code=503, detail="Bachs webhook signing secret is not configured.")
    raw_body = await request.body()
    signature = request.headers.get("X-Bachs-Signature-V2", "")
    if not verify_bachs_signature(raw_body, signature, secret):
        raise HTTPException(status_code=400, detail="Invalid Bachs webhook signature.")
    try:
        event = json.loads(raw_body.decode("utf-8"))
        if not isinstance(event, dict):
            raise ValueError("Event must be an object")
        return process_bachs_event(event)
    except (ValueError, UnicodeDecodeError, TypeError) as exc:
        raise HTTPException(status_code=400, detail=f"Invalid Bachs event payload: {str(exc)[:120]}")
    except Exception:
        # A 5xx makes Bachs retry transient database or processing failures.
        raise HTTPException(status_code=500, detail="Bachs event could not be saved. The provider should retry.")


@router.post("/cancel")
def request_cancellation(request: Request):
    tenant_id = _tenant_id(request)
    now = _iso(_now())
    with connect_master() as db:
        row = db.execute("SELECT * FROM billing_subscriptions WHERE tenant_id=?", (tenant_id,)).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="No subscription found")
    if row["status"] == "trialing":
        with connect_master() as db:
            db.execute("UPDATE billing_subscriptions SET status='canceled',cancel_at_period_end=0,updated_at=? WHERE tenant_id=?", (now, tenant_id))
    elif row["status"] == "active" and row["provider"] == "bachs" and row["provider_subscription_id"]:
        response = _bachs_object(_bachs_request("DELETE", f"/v1/subscriptions/{row['provider_subscription_id']}",
            {"cancel_at_period_end": True, "reason": "Customer requested"}))
        with connect_master() as db:
            db.execute("UPDATE billing_subscriptions SET cancel_at_period_end=?,updated_at=? WHERE tenant_id=?",
                       (int(bool(response.get("cancel_at_period_end", True))),now,tenant_id))
    elif row["status"] == "active" and row["provider"] == "bachs" and not row["provider_subscription_id"]:
        # NGN is a one-off payment: stop renewal by marking the paid-through date,
        # but preserve access until the 30-day period expires.
        with connect_master() as db:
            db.execute("UPDATE billing_subscriptions SET cancel_at_period_end=1,updated_at=? WHERE tenant_id=?", (now, tenant_id))
    elif row["status"] == "active":
        with connect_master() as db:
            db.execute("UPDATE billing_subscriptions SET status='canceled',cancel_at_period_end=0,updated_at=? WHERE tenant_id=?", (now, tenant_id))
    else:
        raise HTTPException(status_code=409, detail="This subscription cannot be canceled in its current state")
    return {"success": True, "message": "Cancellation request recorded. Existing records remain available."}
