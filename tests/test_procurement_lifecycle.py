import base64,hashlib
from datetime import date,timedelta
import pytest
from fastapi.testclient import TestClient
import app as dashboard_module
import main as procureai_main
import procureai_store as shared_store

@pytest.fixture
def lifecycle_client(tmp_path,monkeypatch):
    database=tmp_path/"lifecycle.db"
    monkeypatch.setenv("PROCUREAI_DB_PATH",str(database));monkeypatch.setenv("PROCUREAI_BACKUP_DIR",str(tmp_path/"backups"))
    monkeypatch.setenv("PROCUREAI_AUTO_BACKUP","false");monkeypatch.setenv("PROCUREAI_ADMIN_USERNAME","lifecycle-admin")
    salt=b"lifecycle-salt";rounds=10000;digest=hashlib.pbkdf2_hmac("sha256",b"lifecycle-password",salt,rounds)
    enc=lambda v:base64.urlsafe_b64encode(v).decode().rstrip("=")
    monkeypatch.setenv("PROCUREAI_ADMIN_PASSWORD_HASH","pbkdf2_sha256$"+str(rounds)+"$"+enc(salt)+"$"+enc(digest))
    monkeypatch.setattr(dashboard_module,"DB",database);monkeypatch.setattr(shared_store,"DB_PATH",database)
    monkeypatch.setattr(procureai_main.intake_store,"path",str(database))
    with TestClient(procureai_main.app,base_url="https://testserver") as client:
        assert client.post("/api/auth/login",json={"username":"lifecycle-admin","password":"lifecycle-password"}).status_code==200
        client.headers.update({"X-CSRF-Token":client.cookies.get("procureai_csrf")})
        yield client

def seed(with_order=True):
    today=date.today().isoformat()
    with dashboard_module.connect() as db:
        rid=db.execute("""INSERT INTO requests(code,material,category,quantity,unit,site,required_by,priority,status,created_at,additional_information)
          VALUES('PR-LIFE-01','Industrial pump','Mechanical',10,'units','Abuja',?,'High','Open',?,'316 stainless steel; 5.5 kW; IP55')""",
          ((date.today()+timedelta(days=30)).isoformat(),today)).lastrowid
        sids=[db.execute("""INSERT INTO suppliers(name,city,rating,on_time,contact,status,email,phone,website,address,services)
          VALUES(?,'Abuja',4.5,95,'','Verified','','','','','Pumps')""",(n,)).lastrowid
          for n in ("Compliant","Noncompliant","Pending")]
        qids=[]
        for sid,price,freight,lead,pay in zip(sids,(100000,90000,95000),(5000,10000,4000),(5,3,4),(30,15,45)):
            qids.append(db.execute("""INSERT INTO quotes(supplier_id,request_id,unit_price,freight,tax_rate,lead_days,payment_days,note,created_at)
              VALUES(?,?,?,?,7.5,?,?,?,?)""",(sid,rid,price,freight,lead,pay,"test",today)).lastrowid)
        oid=None
        if with_order:
            oid=db.execute("""INSERT INTO orders(code,supplier_id,request_id,quantity,unit_price,freight,tax,total,status,required_by,created_at,decision_note,quote_id,analysis_estimate,lead_days,payment_days)
              VALUES('PO-LIFE-01',?,?,10,100000,5000,75000,1080000,'Approved',?,?, 'Test order',?,1080000,5,30)""",
              (sids[0],rid,(date.today()+timedelta(days=30)).isoformat(),today,qids[0])).lastrowid
    return rid,qids,oid

