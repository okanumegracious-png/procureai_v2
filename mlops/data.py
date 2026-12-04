"""Read-only, tenant-scoped procurement dataset extraction."""
from __future__ import annotations
import hashlib, math, os, re, sqlite3, unicodedata
from pathlib import Path
from typing import Any
from procureai_store import get_default_database_path

MIN_BASELINE_ROWS, MIN_BASELINE_ITEMS, MIN_BASELINE_REQUESTS = 20, 5, 10
MIN_MODEL_ROWS, MIN_MODEL_ITEMS, MIN_MODEL_REQUESTS = 50, 10, 20

class DatasetNotReady(RuntimeError):
    """Workspace cannot support a safe extraction."""

def _ro(path: Path) -> sqlite3.Connection:
    if not path.is_file():
        raise DatasetNotReady("Selected database file does not exist.")
    db=sqlite3.connect(path.resolve().as_uri()+"?mode=ro",uri=True,timeout=10)
    db.row_factory=sqlite3.Row
    db.execute("PRAGMA query_only=ON")
    return db

def normalize_item(value: Any) -> str:
    value=unicodedata.normalize("NFKC",str(value or "")).casefold().strip()
    return re.sub(r"[^A-Za-z0-9]+", " ", value).strip()

def resolve_tenant_database(tenant_id: str, master_db_path=None) -> Path:
    master=Path(master_db_path or get_default_database_path()).expanduser().resolve()
    if tenant_id=="default": return master
    db=_ro(master)
    try:
        tables={r["name"] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if "procureai_tenants" not in tables: raise DatasetNotReady("Master tenant registry is missing.")
        row=db.execute("SELECT database_path,status FROM procureai_tenants WHERE tenant_id=?",(tenant_id,)).fetchone()
        if not row or row["status"]!="active": raise DatasetNotReady("Requested workspace is not active.")
        path=Path(row["database_path"]).expanduser().resolve()
        root=Path(os.getenv("PROCUREAI_WORKSPACES_DIR",str(master.parent/"workspaces"))).expanduser().resolve()
        if root not in path.parents or path.suffix not in (".db",".sqlite3"):
            raise DatasetNotReady("Workspace path failed the storage boundary check.")
        return path
    finally: db.close()

def list_active_tenants(master_db_path=None) -> list[str]:
    master=Path(master_db_path or get_default_database_path()).expanduser().resolve()
    db=_ro(master)
    try:
        tables={r["name"] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if "procureai_tenants" not in tables: return ["default"]
        ids=[str(r["tenant_id"]) for r in db.execute("SELECT tenant_id FROM procureai_tenants WHERE status='active' ORDER BY tenant_id")]
        return ids or ["default"]
    finally: db.close()

def extract_price_observations(database_path) -> list[dict]:
    """Extract structured pricing features only; exclude supplier and project PII."""
    db=_ro(Path(database_path))
    try:
        tables={r["name"] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if not {"requests","quotes","company_profile"}<=tables:
            raise DatasetNotReady("Required workspace tables are missing.")
        rc={r["name"] for r in db.execute("PRAGMA table_info(requests)")}
        qc={r["name"] for r in db.execute("PRAGMA table_info(quotes)")}
        if not {"id","material","category","quantity","unit"}<=rc or not {"id","request_id","unit_price","created_at"}<=qc:
            raise DatasetNotReady("Workspace procurement schema is incompatible.")
        pc={r["name"] for r in db.execute("PRAGMA table_info(company_profile)")}
        if "currency" not in pc: raise DatasetNotReady("Workspace currency is not recorded.")
        profile=db.execute("SELECT currency FROM company_profile WHERE id=1").fetchone()
        currency=str(profile["currency"] or "").strip().upper() if profile else ""
        if not currency: raise DatasetNotReady("Workspace currency is not recorded.")
        freight="q.freight" if "freight" in qc else "0"
        tax="q.tax_rate" if "tax_rate" in qc else "0"
        raw=db.execute(f"""SELECT q.id quote_id,q.request_id,r.material,r.category,r.quantity,r.unit,
            q.unit_price,{freight} freight,{tax} tax_rate,q.created_at
            FROM quotes q JOIN requests r ON r.id=q.request_id ORDER BY q.created_at,q.id""").fetchall()
        out=[]
        for r in raw:
            item=normalize_item(r["material"]); unit=str(r["unit"] or "").strip().casefold()
            category=str(r["category"] or "").strip().casefold()
            try: qty,price,ship,taxrate=map(float,(r["quantity"],r["unit_price"],r["freight"] or 0,r["tax_rate"] or 0))
            except (TypeError,ValueError,OverflowError): continue
            stamp=str(r["created_at"] or "").strip()
            if not item or not unit or not stamp or not all(map(math.isfinite,(qty,price,ship,taxrate))) or qty<=0 or price<=0 or ship<0 or taxrate<0: continue
            out.append({"quote_id":int(r["quote_id"]),"request_id":int(r["request_id"]),
                "item_key":item,"category":category,"quantity":qty,"unit":unit,
                "unit_price":price,"freight":ship,"tax_rate":taxrate,"created_at":stamp,"currency":currency})
        return out
    finally: db.close()

def audit_price_dataset(database_path) -> dict:
    """Return aggregate readiness only; never return source records."""
    path=Path(database_path); db=_ro(path)
    try:
        tables={r["name"] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        counts={t:int(db.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]) for t in ("requests","quotes") if t in tables}
        currency_ok=False
        if "company_profile" in tables:
            cols={r["name"] for r in db.execute("PRAGMA table_info(company_profile)")}
            if "currency" in cols:
                profile=db.execute("SELECT currency FROM company_profile WHERE id=1").fetchone()
                currency_ok=bool(profile and str(profile["currency"] or "").strip())
    finally: db.close()
    required={"requests","quotes","company_profile"}
    if not required<=tables:
        rows=[]
    elif not currency_ok:
        rows=[]
    else:
        rows=extract_price_observations(path)
    items=len({r["item_key"] for r in rows}); requests=len({r["request_id"] for r in rows})
    currencies=sorted({r["currency"] for r in rows})
    blockers=[]
    if not required<=tables: blockers.append("missing_required_workspace_tables")
    if not currency_ok: blockers.append("currency_missing_or_mixed")
    if len(rows)<MIN_BASELINE_ROWS: blockers.append("fewer_than_20_usable_quotes")
    if items<MIN_BASELINE_ITEMS: blockers.append("fewer_than_5_distinct_items")
    if requests<MIN_BASELINE_REQUESTS: blockers.append("fewer_than_10_distinct_purchase_requests")
    model_blockers=(["fewer_than_50_usable_quotes"] if len(rows)<MIN_MODEL_ROWS else [])+(
        ["fewer_than_10_distinct_items"] if items<MIN_MODEL_ITEMS else [])+(
        ["fewer_than_20_distinct_purchase_requests"] if requests<MIN_MODEL_REQUESTS else [])+(
        ["currency_missing_or_mixed"] if not currency_ok else [])
    return {"read_only":True,"source_row_counts":counts,"usable_observations":len(rows),
        "distinct_items":items,"distinct_purchase_requests":requests,"currencies":currencies,
        "ready_for_baseline":not blockers,"ready_for_model":not model_blockers,
        "blocking_reasons":blockers,"model_blocking_reasons":model_blockers}

def audit_all_workspaces(master_db_path=None) -> dict:
    reports=[]
    for tenant in list_active_tenants(master_db_path):
        ref=hashlib.sha256(tenant.encode()).hexdigest()[:10]
        try: reports.append({"workspace_ref":ref,"status":"audited",**audit_price_dataset(resolve_tenant_database(tenant,master_db_path))})
        except DatasetNotReady as exc: reports.append({"workspace_ref":ref,"status":"blocked","blocking_reasons":[str(exc)]})
    return {"dataset":"procurement_price_observations","read_only":True,
        "workspaces_scanned":len(reports),
        "workspaces_ready_for_baseline":sum(bool(r.get("ready_for_baseline")) for r in reports),
        "workspaces_ready_for_model":sum(bool(r.get("ready_for_model")) for r in reports),
        "workspaces":reports,"cross_tenant_training":False}
