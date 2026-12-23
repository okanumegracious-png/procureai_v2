"""Additive, tenant-scoped procurement lifecycle APIs over dashboard records."""
from __future__ import annotations
import hashlib, json, uuid
from datetime import date, datetime
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
from typing import Literal
from fastapi import APIRouter, File, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from procureai_store import get_database_path
import app as dashboard_module

router=APIRouter(tags=["procurement-lifecycle"])
MAX_EVIDENCE=12*1024*1024
ALLOWED={"image/jpeg":".jpg","image/png":".png","image/webp":".webp","application/pdf":".pdf"}

def now():
    return datetime.utcnow().isoformat(timespec="seconds")+"Z"

def initialize_lifecycle_schema(db):
    """Create lifecycle prerequisites and reconstruct only documented historical facts.

    This function deliberately does not commit. Maintenance callers can run it
    inside the same transaction as the Stage 1 line-item migration.
    """
    statements = [
        """CREATE TABLE IF NOT EXISTS quotation_evaluations(
          id INTEGER PRIMARY KEY AUTOINCREMENT, quote_id INTEGER NOT NULL UNIQUE REFERENCES quotes(id),
          request_id INTEGER NOT NULL REFERENCES requests(id),
          technical_status TEXT NOT NULL CHECK(technical_status IN ('compliant','deviation','non_compliant','pending')),
          notes TEXT NOT NULL, reviewed_by TEXT NOT NULL, reviewed_at TEXT NOT NULL)""",
        """CREATE TABLE IF NOT EXISTS quotation_evaluation_criteria(
          id INTEGER PRIMARY KEY AUTOINCREMENT, evaluation_id INTEGER NOT NULL REFERENCES quotation_evaluations(id) ON DELETE CASCADE,
          criterion TEXT NOT NULL, mandatory INTEGER NOT NULL CHECK(mandatory IN (0,1)),
          result TEXT NOT NULL CHECK(result IN ('pass','deviation','fail')), evidence TEXT NOT NULL DEFAULT '',
          UNIQUE(evaluation_id,criterion))""",
        """CREATE TABLE IF NOT EXISTS award_explanations(
          order_id INTEGER PRIMARY KEY REFERENCES orders(id), quote_id INTEGER REFERENCES quotes(id),
          system_json TEXT NOT NULL, buyer_rationale TEXT NOT NULL DEFAULT '',
          recorded_by TEXT NOT NULL, recorded_at TEXT NOT NULL)""",
        """CREATE TABLE IF NOT EXISTS goods_receipts(
          id INTEGER PRIMARY KEY AUTOINCREMENT, order_id INTEGER NOT NULL REFERENCES orders(id),
          receipt_number TEXT NOT NULL UNIQUE, delivery_date TEXT NOT NULL, received_by TEXT NOT NULL,
          delivery_note_number TEXT NOT NULL DEFAULT '',
          condition TEXT NOT NULL CHECK(condition IN ('intact','damaged','expired','mixed','rejected')),
          notes TEXT NOT NULL DEFAULT '', quantity_received REAL NOT NULL CHECK(quantity_received>0),
          accepted_quantity REAL NOT NULL CHECK(accepted_quantity>=0), quantity_variance REAL NOT NULL,
          created_by TEXT NOT NULL, created_at TEXT NOT NULL)""",
        "CREATE INDEX IF NOT EXISTS idx_goods_receipts_order ON goods_receipts(order_id,delivery_date)",
        """CREATE TABLE IF NOT EXISTS receipt_evidence(
          id INTEGER PRIMARY KEY AUTOINCREMENT, receipt_id INTEGER NOT NULL REFERENCES goods_receipts(id) ON DELETE CASCADE,
          original_filename TEXT NOT NULL, stored_filename TEXT NOT NULL UNIQUE, content_type TEXT NOT NULL,
          size_bytes INTEGER NOT NULL, sha256 TEXT NOT NULL, uploaded_by TEXT NOT NULL, created_at TEXT NOT NULL)""",
        """CREATE TABLE IF NOT EXISTS supplier_invoices(
          id INTEGER PRIMARY KEY AUTOINCREMENT, order_id INTEGER NOT NULL REFERENCES orders(id),
          invoice_number TEXT NOT NULL, invoice_date TEXT NOT NULL, due_date TEXT NOT NULL,
          amount REAL NOT NULL CHECK(amount>=0), quantity_billed REAL, currency TEXT NOT NULL DEFAULT 'NGN',
          notes TEXT NOT NULL DEFAULT '', status TEXT NOT NULL DEFAULT 'received'
            CHECK(status IN ('received','matched','exception','paid','void')),
          created_by TEXT NOT NULL, created_at TEXT NOT NULL, UNIQUE(order_id,invoice_number))""",
        """CREATE TABLE IF NOT EXISTS invoice_reconciliations(
          id INTEGER PRIMARY KEY AUTOINCREMENT, supplier_invoice_id INTEGER NOT NULL UNIQUE REFERENCES supplier_invoices(id),
          order_id INTEGER NOT NULL REFERENCES orders(id), ordered_quantity REAL NOT NULL,
          received_quantity REAL NOT NULL, accepted_quantity REAL NOT NULL, po_value REAL NOT NULL,
          received_value REAL NOT NULL, invoice_value REAL NOT NULL, amount_variance REAL NOT NULL,
          status TEXT NOT NULL, details_json TEXT NOT NULL, reviewed_by TEXT NOT NULL, reviewed_at TEXT NOT NULL)""",
        """CREATE TABLE IF NOT EXISTS supplier_invoice_approvals(
          supplier_invoice_id INTEGER PRIMARY KEY REFERENCES supplier_invoices(id) ON DELETE CASCADE,
          order_id INTEGER NOT NULL REFERENCES orders(id),
          status TEXT NOT NULL CHECK(status IN ('approved','held','paid')),
          approved_by TEXT NOT NULL DEFAULT '', approved_at TEXT,
          paid_by TEXT NOT NULL DEFAULT '', paid_at TEXT,
          note TEXT NOT NULL DEFAULT '', updated_at TEXT NOT NULL)""",
        """CREATE TABLE IF NOT EXISTS procurement_lifecycle_events(
          id INTEGER PRIMARY KEY AUTOINCREMENT, request_id INTEGER NOT NULL REFERENCES requests(id),
          entity_type TEXT NOT NULL, entity_id TEXT NOT NULL, event_type TEXT NOT NULL,
          actor TEXT NOT NULL, details_json TEXT NOT NULL DEFAULT '{}', created_at TEXT NOT NULL)""",
        "CREATE INDEX IF NOT EXISTS idx_lifecycle_events_request ON procurement_lifecycle_events(request_id,created_at,id)",
    ]
    for statement in statements:
        db.execute(statement)

    invoice_columns = {row[1] for row in db.execute("PRAGMA table_info(supplier_invoices)").fetchall()}
    if "quantity_billed" not in invoice_columns:
        db.execute("ALTER TABLE supplier_invoices ADD COLUMN quantity_billed REAL")

    # Historical reconstruction stores only recorded order/quote inputs.
    # It intentionally leaves buyer_rationale empty and explicitly disclaims
    # undocumented reasoning; no receipt or invoice facts are invented.
    reconstructed = 0
    quote_columns = {row[1] for row in db.execute("PRAGMA table_info(quotes)").fetchall()}
    technical_status_expression = "q.technical_status" if "technical_status" in quote_columns else "'unknown'"
    for order in db.execute(f"""SELECT o.id,o.quote_id,o.request_id,o.decision_note,o.quantity,
        {technical_status_expression} AS technical_status,
        q.unit_price,q.freight,q.tax_rate,q.lead_days,q.payment_days,
        r.material,s.name supplier FROM orders o JOIN requests r ON r.id=o.request_id
        JOIN suppliers s ON s.id=o.supplier_id LEFT JOIN quotes q ON q.id=o.quote_id
        WHERE NOT EXISTS(SELECT 1 FROM award_explanations a WHERE a.order_id=o.id)""").fetchall():
        data = {
            "source": "historical_record_reconstruction",
            "supplier": order["supplier"], "material": order["material"],
            "quantity": order["quantity"], "quote_id": order["quote_id"],
            "technical_status": order["technical_status"] or "unknown",
            "commercial_inputs": {
                "unit_price": order["unit_price"], "freight": order["freight"],
                "tax_rate": order["tax_rate"], "lead_days": order["lead_days"],
                "payment_days": order["payment_days"],
            },
            "original_order_note": order["decision_note"] or "",
            "limitation": "This reconstructs recorded inputs; it does not infer undocumented award reasoning.",
        }
        cursor = db.execute(
            """INSERT OR IGNORE INTO award_explanations
               (order_id,quote_id,system_json,buyer_rationale,recorded_by,recorded_at)
               VALUES(?,?,?,?,?,?)""",
            (order["id"], order["quote_id"], json.dumps(data, sort_keys=True),
             "", "system migration", now()),
        )
        reconstructed += max(0, cursor.rowcount)
    return {"historical_award_explanations_reconstructed": reconstructed}