def test_technical_gate_is_separate_from_commercial_scoring(lifecycle_client):
    c=lifecycle_client;rid,qids,_=seed(with_order=False)
    assert all(x["commercial_rank"] is None for x in c.get(f"/api/requests/{rid}/quotation-comparison").json()["quotations"])
    p={"notes":"Datasheet and submitted motor specification checked.","criteria":[
      {"criterion":"Material grade","mandatory":True,"result":"pass","evidence":"316 SS datasheet checked."},
      {"criterion":"Motor power","mandatory":True,"result":"pass","evidence":"5.5 kW manufacturer sheet."}]}
    r=c.post(f"/api/quotes/{qids[0]}/evaluation",json=p)
    assert r.status_code==200 and r.json()["technical_status"]=="compliant"
    assert r.json()["commercial_score_affected"] is False
    p2={"notes":"Motor power is below the requested technical specification.","criteria":[
      {"criterion":"Motor power","mandatory":True,"result":"fail","evidence":"Offered 4 kW; required 5.5 kW."}]}
    assert c.post(f"/api/quotes/{qids[1]}/evaluation",json=p2).json()["technical_status"]=="non_compliant"
    quotes=c.get(f"/api/requests/{rid}/quotation-comparison").json()["quotations"]
    assert next(x for x in quotes if x["quote_id"]==qids[0])["commercial_rank"]==1
    failed=next(x for x in quotes if x["quote_id"]==qids[1])
    assert failed["commercial_rank"] is None and not failed["eligible_for_commercial_ranking"]
    assert failed["score_components"]["price"]["weight"]==70

def test_partial_receipt_evidence_and_invoice_match(lifecycle_client):
    c=lifecycle_client;rid,_,oid=seed()
    r=c.post(f"/api/orders/{oid}/receipts",json={"delivery_date":date.today().isoformat(),"received_by":"Storekeeper",
      "condition":"intact","quantity_received":4})
    assert r.status_code==201,r.text
    receipt=r.json()["receipt"];assert receipt["status"]=="partial_receipt"
    png=b"\x89PNG\r\n\x1a\n"+b"\0"*32
    up=c.post(f"/api/receipts/{receipt['id']}/evidence",files={"file":("delivery.png",png,"image/png")})
    assert up.status_code==201,up.text
    dl=c.get(f"/api/receipt-evidence/{up.json()['evidence']['id']}")
    assert dl.status_code==200 and dl.content==png
    inv=c.post(f"/api/orders/{oid}/supplier-invoices",json={"invoice_number":"SUP-001",
      "invoice_date":date.today().isoformat(),"due_date":(date.today()+timedelta(days=30)).isoformat(),
      "amount":432000,"currency":"NGN"})
    assert inv.status_code==201,inv.text
    match=inv.json()["reconciliation"]
    assert match["status"]=="partial_receipt" and match["received_quantity"]==4 and match["received_value"]==432000
    assert c.post(f"/api/orders/{oid}/supplier-invoices",json={"invoice_number":"SUP-001",
      "invoice_date":date.today().isoformat(),"due_date":(date.today()+timedelta(days=30)).isoformat(),"amount":432000}).status_code==409
    record=c.get(f"/api/requests/{rid}/procurement-record").json()
    assert record["purchase_orders"][0]["receipts"][0]["receipt_number"]==receipt["receipt_number"]

def test_receipts_require_approved_po_and_overdelivery_note(lifecycle_client):
    c=lifecycle_client;_,_,oid=seed()
    with dashboard_module.connect() as db:db.execute("UPDATE orders SET status='Pending approval' WHERE id=?",(oid,))
    p={"delivery_date":date.today().isoformat(),"received_by":"Storekeeper","condition":"intact","quantity_received":11}
    assert c.post(f"/api/orders/{oid}/receipts",json=p).status_code==409
    with dashboard_module.connect() as db:db.execute("UPDATE orders SET status='Approved' WHERE id=?",(oid,))
    assert c.post(f"/api/orders/{oid}/receipts",json=p).status_code==422
    p["notes"]="Supplier delivered one additional unit above the approved order quantity."
    result=c.post(f"/api/orders/{oid}/receipts",json=p)
    assert result.status_code==201 and result.json()["receipt"]["quantity_variance"]==1

def test_award_rationale_and_record_timeline(lifecycle_client):
    c=lifecycle_client;rid,_,oid=seed()
    p={"rationale":"Technical review confirmed compliance and the buyer approved this commercial offer."}
    assert c.post(f"/api/orders/{oid}/award-explanation",json=p).status_code==200
    x=c.get(f"/api/orders/{oid}/award-explanation").json()
    assert x["buyer_rationale"].startswith("Technical review")
    record=c.get(f"/api/requests/{rid}/procurement-record").json()
    assert record["purchase_orders"][0]["award_explanation"] is not None
    assert any(e["event_type"]=="award_rationale_recorded" for e in record["lifecycle_events"])


