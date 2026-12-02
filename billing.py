"""ProcureAI AP SaaS billing foundation.

Billing records live in the master database and are keyed by the existing
ProcureAI tenant_id. Provider checkout remains disabled until a verified
Bachs adapter is configured.
"""
from __future__ import annotations

import os
import sqlite3
import uuid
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
        "features": ["Invoice extraction", "Three-way matching", "CSV and PDF exports", "Basic exception reporting"],
        "prices": {"NGN": {"amount_minor": 2500000, "display": "₦25,000"}, "USD": {"amount_minor": 1900, "display": "$19"}},
    },
    "professional": {
        "name": "Professional", "description": "For growing finance and operations teams.",
        "limits": {"invoices_per_month": 750, "users": 15, "client_workspaces": 1},
        "features": ["Everything in Starter", "Approval workflows", "Full audit history", "Payment preparation", "Advanced dashboards"],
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
    if row and row["status"] == "trialing":
        try:
            expired = not row["trial_ends_at"] or datetime.fromisoformat(row["trial_ends_at"].replace("Z", "+00:00")) <= now
        except (ValueError, TypeError):
            expired = True
        if expired:
            db.execute("UPDATE billing_subscriptions SET status='expired',updated_at=? WHERE tenant_id=?",
                       (_iso(now), tenant_id))
            row = db.execute("SELECT * FROM billing_subscriptions WHERE tenant_id=?", (tenant_id,)).fetchone()
    return row


def _ensure_trial(tenant_id: str, currency: str) -> sqlite3.Row:
    now = _now()
    with connect_master() as db:
        row = create_trial_in_transaction(db, tenant_id, currency, now)
        return _expire_trial_if_needed(db, tenant_id, now)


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
    # Keep legacy/default workspaces eligible for their one-time initial trial.
    # Newly registered workspaces already have this row from registration.
    _ensure_trial(tenant_id, "NGN")
    now = (at or _now()).astimezone(timezone.utc)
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


def release_invoice_credit(tenant_id: str, at: datetime | None = None) -> None:
    """Compensate a reserved credit if the operational invoice write fails."""
    now = (at or _now()).astimezone(timezone.utc)
    start = _iso(datetime(now.year, now.month, 1, tzinfo=timezone.utc))
    with connect_master() as db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("""UPDATE billing_usage SET invoices_processed=invoices_processed-1,updated_at=?
            WHERE tenant_id=? AND period_start=? AND invoices_processed>0""", (_iso(now), tenant_id, start))


class CheckoutRequest(BaseModel):
    plan_code: str = Field(pattern=r"^(starter|professional|accounting_firm|enterprise)$")
    currency: str = Field(default="NGN", pattern=r"^(NGN|USD)$")
    interval: str = Field(default="month", pattern=r"^(month|year)$")


@router.get("/plans")
def list_plans():
    return {"plans": [{"code": code, **plan} for code, plan in PLANS.items()], "trial_days": TRIAL_DAYS}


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
    _tenant_id(request)
    if not BACHS_CHECKOUT_ENABLED:
        raise HTTPException(status_code=503, detail="Online checkout is not enabled yet. Contact ProcureAI to arrange a subscription.")
    raise HTTPException(status_code=501, detail="Bachs checkout adapter is not configured. No payment has been initiated.")


@router.post("/cancel")
def request_cancellation(request: Request):
    tenant_id = _tenant_id(request)
    now = _iso(_now())
    with connect_master() as db:
        row = db.execute("SELECT status FROM billing_subscriptions WHERE tenant_id=?", (tenant_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="No subscription found")
        if row["status"] == "trialing":
            db.execute("UPDATE billing_subscriptions SET status='canceled',cancel_at_period_end=0,updated_at=? WHERE tenant_id=?", (now, tenant_id))
        elif row["status"] == "active":
            db.execute("UPDATE billing_subscriptions SET cancel_at_period_end=1,updated_at=? WHERE tenant_id=?", (now, tenant_id))
        else:
            raise HTTPException(status_code=409, detail="This subscription cannot be canceled in its current state")
    return {"success": True, "message": "Cancellation request recorded. Existing records remain available."}
