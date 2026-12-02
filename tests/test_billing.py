from datetime import datetime, timezone
import sqlite3

import pytest

import billing


def _master_db(tmp_path, monkeypatch):
    path = tmp_path / "master.sqlite3"
    def connect_master():
        db = sqlite3.connect(path)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        return db
    monkeypatch.setattr(billing, "connect_master", connect_master)
    with connect_master() as db:
        db.execute("CREATE TABLE procureai_tenants(tenant_id TEXT PRIMARY KEY, company_name TEXT NOT NULL, database_path TEXT NOT NULL, status TEXT NOT NULL, created_at TEXT NOT NULL)")
        db.execute("INSERT INTO procureai_tenants VALUES('tenant-a','A','/tmp/a.db','active','2026-01-01')")
        db.execute("INSERT INTO procureai_tenants VALUES('tenant-b','B','/tmp/b.db','active','2026-01-01')")
    billing.init_billing_store()
    return connect_master


def test_trial_is_created_once_and_expires(tmp_path, monkeypatch):
    connect_master = _master_db(tmp_path, monkeypatch)
    first = billing.get_subscription_for_tenant("tenant-a", "NGN")
    second = billing.get_subscription_for_tenant("tenant-a", "NGN")
    assert first["status"] == "trialing"
    assert first["plan_code"] == "professional"
    assert first["trial_started_at"] == second["trial_started_at"]
    with connect_master() as db:
        db.execute("UPDATE billing_subscriptions SET trial_ends_at='2020-01-01T00:00:00Z' WHERE tenant_id='tenant-a'")
    expired = billing.get_subscription_for_tenant("tenant-a", "NGN")
    assert expired["status"] == "expired"


def test_invoice_credit_limit_is_enforced_per_tenant(tmp_path, monkeypatch):
    connect_master = _master_db(tmp_path, monkeypatch)
    billing.get_subscription_for_tenant("tenant-a")
    with connect_master() as db:
        db.execute("UPDATE billing_subscriptions SET plan_code='starter',status='active' WHERE tenant_id='tenant-a'")
    at = datetime(2026, 12, 2, tzinfo=timezone.utc)
    for _ in range(100):
        result = billing.consume_invoice_credit("tenant-a", at)
    assert result["invoices_processed"] == 100
    with pytest.raises(ValueError, match="allowance"):
        billing.consume_invoice_credit("tenant-a", at)
    billing.get_subscription_for_tenant("tenant-b")
    result_b = billing.consume_invoice_credit("tenant-b", at)
    assert result_b["invoices_processed"] == 1


def test_billing_schema_initialisation_is_idempotent(tmp_path, monkeypatch):
    connect_master = _master_db(tmp_path, monkeypatch)
    billing.init_billing_store()
    billing.init_billing_store()
    with connect_master() as db:
        tables = {row["name"] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"billing_subscriptions", "billing_payments", "billing_events", "billing_usage"} <= tables