def init_lifecycle_store():
    with dashboard_module.connect() as db:
        initialize_lifecycle_schema(db)
        from multi_line_procurement import migrate_multi_line_schema
        migrate_multi_line_schema(db)

class Criterion(BaseModel):
    criterion:str=Field(min_length=2,max_length=180)
    mandatory:bool=True
    result:Literal["pass","deviation","fail"]
    evidence:str=Field(default="",max_length=3000)
class EvaluationPayload(BaseModel):
    notes:str=Field(min_length=10,max_length=8000)
    criteria:list[Criterion]=Field(min_length=1,max_length=40)
class RationalePayload(BaseModel):
    rationale:str=Field(min_length=10,max_length=5000)
class ReceiptPayload(BaseModel):
    delivery_date:date
    received_by:str=Field(min_length=2,max_length=160)
    delivery_note_number:str=Field(default="",max_length=120)
    condition:Literal["intact","damaged","expired","mixed","rejected"]
    quantity_received:float=Field(gt=0,le=1_000_000_000)
    accepted_quantity:float|None=Field(default=None,ge=0,le=1_000_000_000)
    notes:str=Field(default="",max_length=5000)
class InvoicePayload(BaseModel):
    invoice_number:str=Field(min_length=2,max_length=120)
    invoice_date:date
    due_date:date
    amount:float=Field(ge=0,le=1_000_000_000_000)
    currency:str=Field(default="NGN",pattern="^[A-Z]{3}$")
    quantity_billed:float|None=Field(default=None,gt=0,le=1_000_000_000)
    notes:str=Field(default="",max_length=5000)

def event(db,request_id,entity_type,entity_id,event_type,actor,details):
    db.execute("""INSERT INTO procurement_lifecycle_events
      (request_id,entity_type,entity_id,event_type,actor,details_json,created_at) VALUES(?,?,?,?,?,?,?)""",
      (request_id,entity_type,str(entity_id),event_type,actor,json.dumps(details,sort_keys=True),now()))

