import base64
import hashlib
import hmac
import json
import time
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

import app as dashboard_module
import main as procureai_main
import procureai_store as shared_store
import supplier_portal


@pytest.fixture
def authenticated_client(tmp_path, monkeypatch):
    database = tmp_path / "procureai-test.db"
    monkeypatch.setenv("PROCUREAI_DB_PATH", str(database))
    monkeypatch.setenv("PROCUREAI_BACKUP_DIR", str(tmp_path / "backups"))
    monkeypatch.setenv("PROCUREAI_AUTO_BACKUP", "false")
    monkeypatch.setenv("PROCUREAI_ADMIN_USERNAME", "test-admin")
    salt = b"procureai-test-salt"
    rounds = 10000
    digest = hashlib.pbkdf2_hmac("sha256", b"test-password", salt, rounds)
    salt_text = base64.urlsafe_b64encode(salt).decode().rstrip("=")
    digest_text = base64.urlsafe_b64encode(digest).decode().rstrip("=")
    monkeypatch.setenv("PROCUREAI_ADMIN_PASSWORD_HASH", "pbkdf2_sha256$" + str(rounds) + "$" + salt_text + "$" + digest_text)
    monkeypatch.setattr(dashboard_module, "DB", database)
    monkeypatch.setattr(shared_store, "DB_PATH", database)
    monkeypatch.setattr(procureai_main.intake_store, "path", str(database))

    with TestClient(procureai_main.app, base_url="https://testserver") as client:
        response = client.post("/api/auth/login", json={"username": "test-admin", "password": "test-password"})
        assert response.status_code == 200
        csrf = client.cookies.get("procureai_csrf")
        assert csrf
        client.headers.update({"X-CSRF-Token": csrf})
        yield client


def test_browser_api_requires_session_and_csrf(tmp_path, monkeypatch):
    database = tmp_path / "auth-test.db"
    monkeypatch.setenv("PROCUREAI_DB_PATH", str(database))
    monkeypatch.setenv("PROCUREAI_BACKUP_DIR", str(tmp_path / "backups"))
    monkeypatch.setenv("PROCUREAI_AUTO_BACKUP", "false")
    monkeypatch.setattr(dashboard_module, "DB", database)
    monkeypatch.setattr(shared_store, "DB_PATH", database)
    monkeypatch.setattr(procureai_main.intake_store, "path", str(database))
    with TestClient(procureai_main.app, base_url="https://testserver") as client:
        assert client.get("/api/dashboard").status_code == 401
        # Login with a known test-only credential, then omit the CSRF header on a write.
        salt = b"csrf-test-salt"
        rounds = 10000
        digest = hashlib.pbkdf2_hmac("sha256", b"test-password", salt, rounds)
        salt_text = base64.urlsafe_b64encode(salt).decode().rstrip("=")
        digest_text = base64.urlsafe_b64encode(digest).decode().rstrip("=")
        monkeypatch.setenv("PROCUREAI_ADMIN_USERNAME", "test-admin")
        monkeypatch.setenv("PROCUREAI_ADMIN_PASSWORD_HASH", "pbkdf2_sha256$" + str(rounds) + "$" + salt_text + "$" + digest_text)
        assert client.post("/api/auth/login", json={"username":"test-admin","password":"test-password"}).status_code == 200
        response = client.post("/api/projects", json={"title":"CSRF test","start_date":"2026-11-25","due_date":"2026-12-25"})
        assert response.status_code == 403


def test_security_headers_are_applied_to_public_and_protected_responses():
    with TestClient(procureai_main.app, base_url="https://testserver") as client:
        public_response = client.get("/health")
        assert public_response.status_code == 200
        assert public_response.headers["X-Content-Type-Options"] == "nosniff"
        assert public_response.headers["X-Frame-Options"] == "DENY"
        assert public_response.headers["Referrer-Policy"] == "strict-origin-when-cross-origin"
        assert public_response.headers["Strict-Transport-Security"].startswith("max-age=31536000")

        protected_response = client.get("/api/dashboard")
        assert protected_response.status_code == 401
        assert protected_response.headers["X-Content-Type-Options"] == "nosniff"


def test_demo_query_does_not_open_the_login_workspace():
    with TestClient(procureai_main.app, base_url="https://testserver") as client:
        response = client.get("/?demo=1")
        assert response.status_code == 200
        assert 'id="loginForm"' not in response.text
        assert 'id="workflow"' in response.text


def test_api_documentation_is_disabled_by_default():
    with TestClient(procureai_main.app, base_url="https://testserver") as client:
        assert client.get("/docs").status_code == 404
        assert client.get("/redoc").status_code == 404
        assert client.get("/openapi.json").status_code == 404


def test_login_rejects_unconfigured_vercel_preview_origins():
    with TestClient(procureai_main.app, base_url="https://testserver") as client:
        response = client.post(
            "/api/auth/login",
            headers={"Origin": "https://untrusted-preview.vercel.app"},
            json={"username": "nobody", "password": "not-a-real-password"},
        )
        assert response.status_code == 403


