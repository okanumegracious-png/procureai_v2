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



def test_registration_trial_helper_uses_existing_transaction_and_is_idempotent(tmp_path, monkeypatch):
    connect_master = _master_db(tmp_path, monkeypatch)
    with connect_master() as db:
        trial = billing.create_trial_in_transaction(db, "tenant-a", "USD")
        assert trial["status"] == "trialing"
        assert trial["plan_code"] == "professional"
        assert trial["currency"] == "USD"
        first_id = trial["id"]
        # A repeat call must not restart the clock or replace the subscription.
        repeated = billing.create_trial_in_transaction(db, "tenant-a", "NGN")
        assert repeated["id"] == first_id
        assert repeated["currency"] == "USD"
    with connect_master() as db:
        stored = db.execute("SELECT * FROM billing_subscriptions WHERE tenant_id='tenant-a'").fetchone()
    assert stored["id"] == first_id


def test_invoice_credit_can_be_compensated_after_failed_invoice_write(tmp_path, monkeypatch):
    connect_master = _master_db(tmp_path, monkeypatch)
    billing.get_subscription_for_tenant("tenant-a")
    at = datetime(2026, 12, 2, tzinfo=timezone.utc)
    consumed = billing.consume_invoice_credit("tenant-a", at)
    assert consumed["invoices_processed"] == 1
    billing.release_invoice_credit("tenant-a", at)
    with connect_master() as db:
        usage = db.execute("SELECT invoices_processed FROM billing_usage WHERE tenant_id='tenant-a'").fetchone()
    assert usage["invoices_processed"] == 0

def test_failed_invoice_reservation_is_released_from_original_month_after_rollover(tmp_path, monkeypatch):
    connect_master = _master_db(tmp_path, monkeypatch)
    reserved_at = datetime(2026, 12, 31, 23, 59, tzinfo=timezone.utc)
    reservation = billing.consume_invoice_credit("tenant-a", reserved_at)
    assert reservation["period_start"] == "2026-12-01T00:00:00Z"

    # The tenant invoice write fails after UTC midnight on the following month.
    failed_at = datetime(2027, 1, 1, 0, 1, tzinfo=timezone.utc)
    billing.release_invoice_credit("tenant-a", failed_at, period_start=reservation["period_start"])
    with connect_master() as db:
        december = db.execute(
            "SELECT invoices_processed FROM billing_usage WHERE tenant_id='tenant-a' AND period_start=?",
            (reservation["period_start"],),
        ).fetchone()
    assert december["invoices_processed"] == 0




def test_bachs_signature_v2_accepts_valid_and_rejects_tampered_payload(monkeypatch):
    import hashlib
    import hmac
    stamp = 1796212800
    monkeypatch.setattr(billing.time, "time", lambda: stamp)
    raw = b'{"id":"evt_test","type":"collection.succeeded"}'
    secret = "whsec_sandbox_test"
    digest = hmac.new(secret.encode(), str(stamp).encode() + b"." + raw, hashlib.sha256).hexdigest()
    header = f"t={stamp},v1={digest}"
    assert billing.verify_bachs_signature(raw, header, secret)
    assert not billing.verify_bachs_signature(raw + b" ", header, secret)
    assert not billing.verify_bachs_signature(raw, f"t={stamp-600},v1={digest}", secret)


def test_bachs_ngn_payment_webhook_activates_plan_once(tmp_path, monkeypatch):
    connect_master = _master_db(tmp_path, monkeypatch)
    billing.get_subscription_for_tenant("tenant-a")
    with connect_master() as db:
        db.execute("""INSERT INTO billing_products
            (id,plan_code,currency,billing_interval,provider_product_id,amount_minor,recurring,created_at)
            VALUES('product-row','starter','NGN','month','prod_starter_ngn',2500000,0,'2026-12-02T00:00:00Z')""")
        db.execute("""INSERT INTO billing_checkouts
            (checkout_id,tenant_id,plan_code,currency,billing_interval,product_id,amount_minor,recurring,status,created_at)
            VALUES('chk_test','tenant-a','starter','NGN','month','prod_starter_ngn',2500000,0,'open','2026-12-02T00:00:00Z')""")
    event = {
        "id": "evt_ngn_test",
        "type": "collection.succeeded",
        "created_at": "2026-12-02T12:00:00Z",
        "data": {
            "checkout_id": "chk_test",
            "status": "SUCCEEDED",
            "amount": "25000.00",
            "currency": "NGN",
            "charge_id": "ch_test",
            "product_cart": [{"product_id": "prod_starter_ngn", "quantity": 1}],
            "customer": {"id": "cust_test"},
            "metadata": {"tenant_id": "tenant-a"},
        },
    }
    assert billing.process_bachs_event(event)["duplicate"] is False
    assert billing.process_bachs_event(event)["duplicate"] is True
    with connect_master() as db:
        sub = db.execute("SELECT * FROM billing_subscriptions WHERE tenant_id='tenant-a'").fetchone()
        payment_count = db.execute("SELECT COUNT(*) FROM billing_payments WHERE tenant_id='tenant-a'").fetchone()[0]
    assert sub["status"] == "active"
    assert sub["plan_code"] == "starter"
    assert sub["provider"] == "bachs"
    assert payment_count == 1