def quote_rows(db,request_id):
    return db.execute("""SELECT q.*,s.name supplier,s.status supplier_status,r.quantity,r.material,r.unit
      FROM quotes q JOIN suppliers s ON s.id=q.supplier_id JOIN requests r ON r.id=q.request_id
      WHERE q.request_id=? ORDER BY q.id""",(request_id,)).fetchall()

def landed(q):
    subtotal=Decimal(str(q["quantity"]))*Decimal(str(q["unit_price"]))
    return (subtotal+subtotal*Decimal(str(q["tax_rate"] or 0))/100+Decimal(str(q["freight"] or 0))).quantize(Decimal(".01"),rounding=ROUND_HALF_UP)

def comparison(db,request_id):
    rows=quote_rows(db,request_id)
    if not rows:return []
    totals={q["id"]:landed(q) for q in rows}; lowest=min(totals.values())
    fastest=min(int(q["lead_days"] or 0) for q in rows); longest=max(int(q["payment_days"] or 0) for q in rows)
    out=[]
    for q in rows:
        price=float(lowest/totals[q["id"]]*70) if totals[q["id"]] else 0
        days=int(q["lead_days"] or 0); delivery=(20.0 if days==0 and fastest==0 else (fastest/days*20 if days else 0))
        terms=int(q["payment_days"] or 0); payment=(terms/longest*10 if longest else 10)
        status=q["technical_status"] or "pending"
        out.append({"quote_id":q["id"],"supplier_id":q["supplier_id"],"supplier":q["supplier"],
          "supplier_status":q["supplier_status"],"technical_status":status,"unit_price":q["unit_price"],
          "freight":q["freight"],"tax_rate":q["tax_rate"],"landed_total":float(totals[q["id"]]),
          "currency":"NGN","delivery_days":days,"payment_days":terms,"commercial_score":round(price+delivery+payment,2),
          "score_components":{"price":{"score":round(price,2),"weight":70,"formula":"lowest landed total / quote landed total × 70"},
            "delivery":{"score":round(delivery,2),"weight":20,"formula":"fastest lead time / quote lead time × 20"},
            "payment_terms":{"score":round(payment,2),"weight":10,"formula":"quote payment days / longest payment days × 10"}},
          "eligible_for_commercial_ranking":status=="compliant","commercial_rank":None})
    ranked=sorted((x for x in out if x["eligible_for_commercial_ranking"]),
      key=lambda x:(-x["commercial_score"],x["landed_total"],x["delivery_days"],x["quote_id"]))
    for n,x in enumerate(ranked,1):x["commercial_rank"]=n
    return out

@router.get("/api/requests/{request_id}/quotation-comparison")
def get_quotation_comparison(request_id:int):
    with dashboard_module.connect() as db:
        req=db.execute("SELECT * FROM requests WHERE id=?",(request_id,)).fetchone()
        if not req:raise HTTPException(404,"Purchase request not found")
        quotes=comparison(db,request_id)
        for q in quotes:
            ev=db.execute("SELECT * FROM quotation_evaluations WHERE quote_id=?",(q["quote_id"],)).fetchone()
            q["technical_evaluation"]=None
            if ev:
                q["technical_evaluation"]={"notes":ev["notes"],"reviewed_by":ev["reviewed_by"],"reviewed_at":ev["reviewed_at"],
                  "criteria":[dict(x) for x in db.execute("SELECT criterion,mandatory,result,evidence FROM quotation_evaluation_criteria WHERE evaluation_id=? ORDER BY id",(ev["id"],)).fetchall()]}
        return {"request":{"id":req["id"],"code":req["code"],"material":req["material"],"quantity":req["quantity"],"unit":req["unit"],
            "technical_requirements":req["additional_information"]},
          "method":{"technical_gate":"Only compliant quotations receive a commercial rank.",
            "commercial_weights":{"price":70,"delivery":20,"payment_terms":10},
            "landed_cost":"quantity × unit price + tax + freight","technical_and_commercial_scores_are_never_combined":True},
          "quotations":quotes}

@router.post("/api/quotes/{quote_id}/evaluation")
def evaluate_quote(quote_id:int,payload:EvaluationPayload,request:Request):
    actor=str(getattr(request.state,"auth_user","") or "Workspace user"); names=[x.criterion.strip().casefold() for x in payload.criteria]
    if len(names)!=len(set(names)):raise HTTPException(422,"Evaluation criterion names must be unique.")
    status="non_compliant" if any(x.mandatory and x.result=="fail" for x in payload.criteria) else ("deviation" if any(x.result=="deviation" for x in payload.criteria) else "compliant")
    with dashboard_module.connect() as db:
        db.execute("BEGIN IMMEDIATE"); q=db.execute("SELECT id,request_id FROM quotes WHERE id=?",(quote_id,)).fetchone()
        if not q:raise HTTPException(404,"Quotation not found")
        if db.execute("SELECT 1 FROM orders WHERE quote_id=?",(quote_id,)).fetchone():
            raise HTTPException(409,"This quotation already has a purchase-order record. Preserve its evaluation; use a formal amendment.")
        stamp=now(); ev=db.execute("SELECT id FROM quotation_evaluations WHERE quote_id=?",(quote_id,)).fetchone()
        if ev:
            eid=ev["id"];db.execute("UPDATE quotation_evaluations SET technical_status=?,notes=?,reviewed_by=?,reviewed_at=? WHERE id=?",(status,payload.notes.strip(),actor,stamp,eid))
            db.execute("DELETE FROM quotation_evaluation_criteria WHERE evaluation_id=?",(eid,))
        else:
            eid=db.execute("""INSERT INTO quotation_evaluations(quote_id,request_id,technical_status,notes,reviewed_by,reviewed_at)
              VALUES(?,?,?,?,?,?)""",(quote_id,q["request_id"],status,payload.notes.strip(),actor,stamp)).lastrowid
        for c in payload.criteria:
            db.execute("INSERT INTO quotation_evaluation_criteria(evaluation_id,criterion,mandatory,result,evidence) VALUES(?,?,?,?,?)",
              (eid,c.criterion.strip(),int(c.mandatory),c.result,c.evidence.strip()))
        db.execute("UPDATE quotes SET technical_status=?,technical_notes=?,technical_reviewed_by=?,technical_reviewed_at=? WHERE id=?",
          (status,payload.notes.strip(),actor,stamp,quote_id))
        event(db,q["request_id"],"quotation",quote_id,"technical_evaluation_recorded",actor,{"status":status,"criteria":len(payload.criteria)})
    return {"success":True,"quote_id":quote_id,"technical_status":status,"commercial_score_affected":False,"reviewed_at":stamp}