def test_procurement_flow_requires_buyer_technical_supplier_and_rfq_gates(authenticated_client, monkeypatch):
    client = authenticated_client
    assert client.get("/static/app.js").status_code == 200
    assert client.get("/static/styles.css").status_code == 200
    project_response = client.post("/api/projects", json={
        "title": "Integration test procurement",
        "start_date": "2026-11-25",
        "due_date": "2026-12-25",
        "project_location": "Oyigbo, Rivers State",
        "project_category": "Electrical",
        "estimated_budget": 850000,
        "expected_duration_days": 30,
        "priority": "medium",
        "planned_purchase_requests": 1,
    })
    assert project_response.status_code == 201, project_response.text
    project_id = project_response.json()["project"]["project_id"]
    initial_milestones = project_response.json()["project"]["milestones"]
    assert len(initial_milestones) == 5
    assert sum(item["weight"] for item in initial_milestones) == 60
    assert all(item["completed"] is False for item in initial_milestones)

    request_response = client.post("/api/requests", json={
        "project_id": project_id,
        "material": "T10 reinforcement steel",
        "category": "Electrical equipment",
        "quantity": 100,
        "unit": "kg",
        "site": "Oyigbo, Rivers State",
        "required_by": (datetime.now(timezone.utc).date() + timedelta(days=30)).isoformat(),
        "priority": "Normal",
    })
    assert request_response.status_code == 201, request_response.text
    request_id = request_response.json()["id"]

    supplier_response = client.post("/api/suppliers", json={
        "name": "Verified Test Supplier",
        "city": "Port Harcourt, Rivers State",
        "rating": 4.5,
        "on_time": 90,
        "status": "Verified",
        "email": "supplier@example.test",
        "services": "Steel supply and reinforcement materials",
    })
    assert supplier_response.status_code == 201, supplier_response.text
    supplier_id = supplier_response.json()["supplier_id"]

    quote_response = client.post("/api/quotes", json={
        "supplier_id": supplier_id,
        "request_id": request_id,
        "unit_price": 780,
        "freight": 0,
        "tax_rate": 7.5,
        "lead_days": 4,
        "payment_days": 30,
        "note": "T10 quotation for integration test",
    })
    assert quote_response.status_code == 201, quote_response.text
    quote_id = quote_response.json()["id"]

    analysis_before_buyer = client.get("/api/analysis", params={"request_id": request_id})
    assert analysis_before_buyer.status_code == 409

    confirmation = client.post(f"/api/projects/{project_id}/buyer-confirmations", json={
        "buyer_name": "Test Buyer",
        "organisation": "Test Organisation",
        "channel": "email",
        "status": "confirmed",
        "requirements_confirmed": "T10 reinforcement steel grade and dimensions confirmed.",
        "budget_delivery_accepted": "yes",
        "comments": "Integration test approval",
    })
    assert confirmation.status_code == 200, confirmation.text
    project_after_buyer = client.get(f"/api/projects/{project_id}/overview").json()["project"]
    buyer_milestone = next(item for item in project_after_buyer["milestones"] if item["key"] == "buyer_confirmation")
    assert buyer_milestone["completed"] is True

    analysis_pending = client.get("/api/analysis", params={"request_id": request_id})
    assert analysis_pending.status_code == 200
    assert analysis_pending.json()["recommendation"] is None
    po_pending = client.post("/api/orders/from-analysis", json={"quote_id": quote_id})
    assert po_pending.status_code == 409
    assert "Technical compliance" in po_pending.json()["detail"]

    technical = client.post(f"/api/quotes/{quote_id}/technical-review", json={
        "status": "compliant",
        "notes": "Reviewed manufacturer datasheet, grade and 12m dimensions; matches buyer specification.",
    })
    assert technical.status_code == 200, technical.text

    analysis_compliant = client.get("/api/analysis", params={"request_id": request_id})
    assert analysis_compliant.status_code == 200
    assert analysis_compliant.json()["recommendation"]["id"] == quote_id
    assert analysis_compliant.json()["recommendation"]["budget_feasibility"] == "within_budget"
    project_after_analysis = client.get(f"/api/projects/{project_id}/overview").json()["project"]
    assert next(item for item in project_after_analysis["milestones"] if item["key"] == "bid_evaluation")["completed"] is True

    po_without_rfq = client.post("/api/orders/from-analysis", json={"quote_id": quote_id})
    assert po_without_rfq.status_code == 409
    assert "Email the purchase request" in po_without_rfq.json()["detail"]
    legacy_po_without_rfq = client.post("/api/orders", json={
        "request_id": request_id, "supplier_id": supplier_id
    })
    assert legacy_po_without_rfq.status_code == 409
    assert "Email the purchase request" in legacy_po_without_rfq.json()["detail"]

    # Simulate a successfully dispatched RFQ record; no external email is sent in CI.
    with dashboard_module.connect() as db:
        procureai_main._ensure_supplier_request_email_table(db)
        db.execute("""INSERT INTO supplier_request_emails
            (quote_id,supplier_id,request_id,recipient,sent_by,sent_at)
            VALUES(?,?,?,?,?,?)""",
            (quote_id,supplier_id,request_id,"supplier@example.test","test-admin","2026-11-25T12:00:00"))
    project_after_rfq = client.get(f"/api/projects/{project_id}/overview").json()["project"]
    assert next(item for item in project_after_rfq["milestones"] if item["key"] == "rfq_dispatch")["completed"] is True
    po_created = client.post("/api/orders/from-analysis", json={"quote_id": quote_id})
    assert po_created.status_code == 201, po_created.text
    order_id = po_created.json()["id"]
    duplicate_po = client.post("/api/orders/from-analysis", json={"quote_id": quote_id})
    assert duplicate_po.status_code == 409

    close_with_pending_po = client.post(f"/api/projects/{project_id}/complete", json={
        "completion_note": "Must not close while PO approval is pending."
    })
    assert close_with_pending_po.status_code == 409

    seller_mail = {}
    monkeypatch.setattr(procureai_main, "_send_supplier_po_overview_email",
        lambda order: seller_mail.update(order))
    premature_overview = client.post(f"/api/orders/{order_id}/send-overview")
    assert premature_overview.status_code == 409
    assert seller_mail == {}

    approval = client.post(f"/api/orders/{order_id}/decision", json={"action":"approve","note":"Integration approval"})
    assert approval.status_code == 200, approval.text
    approved_overview = client.post(f"/api/orders/{order_id}/send-overview")
    assert approved_overview.status_code == 200, approved_overview.text
    assert seller_mail["status"] == "Approved"
    repeated_overview = client.post(f"/api/orders/{order_id}/send-overview")
    assert repeated_overview.status_code == 200
    assert repeated_overview.json()["already_sent"] is True
    project_after_approval = client.get(f"/api/projects/{project_id}/overview").json()["project"]
    assert next(item for item in project_after_approval["milestones"] if item["key"] == "po_award")["completed"] is True

    invoice_created = client.post(f"/api/orders/{order_id}/invoice")
    assert invoice_created.status_code == 201, invoice_created.text
    invoice_id = invoice_created.json()["invoice_id"]

    duplicate_invoice = client.post(f"/api/orders/{order_id}/invoice")
    assert duplicate_invoice.status_code == 409
    with procureai_main.connect_master() as master:
        usage = master.execute(
            "SELECT SUM(invoices_processed) FROM billing_usage WHERE tenant_id='default'"
        ).fetchone()[0]
    assert usage == 1

    invoice_detail = client.get(f"/api/invoices/{invoice_id}")
    assert invoice_detail.status_code == 200
    assert invoice_detail.json()["invoice"]["invoice_status"] == "Unpaid"
    paid = client.post(f"/api/invoices/{invoice_id}/paid")
    assert paid.status_code == 200
    invoice_list = client.get("/api/invoices")
    assert invoice_list.status_code == 200
    assert invoice_list.json()["invoices"][0]["status"] == "Paid"

    # A purchase request with a PO and payable invoice must remain in history.
    delete_request = client.delete(f"/api/requests/{request_id}")
    assert delete_request.status_code == 409
    assert client.get(f"/api/invoices/{invoice_id}").status_code == 200
    assert client.get(f"/api/requests/{request_id}").status_code == 200