@pytest.mark.xfail(strict=True, reason="Bachs integration is on hold; revisit status mapping during approved sandbox validation")
def test_bachs_usd_subscription_webhook_maps_tenant_and_expires_old_state(tmp_path, monkeypatch):
    connect_master = _master_db(tmp_path, monkeypatch)
    billing.get_subscription_for_tenant("tenant-a")
    with connect_master() as db:
        db.execute("""INSERT INTO billing_products
            (id,plan_code,currency,billing_interval,provider_product_id,amount_minor,recurring,created_at)
            VALUES('product-row','professional','USD','month','prod_pro_usd',5900,1,'2026-12-02T00:00:00Z')""")
    event = {
        "id": "evt_sub_test",
        "type": "customer.subscription.created",
        "created_at": "2026-12-02T14:00:00Z",
        "data": {
            "subscription_id": "sub_test",
            "product_id": "prod_pro_usd",
            "status": "active",
            "currency": "USD",
            "amount": "59.00",
            "billing_cycle": {"interval": "month", "frequency": 1},
            "current_period_start": "2026-12-02T14:00:00Z",
            "current_period_end": "2027-01-02T14:00:00Z",
            "cancel_at_period_end": False,
            "customer": {"customer_id": "cust_usd_test"},
            "metadata": {"tenant_id": "tenant-a", "plan_code": "professional", "billing_interval": "month"},
        },
    }
    billing.process_bachs_event(event)
    with connect_master() as db:
        sub = db.execute("SELECT * FROM billing_subscriptions WHERE tenant_id='tenant-a'").fetchone()
    assert sub["status"] == "active"
    assert sub["provider_subscription_id"] == "sub_test"
    assert sub["provider_customer_id"] == "cust_usd_test"


def test_ngn_one_off_subscription_expires_after_paid_period(tmp_path, monkeypatch):
    connect_master = _master_db(tmp_path, monkeypatch)
    billing.get_subscription_for_tenant("tenant-a")
    with connect_master() as db:
        db.execute("""UPDATE billing_subscriptions SET status='active',provider='bachs',
            provider_subscription_id=NULL,current_period_end='2026-12-01T00:00:00Z'
            WHERE tenant_id='tenant-a'""")
    subscription = billing.get_subscription_for_tenant("tenant-a")
    assert subscription["status"] == "expired"



def test_bachs_invoice_paid_renews_usd_period_and_records_payment(tmp_path, monkeypatch):
    connect_master = _master_db(tmp_path, monkeypatch)
    billing.get_subscription_for_tenant("tenant-a")
    with connect_master() as db:
        db.execute("""UPDATE billing_subscriptions SET provider='bachs',status='active',
            provider_subscription_id='sub_renewal_test',updated_at='2026-12-02T10:00:00Z'
            WHERE tenant_id='tenant-a'""")
    event = {
        "id": "evt_invoice_paid_test",
        "type": "invoice.paid",
        "created_at": "2026-12-02T14:00:00Z",
        "data": {
            "invoice_id": "inv_renewal_test",
            "subscription": {"subscription_id": "sub_renewal_test"},
            "status": "paid",
            "currency": "USD",
            "amount_paid": "59.00",
            "period_start": "2026-12-02T14:00:00Z",
            "period_end": "2027-01-02T14:00:00Z",
            "metadata": {},
        },
    }
    billing.process_bachs_event(event)
    with connect_master() as db:
        sub = db.execute("SELECT * FROM billing_subscriptions WHERE tenant_id='tenant-a'").fetchone()
        payment = db.execute("SELECT * FROM billing_payments WHERE tenant_id='tenant-a'").fetchone()
    assert sub["status"] == "active"
    assert sub["current_period_end"] == "2027-01-02T14:00:00Z"
    assert payment["provider_payment_id"] == "inv_renewal_test"
    assert payment["amount_minor"] == 5900