def ensure_award_snapshot(db,order_id:int):
    existing=db.execute("SELECT system_json FROM award_explanations WHERE order_id=?",(order_id,)).fetchone()
    if existing:
        return json.loads(existing["system_json"])
    order=db.execute("SELECT id,quote_id,request_id FROM orders WHERE id=?",(order_id,)).fetchone()
    if not order:
        return None
    options=comparison(db,int(order["request_id"]))
    selected=next((x for x in options if x["quote_id"]==order["quote_id"]),None)
    alternatives=[{"supplier":x["supplier"],"technical_status":x["technical_status"],
        "commercial_score":x["commercial_score"],"commercial_rank":x["commercial_rank"],
        "landed_total":x["landed_total"],"delivery_days":x["delivery_days"]}
        for x in options if x["quote_id"]!=order["quote_id"]]
    if selected and selected["commercial_rank"]:
        summary=(f"{selected['supplier']} was technically compliant and ranked #{selected['commercial_rank']} "
          f"among compliant offers with a commercial score of {selected['commercial_score']}/100. "
          "Commercial scoring used landed price (70%), delivery lead time (20%) and payment terms (10%).")
    else:
        summary="The recorded quotation does not have a compliant commercial rank. A buyer must document the award rationale; no selection reason is inferred."
    data={"source":"live_quote_comparison_snapshot","selected_quote":selected,
      "other_offers":alternatives,"system_summary":summary,
      "technical_and_commercial_assessments_are_separate":True,
      "limitation":"This is a system-generated comparison snapshot, not a substitute for the authorised buyer's written decision."}
    db.execute("INSERT OR IGNORE INTO award_explanations(order_id,quote_id,system_json,buyer_rationale,recorded_by,recorded_at) VALUES(?,?,?,?,?,?)",
      (order_id,order["quote_id"],json.dumps(data,sort_keys=True),"","system comparison",now()))
    return data

@router.get("/api/orders/{order_id}/award-explanation")
def award_explanation(order_id:int):
    with dashboard_module.connect() as db:
        ensure_award_snapshot(db,order_id)
        row=db.execute("""SELECT o.id,o.code,o.status,o.quote_id,o.decision_note,a.system_json,a.buyer_rationale,
          s.name supplier,r.material,r.quantity,r.unit,q.technical_status
          FROM orders o JOIN suppliers s ON s.id=o.supplier_id JOIN requests r ON r.id=o.request_id
          LEFT JOIN quotes q ON q.id=o.quote_id LEFT JOIN award_explanations a ON a.order_id=o.id WHERE o.id=?""",(order_id,)).fetchone()
        if not row:raise HTTPException(404,"Purchase order not found")
        return {"order":{k:row[k] for k in ("id","code","status","quote_id","supplier","material","quantity","unit","technical_status")},
          "system_explanation":json.loads(row["system_json"]) if row["system_json"] else None,
          "buyer_rationale":row["buyer_rationale"] or "","original_order_note":row["decision_note"] or ""}

@router.post("/api/orders/{order_id}/award-explanation")
def record_award_rationale(order_id:int,payload:RationalePayload,request:Request):
    actor=str(getattr(request.state,"auth_user","") or "Workspace user"); stamp=now()
    with dashboard_module.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        o=db.execute("""SELECT o.id,o.quote_id,o.request_id,q.technical_status,q.unit_price,q.freight,q.tax_rate,
          q.lead_days,q.payment_days,r.material,r.quantity,s.name supplier
          FROM orders o JOIN suppliers s ON s.id=o.supplier_id JOIN requests r ON r.id=o.request_id
          LEFT JOIN quotes q ON q.id=o.quote_id WHERE o.id=?""",(order_id,)).fetchone()
        if not o:raise HTTPException(404,"Purchase order not found")
        ev=db.execute("SELECT system_json FROM award_explanations WHERE order_id=?",(order_id,)).fetchone()
        data=json.loads(ev["system_json"]) if ev else {"supplier":o["supplier"],"material":o["material"],"quantity":o["quantity"],
          "quote_id":o["quote_id"],"technical_status":o["technical_status"] or "unknown",
          "commercial_inputs":{"unit_price":o["unit_price"],"freight":o["freight"],"tax_rate":o["tax_rate"],"lead_days":o["lead_days"],"payment_days":o["payment_days"]},
          "limitation":"System explanation describes recorded inputs, not an inferred decision."}
        db.execute("""INSERT INTO award_explanations(order_id,quote_id,system_json,buyer_rationale,recorded_by,recorded_at)
          VALUES(?,?,?,?,?,?) ON CONFLICT(order_id) DO UPDATE SET buyer_rationale=excluded.buyer_rationale,
          recorded_by=excluded.recorded_by,recorded_at=excluded.recorded_at""",
          (order_id,o["quote_id"],json.dumps(data,sort_keys=True),payload.rationale.strip(),actor,stamp))
        event(db,o["request_id"],"purchase_order",order_id,"award_rationale_recorded",actor,{"rationale":payload.rationale.strip()})
    return {"success":True,"order_id":order_id,"buyer_rationale":payload.rationale.strip(),"recorded_at":stamp}