def test_technical_review_requires_evidence_notes(authenticated_client):
    response = authenticated_client.post("/api/quotes/999999/technical-review", json={
        "status": "compliant", "notes": "short"
    })
    assert response.status_code == 422


def test_job_completion_project_closure_and_termination(authenticated_client):
    client = authenticated_client
    project = client.post("/api/projects", json={
        "title":"Job report and closure test",
        "start_date":"2026-11-25",
        "due_date":"2026-12-25",
        "project_location":"Oyigbo, Rivers State",
        "project_category":"Maintenance",
        "estimated_budget":250000,
        "expected_duration_days":30,
        "priority":"medium",
        "planned_purchase_requests":0,
    })
    assert project.status_code == 201, project.text
    project_id = project.json()["project"]["project_id"]

    report = client.post(f"/api/projects/{project_id}/job-completion-report", json={
        "status":"Submitted",
        "job":"Workshop distribution panel repair",
        "job_date":"2026-11-25",
        "location":"Oyigbo workshop",
        "equipment":"Main distribution panel",
        "purpose":"Restore safe and reliable power distribution.",
        "initial_condition":"Panel had a damaged breaker and loose termination.",
        "work_carried_out":"Replaced breaker, tightened terminations and tested circuits.",
        "final_condition":"Panel operational after inspection and testing.",
        "technician":"Test Technician",
        "supervisor":"Test Supervisor",
        "before_photo":{"name":"before.png","mime_type":"image/png","data_url":"data:image/png;base64,iVBORw0KGgo="},
        "after_photo":{"name":"after.png","mime_type":"image/png","data_url":"data:image/png;base64,iVBORw0KGgo="},
    })
    assert report.status_code == 200, report.text
    assert report.json()["report"]["status"] == "Submitted"
    saved_report = client.get(f"/api/projects/{project_id}/job-completion-report")
    assert saved_report.status_code == 200
    assert saved_report.json()["report"]["before_photo"] is not None
    assert saved_report.json()["report"]["after_photo"] is not None

    completed = client.post(f"/api/projects/{project_id}/complete", json={
        "completion_note":"Work completed and documented."
    })
    assert completed.status_code == 200, completed.text
    project_detail = client.get(f"/api/projects/{project_id}/overview")
    assert project_detail.status_code == 200
    assert project_detail.json()["project"]["status"] == "completed"

    second = client.post("/api/projects", json={
        "title":"Project termination test",
        "start_date":"2026-11-25",
        "due_date":"2026-12-25",
        "project_location":"Oyigbo, Rivers State",
        "project_category":"Maintenance",
        "estimated_budget":100000,
        "expected_duration_days":30,
        "priority":"low",
        "planned_purchase_requests":0,
    })
    assert second.status_code == 201, second.text
    terminated_id = second.json()["project"]["project_id"]
    terminated = client.post(f"/api/projects/{terminated_id}/terminate", json={
        "termination_note":"Client cancelled the project before mobilisation."
    })
    assert terminated.status_code == 200, terminated.text
    terminated_detail = client.get(f"/api/projects/{terminated_id}/overview")
    assert terminated_detail.status_code == 200
    assert terminated_detail.json()["project"]["status"] == "terminated"
    report_after_termination = client.post(f"/api/projects/{terminated_id}/job-completion-report", json={
        "status":"Draft","job":"Should be blocked"
    })
    assert report_after_termination.status_code == 409