def test_supplier_invoice_requires_match_then_approval_before_payment(lifecycle_client):
    c=lifecycle_client
    rid,_,oid=seed()
    receipt=c.post(f"/api/orders/{oid}/receipts",json={
        "delivery_date":date.today().isoformat(),"received_by":"Storekeeper",
        "condition":"intact","quantity_received":10})
    assert receipt.status_code==201,receipt.text
    invoice=c.post(f"/api/orders/{oid}/supplier-invoices",json={
        "invoice_number":"SUP-MATCHED-01","invoice_date":date.today().isoformat(),
        "due_date":(date.today()+timedelta(days=30)).isoformat(),"amount":1080000,"currency":"NGN"})
    assert invoice.status_code==201,invoice.text
    invoice_id=invoice.json()["supplier_invoice_id"]
    assert invoice.json()["reconciliation"]["status"]=="matched"
    paid_first=c.post(f"/api/supplier-invoices/{invoice_id}/decision",json={"action":"mark_paid"})
    assert paid_first.status_code==409
    approved=c.post(f"/api/supplier-invoices/{invoice_id}/decision",json={"action":"approve","note":"PO, receipt and invoice values verified."})
    assert approved.status_code==200 and approved.json()["payment_status"]=="approved"
    paid=c.post(f"/api/supplier-invoices/{invoice_id}/decision",json={"action":"mark_paid","note":"Payment confirmed."})
    assert paid.status_code==200 and paid.json()["payment_status"]=="paid"
    with dashboard_module.connect() as db:
        row=db.execute("SELECT status FROM supplier_invoices WHERE id=?",(invoice_id,)).fetchone()
        approval=db.execute("SELECT status FROM supplier_invoice_approvals WHERE supplier_invoice_id=?",(invoice_id,)).fetchone()
    assert row["status"]=="paid" and approval["status"]=="paid"

def test_supplier_invoice_discrepancy_cannot_be_approved(lifecycle_client):
    c=lifecycle_client
    _,_,oid=seed()
    receipt=c.post(f"/api/orders/{oid}/receipts",json={
        "delivery_date":date.today().isoformat(),"received_by":"Storekeeper",
        "condition":"intact","quantity_received":4})
    assert receipt.status_code==201
    invoice=c.post(f"/api/orders/{oid}/supplier-invoices",json={
        "invoice_number":"SUP-EXCEPTION-01","invoice_date":date.today().isoformat(),
        "due_date":(date.today()+timedelta(days=30)).isoformat(),"amount":500000,"currency":"NGN"})
    assert invoice.status_code==201
    invoice_id=invoice.json()["supplier_invoice_id"]
    assert invoice.json()["reconciliation"]["status"] in ("partial_receipt","amount_variance","exception")
    denied=c.post(f"/api/supplier-invoices/{invoice_id}/decision",json={"action":"approve"})
    assert denied.status_code==409


def test_supplier_invoice_billed_quantity_cannot_exceed_accepted_receipts(lifecycle_client):
    c=lifecycle_client
    _,_,oid=seed()
    r=c.post(f"/api/orders/{oid}/receipts",json={
        "delivery_date":date.today().isoformat(),"received_by":"Storekeeper",
        "condition":"intact","quantity_received":4})
    assert r.status_code==201
    invoice=c.post(f"/api/orders/{oid}/supplier-invoices",json={
        "invoice_number":"SUP-QTY-OVER","invoice_date":date.today().isoformat(),
        "due_date":(date.today()+timedelta(days=30)).isoformat(),
        "quantity_billed":5,"amount":540000,"currency":"NGN"})
    assert invoice.status_code==201
    assert invoice.json()["reconciliation"]["status"]=="quantity_variance"
    denied=c.post(f"/api/supplier-invoices/{invoice.json()['supplier_invoice_id']}/decision",json={"action":"approve"})
    assert denied.status_code==409