@router.post("/api/orders/{order_id}/receipts",status_code=201)
def create_receipt(order_id:int,payload:ReceiptPayload,request:Request):
    actor=str(getattr(request.state,"auth_user","") or "Workspace user")
    with dashboard_module.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        o=db.execute("""SELECT o.id,o.code,o.status,o.quantity,r.id request_id FROM orders o
          JOIN requests r ON r.id=o.request_id WHERE o.id=?""",(order_id,)).fetchone()
        if not o:raise HTTPException(404,"Purchase order not found")
        if o["status"]!="Approved":raise HTTPException(409,"Goods can only be receipted against an approved purchase order.")
        closed=db.execute("""SELECT 1 FROM project_purchase_requests pr JOIN projects p ON p.project_id=pr.project_id
          WHERE pr.request_id=? AND p.status IN ('completed','terminated','cancelled')""",(o["request_id"],)).fetchone()
        if closed:raise HTTPException(409,"This project is closed; receipt changes are blocked.")
        prev=db.execute("SELECT COALESCE(SUM(quantity_received),0) n FROM goods_receipts WHERE order_id=?",(order_id,)).fetchone()["n"]
        received=float(prev)+payload.quantity_received; ordered=float(o["quantity"])
        accepted=payload.accepted_quantity
        if accepted is None:accepted=payload.quantity_received if payload.condition=="intact" else 0.0
        if accepted>payload.quantity_received:raise HTTPException(422,"Accepted quantity cannot exceed quantity physically received.")
        if payload.condition=="rejected" and accepted:raise HTTPException(422,"Rejected goods cannot have accepted quantity.")
        if received>ordered and len(payload.notes.strip())<10:raise HTTPException(422,"An over-delivery requires a note explaining the variance.")
        n=db.execute("SELECT COUNT(*) FROM goods_receipts WHERE order_id=?",(order_id,)).fetchone()[0]+1
        receipt=f"GRN-{o['code']}-{n:02d}"; variance=received-ordered; stamp=now()
        rid=db.execute("""INSERT INTO goods_receipts(order_id,receipt_number,delivery_date,received_by,delivery_note_number,
          condition,notes,quantity_received,accepted_quantity,quantity_variance,created_by,created_at)
          VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",(order_id,receipt,payload.delivery_date.isoformat(),payload.received_by.strip(),
          payload.delivery_note_number.strip(),payload.condition,payload.notes.strip(),payload.quantity_received,accepted,variance,actor,stamp)).lastrowid
        event(db,o["request_id"],"goods_receipt",rid,"goods_received",actor,{"receipt_number":receipt,"received":payload.quantity_received,
          "accepted":accepted,"cumulative_received":received,"ordered":ordered,"variance":variance,"condition":payload.condition})
        # Re-evaluate every invoice when new physical receipt evidence arrives.
        for invoice in db.execute("SELECT id FROM supplier_invoices WHERE order_id=?",(order_id,)).fetchall():
            reconcile(db,int(invoice["id"]),actor)
    return {"success":True,"receipt":{"id":rid,"receipt_number":receipt,"quantity_received":payload.quantity_received,
      "accepted_quantity":accepted,"cumulative_received":received,"ordered_quantity":ordered,"quantity_variance":variance,
      "status":"over_delivery" if variance>0 else ("fully_received" if received==ordered else "partial_receipt")}}

@router.post("/api/receipts/{receipt_id}/evidence",status_code=201)
async def upload_receipt_evidence(receipt_id:int,request:Request,file:UploadFile=File(...)):
    actor=str(getattr(request.state,"auth_user","") or "Workspace user")
    mime=(file.content_type or "").split(";",1)[0].lower()
    if mime not in ALLOWED:raise HTTPException(415,"Evidence must be a JPEG, PNG, WEBP image or PDF.")
    data=await file.read(MAX_EVIDENCE+1);await file.close()
    if not data or len(data)>MAX_EVIDENCE:raise HTTPException(413,"Evidence must be between 1 byte and 12 MB.")
    signatures={"application/pdf":data.startswith(b"%PDF-"),"image/png":data.startswith(b"\x89PNG\r\n\x1a\n"),
      "image/jpeg":data.startswith(b"\xff\xd8\xff"),"image/webp":data[:4]==b"RIFF" and data[8:12]==b"WEBP"}
    if not signatures[mime]:raise HTTPException(415,"File contents do not match the declared evidence type.")
    name=Path(file.filename or "evidence").name[:240];stored=uuid.uuid4().hex+ALLOWED[mime]
    root=Path(str(get_database_path())+".delivery-evidence").resolve();root.mkdir(parents=True,exist_ok=True)
    path=(root/stored).resolve()
    if root not in path.parents:raise HTTPException(400,"Invalid evidence destination.")
    path.write_bytes(data)
    try:
        with dashboard_module.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            receipt=db.execute("SELECT gr.id,o.request_id FROM goods_receipts gr JOIN orders o ON o.id=gr.order_id WHERE gr.id=?",(receipt_id,)).fetchone()
            if not receipt:raise HTTPException(404,"Goods receipt not found")
            digest=hashlib.sha256(data).hexdigest();stamp=now()
            eid=db.execute("""INSERT INTO receipt_evidence(receipt_id,original_filename,stored_filename,content_type,size_bytes,sha256,uploaded_by,created_at)
              VALUES(?,?,?,?,?,?,?,?)""",(receipt_id,name,stored,mime,len(data),digest,actor,stamp)).lastrowid
            event(db,receipt["request_id"],"goods_receipt",receipt_id,"delivery_evidence_uploaded",actor,{"evidence_id":eid,"filename":name,"sha256":digest,"size":len(data)})
    except Exception:
        path.unlink(missing_ok=True);raise
    return {"success":True,"evidence":{"id":eid,"receipt_id":receipt_id,"filename":name,"content_type":mime,"size_bytes":len(data),"sha256":digest}}

@router.get("/api/receipt-evidence/{evidence_id}")
def get_receipt_evidence(evidence_id:int):
    with dashboard_module.connect() as db:
        row=db.execute("SELECT * FROM receipt_evidence WHERE id=?",(evidence_id,)).fetchone()
        if not row:raise HTTPException(404,"Delivery evidence not found")
        root=Path(str(get_database_path())+".delivery-evidence").resolve();path=(root/row["stored_filename"]).resolve()
        if root not in path.parents or not path.is_file():raise HTTPException(404,"Delivery evidence file is unavailable")
        return FileResponse(path,media_type=row["content_type"],filename=row["original_filename"],headers={"Cache-Control":"private, no-store"})

def reconcile(db,invoice_id,actor):
    i=db.execute("SELECT * FROM supplier_invoices WHERE id=?",(invoice_id,)).fetchone()
    o=db.execute("SELECT o.*,r.id request_id FROM orders o JOIN requests r ON r.id=o.request_id WHERE o.id=?",(i["order_id"],)).fetchone()
    sums=db.execute("SELECT COALESCE(SUM(quantity_received),0) received,COALESCE(SUM(accepted_quantity),0) accepted FROM goods_receipts WHERE order_id=?",(o["id"],)).fetchone()
    ordered=float(o["quantity"]);received=float(sums["received"]);accepted=float(sums["accepted"]);po=float(o["total"])
    amount=float(i["amount"]);billed=i["quantity_billed"]
    if billed is not None:
        billed=float(billed)
        prior=db.execute("SELECT COALESCE(SUM(quantity_billed),0) n FROM supplier_invoices WHERE order_id=? AND id<>? AND quantity_billed IS NOT NULL",(o["id"],invoice_id)).fetchone()["n"]
        cumulative_billed=float(prior)+billed
        expected=(po/ordered*billed) if ordered else 0.0
    else:
        cumulative_billed=None
        expected=po*accepted/ordered if ordered else 0.0
    variance=round(amount-expected,2);tol=max(1.0,round(abs(expected)*.005,2))
    if received>ordered or accepted>ordered or (accepted==0 and amount>0):status="exception"
    elif cumulative_billed is not None and cumulative_billed>accepted+1e-9:status="quantity_variance"
    elif abs(variance)>tol:status="amount_variance"
    elif billed is None and accepted<ordered:status="partial_receipt"
    elif billed is None and abs(received-ordered)>1e-9:status="quantity_variance"
    else:status="matched"
    details={"method":"approved PO vs accepted physical receipts vs supplier invoice","ordered_quantity":ordered,
      "physically_received_quantity":received,"accepted_quantity":accepted,"quantity_billed":billed,
      "cumulative_quantity_billed":cumulative_billed,"unbilled_accepted_quantity":max(0,accepted-(cumulative_billed or 0)),
      "po_value":round(po,2),"received_value":round(expected,2),"invoice_amount":round(amount,2),"amount_variance":variance,
      "tolerance":tol,"currency":i["currency"],
      "calculation":"For invoices with a billed quantity: PO total / ordered quantity × billed quantity; billed quantity cannot exceed cumulative accepted receipts. Tax and freight are allocated pro rata.",
      "limitation":"Current purchase orders are single-line records; tax, freight, discounts and retention are not separately itemised."}
    stamp=now()
    db.execute("""INSERT INTO invoice_reconciliations(supplier_invoice_id,order_id,ordered_quantity,received_quantity,accepted_quantity,
      po_value,received_value,invoice_value,amount_variance,status,details_json,reviewed_by,reviewed_at)
      VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(supplier_invoice_id) DO UPDATE SET
      ordered_quantity=excluded.ordered_quantity,received_quantity=excluded.received_quantity,accepted_quantity=excluded.accepted_quantity,
      po_value=excluded.po_value,received_value=excluded.received_value,invoice_value=excluded.invoice_value,
      amount_variance=excluded.amount_variance,status=excluded.status,details_json=excluded.details_json,
      reviewed_by=excluded.reviewed_by,reviewed_at=excluded.reviewed_at""",
      (invoice_id,o["id"],ordered,received,accepted,po,expected,amount,variance,status,json.dumps(details,sort_keys=True),actor,stamp))
    current_invoice=db.execute("SELECT status FROM supplier_invoices WHERE id=?",(invoice_id,)).fetchone()
    if not current_invoice or current_invoice["status"]!="paid":
        db.execute("UPDATE supplier_invoices SET status=? WHERE id=?",("matched" if status=="matched" else "exception",invoice_id))
    if status!="matched":
        db.execute("UPDATE supplier_invoice_approvals SET status='held',note='Automatically held because reconciliation changed.',updated_at=? WHERE supplier_invoice_id=? AND status='approved'",(stamp,invoice_id))
    event(db,o["request_id"],"supplier_invoice",invoice_id,"invoice_reconciled",actor,{"status":status,"received_value":expected,"invoice_value":amount,"variance":variance})
    r=db.execute("SELECT * FROM invoice_reconciliations WHERE supplier_invoice_id=?",(invoice_id,)).fetchone()
    out=dict(r);out["details"]=json.loads(out.pop("details_json"));return out

@router.post("/api/orders/{order_id}/supplier-invoices",status_code=201)
def add_supplier_invoice(order_id:int,payload:InvoicePayload,request:Request):
    actor=str(getattr(request.state,"auth_user","") or "Workspace user")
    if payload.due_date<payload.invoice_date:raise HTTPException(422,"Invoice due date cannot be earlier than invoice date.")
    with dashboard_module.connect() as db:
        db.execute("BEGIN IMMEDIATE");o=db.execute("SELECT id,status FROM orders WHERE id=?",(order_id,)).fetchone()
        if not o:raise HTTPException(404,"Purchase order not found")
        if o["status"]!="Approved":raise HTTPException(409,"Supplier invoices require an approved purchase order.")
        try:
            iid=db.execute("""INSERT INTO supplier_invoices(order_id,invoice_number,invoice_date,due_date,amount,quantity_billed,currency,notes,created_by,created_at)
              VALUES(?,?,?,?,?,?,?,?,?,?)""",(order_id,payload.invoice_number.strip(),payload.invoice_date.isoformat(),payload.due_date.isoformat(),
              payload.amount,payload.quantity_billed,payload.currency,payload.notes.strip(),actor,now())).lastrowid
        except Exception as exc:
            if "UNIQUE" in str(exc).upper():raise HTTPException(409,"This supplier invoice number is already recorded against this order.")
            raise
        result=reconcile(db,iid,actor)
    return {"success":True,"supplier_invoice_id":iid,"reconciliation":result}

@router.get("/api/orders/{order_id}/reconciliation")
def get_reconciliation(order_id:int):
    with dashboard_module.connect() as db:
        o=db.execute("""SELECT o.id,o.code,o.status,o.quantity,o.total,r.code request_code,r.material,r.unit,s.name supplier
          FROM orders o JOIN requests r ON r.id=o.request_id JOIN suppliers s ON s.id=o.supplier_id WHERE o.id=?""",(order_id,)).fetchone()
        if not o:raise HTTPException(404,"Purchase order not found")
        receipts=[]
        for x in db.execute("SELECT * FROM goods_receipts WHERE order_id=? ORDER BY delivery_date,id",(order_id,)).fetchall():
            item=dict(x);item["evidence"]=[dict(e) for e in db.execute("SELECT id,original_filename,content_type,size_bytes,sha256 FROM receipt_evidence WHERE receipt_id=?",(x["id"],)).fetchall()];receipts.append(item)
        invoices=[]
        for x in db.execute("""SELECT i.*,m.status match_status,m.received_value,m.amount_variance,m.details_json,a.status payment_status
          FROM supplier_invoices i LEFT JOIN invoice_reconciliations m ON m.supplier_invoice_id=i.id LEFT JOIN supplier_invoice_approvals a ON a.supplier_invoice_id=i.id WHERE i.order_id=? ORDER BY i.id""",(order_id,)).fetchall():
            item=dict(x);item["reconciliation"]=json.loads(item.pop("details_json")) if item.get("details_json") else None;invoices.append(item)
        sums=db.execute("SELECT COALESCE(SUM(quantity_received),0) received,COALESCE(SUM(accepted_quantity),0) accepted FROM goods_receipts WHERE order_id=?",(order_id,)).fetchone()
        return {"purchase_order":dict(o),"receipts":receipts,"supplier_invoices":invoices,
          "totals":{"ordered_quantity":float(o["quantity"]),"physically_received_quantity":float(sums["received"]),
            "accepted_quantity":float(sums["accepted"]),"outstanding_quantity":max(0,float(o["quantity"])-float(sums["accepted"])),
            "po_value":float(o["total"]),"invoiced_amount":round(sum(float(x["amount"]) for x in invoices),2)}}

@router.get("/api/requests/{request_id}/procurement-record")
def get_procurement_record(request_id:int):
    with dashboard_module.connect() as db:
        r=db.execute("SELECT * FROM requests WHERE id=?",(request_id,)).fetchone()
        if not r:raise HTTPException(404,"Purchase request not found")
        invites=[]
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='supplier_rfq_invites'").fetchone():
            invites=[dict(x) for x in db.execute("""SELECT i.id,i.supplier_id,s.name supplier,i.recipient,i.status,i.sent_at,i.expires_at,i.submitted_at,i.quote_id,i.error
              FROM supplier_rfq_invites i JOIN suppliers s ON s.id=i.supplier_id WHERE i.request_id=? ORDER BY i.id""",(request_id,)).fetchall()]
        quotes=comparison(db,request_id)
        for q in quotes:
            ev=db.execute("SELECT id FROM quotation_evaluations WHERE quote_id=?",(q["quote_id"],)).fetchone()
            q["technical_criteria"]=[dict(x) for x in db.execute("SELECT criterion,mandatory,result,evidence FROM quotation_evaluation_criteria WHERE evaluation_id=? ORDER BY id",(ev["id"],)).fetchall()] if ev else []
        orders=[]
        for o in db.execute("SELECT o.*,s.name supplier FROM orders o JOIN suppliers s ON s.id=o.supplier_id WHERE o.request_id=? ORDER BY o.id",(request_id,)).fetchall():
            ensure_award_snapshot(db,int(o["id"]))
            item=dict(o);a=db.execute("SELECT system_json,buyer_rationale FROM award_explanations WHERE order_id=?",(o["id"],)).fetchone()
            item["award_explanation"]=json.loads(a["system_json"]) if a else None;item["buyer_rationale"]=a["buyer_rationale"] if a else ""
            item["receipts"]=[]
            for receipt_row in db.execute("SELECT * FROM goods_receipts WHERE order_id=? ORDER BY delivery_date,id",(o["id"],)).fetchall():
                receipt_item=dict(receipt_row)
                receipt_item["evidence"]=[dict(e) for e in db.execute("SELECT id,original_filename,content_type,size_bytes,sha256,uploaded_by,created_at FROM receipt_evidence WHERE receipt_id=? ORDER BY id",(receipt_row["id"],)).fetchall()]
                item["receipts"].append(receipt_item)
            item["invoices"]=[dict(x) for x in db.execute("""SELECT i.id,i.invoice_number,i.invoice_date,i.due_date,i.amount,i.quantity_billed,i.currency,m.status reconciliation_status,m.received_value,m.amount_variance,a.status payment_status
              FROM supplier_invoices i LEFT JOIN invoice_reconciliations m ON m.supplier_invoice_id=i.id LEFT JOIN supplier_invoice_approvals a ON a.supplier_invoice_id=i.id WHERE i.order_id=?""",(o["id"],)).fetchall()]
            orders.append(item)
        events=[]
        for x in db.execute("SELECT * FROM procurement_lifecycle_events WHERE request_id=? ORDER BY created_at,id",(request_id,)).fetchall():
            item=dict(x);item["details"]=json.loads(item.pop("details_json"));events.append(item)
        project=db.execute("""SELECT p.project_id,p.title,p.status FROM project_purchase_requests pr JOIN projects p ON p.project_id=pr.project_id WHERE pr.request_id=?""",(request_id,)).fetchone()
        return {"request":dict(r),"project":dict(project) if project else None,"supplier_invitations":invites,
          "quotations":quotes,"purchase_orders":orders,"lifecycle_events":events}


class InvoiceDecisionPayload(BaseModel):
    action: Literal["approve", "mark_paid", "hold"]
    note: str = Field(default="", max_length=3000)

@router.post("/api/supplier-invoices/{invoice_id}/decision")
def decide_supplier_invoice(invoice_id: int, payload: InvoiceDecisionPayload, request: Request):
    actor = str(getattr(request.state, "auth_user", "") or "Workspace user")
    stamp = now()
    with dashboard_module.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        invoice = db.execute("""SELECT i.id,i.order_id,i.status,o.request_id,m.status reconciliation_status
            FROM supplier_invoices i JOIN orders o ON o.id=i.order_id
            LEFT JOIN invoice_reconciliations m ON m.supplier_invoice_id=i.id WHERE i.id=?""", (invoice_id,)).fetchone()
        if not invoice:
            raise HTTPException(404, "Supplier invoice not found")
        current = db.execute("SELECT status FROM supplier_invoice_approvals WHERE supplier_invoice_id=?", (invoice_id,)).fetchone()
        current_status = current["status"] if current else "not_approved"
        if payload.action == "approve":
            if current_status == "paid" or invoice["status"] == "paid":
                raise HTTPException(409, "A paid invoice cannot be re-approved.")
            if invoice["reconciliation_status"] != "matched":
                raise HTTPException(409, "Only a fully matched invoice can be approved for payment.")
            db.execute("""INSERT INTO supplier_invoice_approvals(supplier_invoice_id,order_id,status,approved_by,approved_at,note,updated_at)
                VALUES(?,?,'approved',?,?,?,?) ON CONFLICT(supplier_invoice_id) DO UPDATE SET
                status='approved',approved_by=excluded.approved_by,approved_at=excluded.approved_at,note=excluded.note,updated_at=excluded.updated_at""",
                (invoice_id, invoice["order_id"], actor, stamp, payload.note.strip(), stamp))
            event(db, invoice["request_id"], "supplier_invoice", invoice_id, "invoice_approved_for_payment", actor, {"note": payload.note.strip()})
        elif payload.action == "mark_paid":
            if current_status != "approved":
                raise HTTPException(409, "The invoice must be approved for payment before it can be marked paid.")
            if invoice["reconciliation_status"] != "matched":
                raise HTTPException(409, "Reconciliation is no longer matched. Re-review before payment.")
            db.execute("""UPDATE supplier_invoice_approvals SET status='paid',paid_by=?,paid_at=?,note=?,updated_at=?
                WHERE supplier_invoice_id=? AND status='approved'""", (actor, stamp, payload.note.strip(), stamp, invoice_id))
            db.execute("UPDATE supplier_invoices SET status='paid' WHERE id=?", (invoice_id,))
            event(db, invoice["request_id"], "supplier_invoice", invoice_id, "invoice_marked_paid", actor, {"note": payload.note.strip()})
        else:
            if current_status == "paid":
                raise HTTPException(409, "A paid invoice cannot be placed on hold.")
            db.execute("""INSERT INTO supplier_invoice_approvals(supplier_invoice_id,order_id,status,note,updated_at)
                VALUES(?,?,'held',?,?) ON CONFLICT(supplier_invoice_id) DO UPDATE SET status='held',note=excluded.note,updated_at=excluded.updated_at""",
                (invoice_id, invoice["order_id"], payload.note.strip(), stamp))
            event(db, invoice["request_id"], "supplier_invoice", invoice_id, "invoice_held", actor, {"note": payload.note.strip()})
    return {"success": True, "supplier_invoice_id": invoice_id,
        "payment_status": "paid" if payload.action == "mark_paid" else ("approved" if payload.action == "approve" else "held"),
        "updated_at": stamp}