def test_administrator_can_create_verify_and_download_database_backup(authenticated_client):
    client = authenticated_client
    created = client.post("/api/admin/database/backups")
    assert created.status_code == 201, created.text
    filename = created.json()["backup"]["filename"]
    assert filename.startswith("procureai-") and filename.endswith(".sqlite3")

    listing = client.get("/api/admin/database/backups")
    assert listing.status_code == 200
    assert any(item["filename"] == filename for item in listing.json()["backups"])

    verified = client.post(f"/api/admin/database/backups/{filename}/verify-restore")
    assert verified.status_code == 200, verified.text
    assert verified.json()["verification"]["restore_test"] == "passed"
    assert verified.json()["verification"]["live_database_changed"] is False

    downloaded = client.get(f"/api/admin/database/backups/{filename}/download")
    assert downloaded.status_code == 200
    assert downloaded.content[:16] == b"SQLite format 3\x00"


def test_only_completed_projects_can_be_removed_and_records_are_retained(authenticated_client):
    client = authenticated_client
    created = client.post("/api/projects", json={
        "title": "Completed project deletion test",
        "start_date": "2026-11-25",
        "due_date": "2026-12-25",
        "project_location": "Oyigbo, Rivers State",
        "project_category": "Maintenance",
        "estimated_budget": 100000,
        "expected_duration_days": 30,
        "priority": "medium",
        "planned_purchase_requests": 0,
    })
    assert created.status_code == 201, created.text
    project_id = created.json()["project"]["project_id"]

    blocked = client.delete(f"/api/projects/{project_id}")
    assert blocked.status_code == 409
    assert "Only completed projects" in blocked.json()["detail"]

    completed = client.post(f"/api/projects/{project_id}/complete", json={
        "completion_note": "Test project completed."
    })
    assert completed.status_code == 200, completed.text

    removed = client.delete(f"/api/projects/{project_id}")
    assert removed.status_code == 200, removed.text
    assert removed.json()["success"] is True

    listing = client.get("/api/projects")
    assert listing.status_code == 200
    assert all(item["project_id"] != project_id for item in listing.json()["projects"])

    # The project row and audit trail remain available for historical retention.
    with dashboard_module.connect() as db:
        retained = db.execute("SELECT title,status FROM projects WHERE project_id=?", (project_id,)).fetchone()
        deletion = db.execute("SELECT deleted_by FROM project_deletions WHERE project_id=?", (project_id,)).fetchone()
        audit = db.execute("SELECT action FROM audit_events WHERE entity_type='project' AND entity_id=? AND action='delete'", (project_id,)).fetchone()
    assert retained and retained["status"] == "completed"
    assert deletion and deletion["deleted_by"] == "test-admin"
    assert audit and audit["action"] == "delete"
    assert client.delete(f"/api/projects/{project_id}").status_code == 404