def test_partial_invoice_can_match_only_accepted_quantity(lifecycle_client):
    c=lifecycle_client
    _,_,oid=seed()
    r=c.post(f"/api/orders/{oid}/receipts",json={
        "delivery_date":date.today().isoformat(),"received_by":"Storekeeper",
        "condition":"intact","quantity_received":4})
    assert r.status_code==201
    invoice=c.post(f"/api/orders/{oid}/supplier-invoices",json={
        "invoice_number":"SUP-PARTIAL-01","invoice_date":date.today().isoformat(),
        "due_date":(date.today()+timedelta(days=30)).isoformat(),
        "quantity_billed":4,"amount":432000,"currency":"NGN"})
    assert invoice.status_code==201
    assert invoice.json()["reconciliation"]["status"]=="matched"
    approved=c.post(f"/api/supplier-invoices/{invoice.json()['supplier_invoice_id']}/decision",json={"action":"approve"})
    assert approved.status_code==200


def test_multiline_stage_one_backfills_legacy_lifecycle_records_idempotently(lifecycle_client):
    from multi_line_procurement import MIGRATION_KEY, migrate_multi_line_schema

    client = lifecycle_client
    request_id, quote_ids, order_id = seed()
    receipt = client.post(f"/api/orders/{order_id}/receipts", json={
        "delivery_date": date.today().isoformat(),
        "received_by": "Storekeeper",
        "condition": "intact",
        "quantity_received": 4,
        "accepted_quantity": 4,
    })
    assert receipt.status_code == 201, receipt.text
    invoice = client.post(f"/api/orders/{order_id}/supplier-invoices", json={
        "invoice_number": "LEGACY-MULTILINE-01",
        "invoice_date": date.today().isoformat(),
        "due_date": (date.today() + timedelta(days=30)).isoformat(),
        "amount": 432000,
        "quantity_billed": 4,
        "currency": "NGN",
    })
    assert invoice.status_code == 201, invoice.text

    # Simulate an existing database upgrading from the pre-Stage-1 schema:
    # lifecycle tables already exist, but this migration has not been applied.
    with dashboard_module.connect() as db:
        db.execute("DELETE FROM procureai_migrations WHERE migration_key=?", (MIGRATION_KEY,))
        migrate_multi_line_schema(db)

        request_lines = db.execute(
            "SELECT * FROM request_items WHERE request_id=?", (request_id,)
        ).fetchall()
        quote_lines = db.execute(
            "SELECT * FROM quotation_items WHERE quote_id IN (?,?,?)", tuple(quote_ids)
        ).fetchall()
        po_lines = db.execute(
            "SELECT * FROM order_items WHERE order_id=?", (order_id,)
        ).fetchall()
        receipt_lines = db.execute(
            "SELECT * FROM goods_receipt_items WHERE receipt_id=?",
            (receipt.json()["receipt"]["id"],),
        ).fetchall()
        invoice_lines = db.execute(
            "SELECT * FROM supplier_invoice_items WHERE supplier_invoice_id=?",
            (invoice.json()["supplier_invoice_id"],),
        ).fetchall()
        award_lines = db.execute(
            "SELECT * FROM item_award_decisions WHERE order_item_id=?",
            (po_lines[0]["id"],),
        ).fetchall()

        assert len(request_lines) == 1
        assert request_lines[0]["description"] == "Industrial pump"
        assert request_lines[0]["quantity"] == 10
        assert len(quote_lines) == 3
        assert all(line["request_item_id"] == request_lines[0]["id"] for line in quote_lines)
        assert len(po_lines) == 1
        assert po_lines[0]["quantity"] == 10
        assert po_lines[0]["quote_item_id"] is not None
        assert len(receipt_lines) == 1
        assert receipt_lines[0]["quantity_received"] == 4
        assert receipt_lines[0]["accepted_quantity"] == 4
        assert len(invoice_lines) == 1
        assert invoice_lines[0]["quantity_billed"] == 4
        assert invoice_lines[0]["line_amount"] == 432000
        assert len(award_lines) == 1
        assert award_lines[0]["status"] == "approved"
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []

        before = {
            table: db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            for table in (
                "request_items", "quotation_items", "order_items",
                "item_award_decisions", "goods_receipt_items", "supplier_invoice_items",
            )
        }
        migrate_multi_line_schema(db)
        after = {
            table: db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            for table in before
        }
        assert after == before
        assert db.execute(
            "SELECT 1 FROM procureai_migrations WHERE migration_key=?", (MIGRATION_KEY,)
        ).fetchone()
