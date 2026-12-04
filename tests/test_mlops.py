from __future__ import annotations
import sqlite3
import pytest
from mlops.baseline import evaluate_group_median_baseline,temporal_split
from mlops.data import audit_price_dataset,extract_price_observations,resolve_tenant_database
from mlops.metrics import promotion_gate,wape

def make_database(path,rows=30,currency="NGN"):
    db=sqlite3.connect(path)
    db.executescript("""
    CREATE TABLE requests(id INTEGER PRIMARY KEY,material TEXT,category TEXT,quantity REAL,unit TEXT);
    CREATE TABLE quotes(id INTEGER PRIMARY KEY,request_id INTEGER,supplier_id INTEGER,unit_price REAL,
      freight REAL,tax_rate REAL,lead_days INTEGER,payment_days INTEGER,note TEXT,created_at TEXT);
    CREATE TABLE company_profile(id INTEGER PRIMARY KEY,currency TEXT);
    """)
    db.execute("INSERT INTO company_profile VALUES(1,?)",(currency,))
    for i in range(rows):
        db.execute("INSERT INTO requests VALUES(?,?,?,?,?)",(i+1,"Industrial Pump" if i%2==0 else "Control Panel","equipment",1,"ea"))
        db.execute("INSERT INTO quotes VALUES(?,?,?,?,?,?,?,?,?,?)",
            (i+1,i+1,(i%3)+1,100+(i%2)*30+i,5,7.5,4,30,"private supplier note",f"2026-01-{(i//3)+1:02d}T10:00:00"))
    db.commit(); db.close()

def test_extract_read_only_and_excludes_pii(tmp_path):
    path=tmp_path/"tenant.sqlite"; make_database(path); before=path.read_bytes()
    rows=extract_price_observations(path)
    assert len(rows)==30 and "note" not in rows[0] and "supplier_id" not in rows[0]
    assert "supplier_name" not in rows[0] and rows[0]["currency"]=="NGN"
    assert path.read_bytes()==before

def test_audit_currency_and_minimum_data(tmp_path):
    path=tmp_path/"tenant.sqlite"; make_database(path,8,"")
    report=audit_price_dataset(path)
    assert report["read_only"] and not report["ready_for_baseline"]
    assert "currency_missing_or_mixed" in report["blocking_reasons"]

def test_split_keeps_all_quotes_for_request_together():
    rows=[]
    for request in range(1,11):
        for quote in range(2):
            rows.append({"quote_id":request*10+quote,"request_id":request,
                "created_at":f"2026-01-{request:02d}","unit_price":100+quote})
    train,test=temporal_split(rows)
    assert {r["request_id"] for r in train}.isdisjoint({r["request_id"] for r in test})
    assert len({r["request_id"] for r in train})==8 and len({r["request_id"] for r in test})==2

def test_group_median_baseline():
    rows=[{"quote_id":i,"request_id":i,"created_at":f"2026-01-{i:02d}",
        "item_key":"pump","category":"equipment","unit":"ea","unit_price":100+(i%4),"currency":"NGN"}
        for i in range(1,11)]
    report=evaluate_group_median_baseline(rows)
    assert report["train_requests"]==8 and report["test_requests"]==2
    assert report["evaluation"]=="chronological_purchase_request_holdout"

def test_metrics_and_zero_baseline_gate():
    assert wape([100,200],[90,210])==pytest.approx(0.0666667)
    assert promotion_gate(.10,.20,.15)["passed"]
    assert not promotion_gate(.18,.20,.15)["passed"]
    assert not promotion_gate(.0,0,.15)["passed"]

def test_tenant_resolution_is_confined_to_workspaces(tmp_path):
    master=tmp_path/"master.sqlite"; root=tmp_path/"workspaces"; root.mkdir()
    tenant=root/"tenant.sqlite3"; make_database(tenant,2)
    db=sqlite3.connect(master)
    db.execute("CREATE TABLE procureai_tenants(tenant_id TEXT,database_path TEXT,status TEXT)")
    db.execute("INSERT INTO procureai_tenants VALUES('tenant-a',?,'active')",(str(tenant),))
    db.commit(); db.close()
    assert resolve_tenant_database("tenant-a",master)==tenant.resolve()
    with pytest.raises(Exception): resolve_tenant_database("tenant-b",master)

def test_missing_schema_fails_closed(tmp_path):
    path=tmp_path/"empty.sqlite"; sqlite3.connect(path).close()
    with pytest.raises(Exception): extract_price_observations(path)

def test_candidate_model_evaluates_on_request_holdout():
    from datetime import datetime,timedelta
    from mlops.model import evaluate_price_candidate
    rows=[]
    start=datetime(2026,1,1)
    for i in range(60):
        item=f"pump model {i%12}"
        stamp=(start+timedelta(days=i)).isoformat()
        rows.append({"quote_id":i+1,"request_id":i+1,"item_key":item,
            "category":"equipment","unit":"ea","quantity":1+(i%5),
            "unit_price":100+(i%12)*4+(i%5)*2,"created_at":stamp,"currency":"NGN"})
    model,report=evaluate_price_candidate(rows)
    assert report["observations"]==60
    assert report["train_quotes"]==48 and report["test_quotes"]==12
    assert report["human_approval_required"] is True
    assert report["production_ready"] is False
    assert "passed" in report["promotion"]