def test_archived_project_can_be_unarchived_and_history_is_retained(authenticated_client):
    client = authenticated_client
    created = client.post("/api/projects", json={
        "title": "Unarchive workflow test",
        "start_date": "2026-11-25",
        "due_date": "2026-12-25",
        "project_location": "Oyigbo, Rivers State",
        "project_category": "Maintenance",
        "estimated_budget": 180000,
        "expected_duration_days": 30,
        "priority": "medium",
        "planned_purchase_requests": 0,
    })
    assert created.status_code == 201, created.text
    project_id = created.json()["project"]["project_id"]

    blocked = client.post(f"/api/projects/{project_id}/unarchive")
    assert blocked.status_code == 409

    archived = client.post(f"/api/projects/{project_id}/terminate", json={
        "termination_note": "Paused pending client approval."
    })
    assert archived.status_code == 200, archived.text
    assert archived.json()["project"]["status"] == "terminated"

    restored = client.post(f"/api/projects/{project_id}/unarchive")
    assert restored.status_code == 200, restored.text
    assert restored.json()["success"] is True
    assert restored.json()["project"]["status"] == "active"

    listing = client.get("/api/projects")
    assert listing.status_code == 200
    listed = next(item for item in listing.json()["projects"] if item["project_id"] == project_id)
    assert listed["status"] == "active"

    with dashboard_module.connect() as db:
        termination = db.execute("SELECT termination_note FROM project_terminations WHERE project_id=?", (project_id,)).fetchone()
        audit = db.execute("SELECT action,details_json FROM audit_events WHERE entity_type='project' AND entity_id=? AND action='unarchive'", (project_id,)).fetchone()
    assert termination and termination["termination_note"] == "Paused pending client approval."
    assert audit and audit["action"] == "unarchive"
    assert client.post(f"/api/projects/{project_id}/unarchive").status_code == 409

    rearchived = client.post(f"/api/projects/{project_id}/terminate", json={
        "termination_note": "Archived again after restoration."
    })
    assert rearchived.status_code == 200, rearchived.text
    assert rearchived.json()["project"]["status"] == "terminated"
    restored_again = client.post(f"/api/projects/{project_id}/unarchive")
    assert restored_again.status_code == 200, restored_again.text
    assert restored_again.json()["project"]["status"] == "active"


def test_bachs_signed_webhook_is_public_without_browser_session(tmp_path, monkeypatch):
    database = tmp_path / "bachs-webhook-test.db"
    monkeypatch.setenv("PROCUREAI_DB_PATH", str(database))
    monkeypatch.setenv("PROCUREAI_BACKUP_DIR", str(tmp_path / "backups"))
    monkeypatch.setenv("PROCUREAI_AUTO_BACKUP", "false")
    monkeypatch.setenv("BACHS_WEBHOOK_SECRET", "whsec_test_secret")
    monkeypatch.setattr(dashboard_module, "DB", database)
    monkeypatch.setattr(shared_store, "DB_PATH", database)
    monkeypatch.setattr(procureai_main.intake_store, "path", str(database))
    stamp = int(time.time())
    raw = json.dumps({"id":"evt_public_webhook_test","type":"test.ping","created_at":"2026-12-02T12:00:00Z","data":{}}, separators=(",", ":")).encode()
    digest = hmac.new(b"whsec_test_secret", str(stamp).encode() + b"." + raw, hashlib.sha256).hexdigest()
    with TestClient(procureai_main.app, base_url="https://testserver") as client:
        response = client.post("/api/billing/webhooks/bachs", content=raw,
            headers={"X-Bachs-Signature-V2": f"t={stamp},v1={digest}"})
    assert response.status_code == 200, response.text
    assert response.json()["received"] is True


def test_project_closure_preserves_and_locks_linked_quotation(authenticated_client):
    client = authenticated_client
    project = client.post("/api/projects", json={
        "title": "Closed project quotation history",
        "start_date": "2026-11-25",
        "due_date": "2026-12-25",
        "project_location": "Port Harcourt",
        "project_category": "Mechanical",
        "estimated_budget": 500000,
        "expected_duration_days": 30,
        "priority": "medium",
        "planned_purchase_requests": 1,
    })
    assert project.status_code == 201, project.text
    project_id = project.json()["project"]["project_id"]
    request = client.post("/api/requests", json={
        "project_id": project_id,
        "material": "Industrial pump",
        "category": "Mechanical",
        "quantity": 2,
        "unit": "ea",
        "site": "Port Harcourt",
        "required_by": "2026-12-20",
        "priority": "Normal",
    })
    assert request.status_code == 201, request.text
    request_id = request.json()["id"]
    supplier = client.post("/api/suppliers", json={
        "name": "Pump Supplier",
        "city": "Port Harcourt",
        "rating": 4.5,
        "on_time": 95,
        "status": "Verified",
        "email": "pump@supplier.example",
        "services": "Industrial pump supply",
    })
    assert supplier.status_code == 201, supplier.text
    quote = client.post("/api/quotes", json={
        "supplier_id": supplier.json()["supplier_id"],
        "request_id": request_id,
        "unit_price": 100000,
        "freight": 0,
        "tax_rate": 7.5,
        "lead_days": 5,
        "payment_days": 30,
        "note": "Initial quotation",
    })
    assert quote.status_code == 201, quote.text
    quote_id = quote.json()["id"]

    closed = client.post(f"/api/projects/{project_id}/complete", json={
        "completion_note": "Project closed for audit test."
    })
    assert closed.status_code == 200, closed.text
    assert client.get(f"/api/requests/{request_id}").status_code == 200
    assert client.get(f"/api/quotes/{quote_id}").status_code == 200
    delete_request = client.delete(f"/api/requests/{request_id}")
    assert delete_request.status_code == 409
    assert client.get(f"/api/requests/{request_id}").status_code == 200

    update = client.put(f"/api/quotes/{quote_id}", json={
        "supplier_id": supplier.json()["supplier_id"],
        "request_id": request_id,
        "unit_price": 105000,
        "freight": 0,
        "tax_rate": 7.5,
        "lead_days": 5,
        "payment_days": 30,
        "note": "Attempted post-closure edit",
    })
    assert update.status_code == 409
    deleted = client.delete(f"/api/quotes/{quote_id}")
    assert deleted.status_code == 409
    assert client.get(f"/api/quotes/{quote_id}").status_code == 200


def test_supplier_portal_submission_is_single_use(authenticated_client):
    client = authenticated_client
    project = client.post("/api/projects", json={
        "title": "Supplier portal submission test",
        "start_date": "2026-11-25",
        "due_date": "2026-12-25",
        "project_location": "Port Harcourt",
        "project_category": "Mechanical",
        "estimated_budget": 500000,
        "expected_duration_days": 30,
        "priority": "medium",
        "planned_purchase_requests": 1,
    })
    assert project.status_code == 201, project.text
    request = client.post("/api/requests", json={
        "project_id": project.json()["project"]["project_id"],
        "material": "Industrial pump",
        "category": "Mechanical",
        "quantity": 2,
        "unit": "ea",
        "site": "Port Harcourt",
        "required_by": "2026-12-20",
        "priority": "Normal",
    })
    assert request.status_code == 201, request.text
    supplier = client.post("/api/suppliers", json={
        "name": "Portal Supplier",
        "city": "Port Harcourt",
        "rating": 4.5,
        "on_time": 95,
        "status": "Verified",
        "email": "portal@supplier.example",
        "services": "Industrial pump supply",
    })
    assert supplier.status_code == 201, supplier.text

    token = "single-use-supplier-invitation-token"
    expires = (datetime.now(timezone.utc) + timedelta(days=1)).isoformat().replace("+00:00", "Z")
    with dashboard_module.connect() as db:
        supplier_portal.ensure_tables(db)
        db.execute("""INSERT INTO supplier_rfq_invites
            (request_id,supplier_id,token_hash,recipient,status,expires_at,created_at)
            VALUES(?,?,?,?,?,?,?)""", (
                request.json()["id"], supplier.json()["supplier_id"],
                supplier_portal._hash(token), "portal@supplier.example",
                "sent", expires, datetime.now(timezone.utc).isoformat(),
            ))

    payload = {
        "unit_price": 125000,
        "freight": 5000,
        "tax_rate": 7.5,
        "lead_days": 7,
        "payment_days": 30,
        "validity_days": 30,
        "technical_response": "Complies with the stated specification.",
    }
    submitted = client.post(f"/api/supplier-portal/{token}", json=payload)
    assert submitted.status_code == 200, submitted.text
    with dashboard_module.connect() as db:
        rfq_delivery = db.execute(
            "SELECT recipient,sent_by FROM supplier_request_emails WHERE quote_id=?",
            (submitted.json()["quote_id"],),
        ).fetchone()
    assert rfq_delivery["recipient"] == "portal@supplier.example"
    assert rfq_delivery["sent_by"] == "Supplier portal"
    duplicate = client.post(f"/api/supplier-portal/{token}", json=payload)
    assert duplicate.status_code == 409
    with dashboard_module.connect() as db:
        quote_count = db.execute(
            "SELECT COUNT(*) FROM quotes WHERE request_id=? AND supplier_id=?",
            (request.json()["id"], supplier.json()["supplier_id"]),
        ).fetchone()[0]
    assert quote_count == 1


def test_expired_browser_session_is_rejected(authenticated_client):
    client = authenticated_client
    session_token = client.cookies.get("procureai_session")
    assert session_token
    with procureai_main.connect_master() as master:
        master.execute(
            "UPDATE auth_sessions SET expires_at=0 WHERE token_hash=?",
            (procureai_main._token_hash(session_token),),
        )
    response = client.get("/api/dashboard")
    assert response.status_code == 401


def test_authenticated_workspace_sessions_cannot_read_each_others_projects(authenticated_client, tmp_path):
    client = authenticated_client
    default_session = client.cookies.get("procureai_session")
    default_csrf = client.cookies.get("procureai_csrf")
    default_project = client.post("/api/projects", json={
        "title": "Company One Private Project",
        "start_date": "2026-11-25",
        "due_date": "2026-12-25",
    })
    assert default_project.status_code == 201, default_project.text

    tenant_id = "org_isolation_test"
    workspace_path = procureai_main._workspace_directory() / f"{tenant_id}.sqlite3"
    procureai_main._initialize_workspace_database(workspace_path, {
        "company_name": "Company Two Ltd",
        "registration_number": "RC 222222",
        "industry": "Engineering",
        "currency": "NGN",
    })
    second_session = "test-session-for-company-two"
    second_csrf = "test-csrf-for-company-two"
    with procureai_main.connect_master() as master:
        master.execute("""INSERT INTO procureai_tenants
            (tenant_id,company_name,database_path,status,created_at)
            VALUES(?,?,?,'active',?)""",
            (tenant_id, "Company Two Ltd", str(workspace_path), datetime.now(timezone.utc).isoformat()))
        master.execute("""INSERT INTO procureai_workspace_users
            (tenant_id,email,full_name,role,created_at) VALUES(?,?,?,?,?)""",
            (tenant_id, "admin@company-two.example", "Company Two Admin", "admin",
             datetime.now(timezone.utc).isoformat()))
        master.execute("""INSERT INTO auth_sessions
            (token_hash,username,csrf_hash,expires_at,created_at,tenant_id)
            VALUES(?,?,?,?,?,?)""",
            (procureai_main._token_hash(second_session), "admin@company-two.example",
             hashlib.sha256(second_csrf.encode()).hexdigest(), int(time.time()) + 3600,
             datetime.now(timezone.utc).isoformat(), tenant_id))

    second_cookies = {
        "procureai_session": second_session,
        "procureai_csrf": second_csrf,
    }
    company_two_projects = client.get("/api/projects", cookies=second_cookies)
    assert company_two_projects.status_code == 200, company_two_projects.text
    assert company_two_projects.json()["projects"] == []

    second_project = client.post("/api/projects", json={
        "title": "Company Two Private Project",
        "start_date": "2026-11-25",
        "due_date": "2026-12-25",
    }, cookies=second_cookies, headers={"X-CSRF-Token": second_csrf})
    assert second_project.status_code == 201, second_project.text

    default_cookies = {
        "procureai_session": default_session,
        "procureai_csrf": default_csrf,
    }
    company_one_projects = client.get("/api/projects", cookies=default_cookies)
    assert company_one_projects.status_code == 200, company_one_projects.text
    titles = [item["title"] for item in company_one_projects.json()["projects"]]
    assert titles == ["Company One Private Project"]


def test_workspace_role_without_permission_policy_is_denied(authenticated_client):
    client = authenticated_client
    tenant_id = "org_viewer_role_test"
    workspace_path = procureai_main._workspace_directory() / f"{tenant_id}.sqlite3"
    procureai_main._initialize_workspace_database(workspace_path, {
        "company_name": "Viewer Workspace Ltd",
        "registration_number": "RC 333333",
        "industry": "Engineering",
        "currency": "NGN",
    })
    session_token = "test-session-for-viewer"
    csrf_token = "test-csrf-for-viewer"
    with procureai_main.connect_master() as master:
        master.execute("""INSERT INTO procureai_tenants
            (tenant_id,company_name,database_path,status,created_at)
            VALUES(?,?,?,'active',?)""",
            (tenant_id, "Viewer Workspace Ltd", str(workspace_path), datetime.now(timezone.utc).isoformat()))
        master.execute("""INSERT INTO procureai_workspace_users
            (tenant_id,email,full_name,role,created_at) VALUES(?,?,?,?,?)""",
            (tenant_id, "viewer@workspace.example", "Read Only User", "viewer",
             datetime.now(timezone.utc).isoformat()))
        master.execute("""INSERT INTO auth_sessions
            (token_hash,username,csrf_hash,expires_at,created_at,tenant_id)
            VALUES(?,?,?,?,?,?)""",
            (procureai_main._token_hash(session_token), "viewer@workspace.example",
             hashlib.sha256(csrf_token.encode()).hexdigest(), int(time.time()) + 3600,
             datetime.now(timezone.utc).isoformat(), tenant_id))

    response = client.get("/api/dashboard", cookies={
        "procureai_session": session_token,
        "procureai_csrf": csrf_token,
    })
    assert response.status_code == 403
    assert "permission policy" in response.json()["detail"]


def test_rfq_invitation_is_committed_before_supplier_email_is_sent(authenticated_client, monkeypatch):
    client = authenticated_client
    project = client.post("/api/projects", json={
        "title": "RFQ invitation visibility test",
        "start_date": "2026-11-25",
        "due_date": "2026-12-25",
        "project_location": "Port Harcourt",
        "project_category": "Mechanical",
        "estimated_budget": 500000,
        "expected_duration_days": 30,
        "priority": "medium",
        "planned_purchase_requests": 1,
    })
    assert project.status_code == 201, project.text
    request = client.post("/api/requests", json={
        "project_id": project.json()["project"]["project_id"],
        "material": "Industrial pump",
        "category": "Mechanical",
        "quantity": 2,
        "unit": "ea",
        "site": "Port Harcourt",
        "required_by": "2026-12-20",
        "priority": "Normal",
    })
    assert request.status_code == 201, request.text
    supplier = client.post("/api/suppliers", json={
        "name": "RFQ Visibility Supplier",
        "city": "Port Harcourt",
        "rating": 4.5,
        "on_time": 95,
        "status": "Verified",
        "email": "visibility@supplier.example",
        "services": "Mechanical equipment and industrial pumps",
    })
    assert supplier.status_code == 201, supplier.text
    request_id = request.json()["id"]
    supplier_id = supplier.json()["supplier_id"]

    def fake_send(recipient, subject, text_body, html_body):
        with dashboard_module.connect() as db:
            invite = db.execute(
                "SELECT status FROM supplier_rfq_invites WHERE request_id=? AND supplier_id=?",
                (request_id, supplier_id),
            ).fetchone()
        assert recipient == "visibility@supplier.example"
        assert invite is not None
        assert invite["status"] == "sending"

    monkeypatch.setattr(supplier_portal, "_send_email", fake_send)
    dispatched = supplier_portal.dispatch_request_rfq(request_id, "test")
    assert dispatched["sent_count"] == 1, repr(dispatched)
    delete_invited_supplier = client.delete(f"/api/suppliers/{supplier_id}")
    assert delete_invited_supplier.status_code == 409
    with dashboard_module.connect() as db:
        invite = db.execute(
            "SELECT status FROM supplier_rfq_invites WHERE request_id=? AND supplier_id=?",
            (request_id, supplier_id),
        ).fetchone()
    assert invite["status"] == "sent"



def test_workflow_award_proposal_is_single_per_quotation(authenticated_client):
    from fastapi import HTTPException

    now = "2026-12-07T00:00:00Z"
    with shared_store.connect() as db:
        db.execute(
            "INSERT INTO projects(project_id,title,created_at,updated_at) VALUES(?,?,?,?)",
            ("po-proposal-guard", "PO proposal guard", now, now),
        )
        db.execute(
            "INSERT INTO workflow_projects(project_id,summary,status,created_at,updated_at) VALUES(?,?,?,?,?)",
            ("po-proposal-guard", "PO proposal guard", "created", now, now),
        )
        db.execute("""CREATE TABLE IF NOT EXISTS buyer_confirmations (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            project_id TEXT NOT NULL REFERENCES projects(project_id) ON DELETE CASCADE,
            buyer_name TEXT NOT NULL, organisation TEXT NOT NULL DEFAULT '',
            channel TEXT NOT NULL, status TEXT NOT NULL,
            requirements_confirmed TEXT NOT NULL,
            budget_delivery_accepted TEXT NOT NULL,
            comments TEXT NOT NULL DEFAULT '', recorded_by TEXT NOT NULL,
            recorded_at TEXT NOT NULL
        )""")
        db.execute(
            """INSERT INTO buyer_confirmations
               (project_id,buyer_name,organisation,channel,status,requirements_confirmed,
                budget_delivery_accepted,comments,recorded_by,recorded_at)
               VALUES(?,?,?,?,?,?,?,?,?,?)""",
            ("po-proposal-guard", "Test Buyer", "Test Org", "in_app", "confirmed",
             "yes", "yes", "", "test-admin", now),
        )
        db.execute(
            """INSERT INTO workflow_suppliers
               (supplier_id,name,verification_status,created_at,updated_at)
               VALUES(?,?,?,?,?)""",
            ("supplier-po-guard", "Verified Supplier", "verified", now, now),
        )
        db.execute(
            """INSERT INTO workflow_quotations
               (quotation_id,project_id,supplier_id,currency,delivery_days,line_items_json,
                total_amount,status,technical_status,technical_notes,technical_reviewed_by,
                technical_reviewed_at,created_at)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            ("quote-po-guard", "po-proposal-guard", "supplier-po-guard", "NGN", 7,
             "[]", 125000, "submitted", "compliant", "Specification checked and compliant",
             "test-admin", now, now),
        )

    first = procureai_main.create_award_proposal("quote-po-guard", "test-admin")
    assert first["success"] is True
    assert first["purchase_order"]["status"] == "pending_approval"

    with pytest.raises(HTTPException) as duplicate:
        procureai_main.create_award_proposal("quote-po-guard", "test-admin")
    assert duplicate.value.status_code == 409
    assert "already exists" in duplicate.value.detail

    with shared_store.connect() as db:
        count = db.execute(
            "SELECT COUNT(*) FROM workflow_purchase_orders WHERE quotation_id=?",
            ("quote-po-guard",),
        ).fetchone()[0]
    assert count == 1
