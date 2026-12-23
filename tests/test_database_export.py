import json
import sqlite3
import zipfile
from pathlib import Path

import database_export


def _make_db(path: Path, ddl: str, rows: tuple = ()):
    path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(path) as db:
        db.execute(ddl)
        if rows:
            db.executemany("INSERT INTO records(value) VALUES(?)", rows)


def test_volume_export_contains_master_tenants_and_evidence(tmp_path, monkeypatch):
    data = tmp_path / "data"
    master = data / "procureai.db"
    workspaces = data / "workspaces"
    tenant_db = workspaces / "org_test.sqlite3"
    _make_db(master, "CREATE TABLE records(value TEXT)")
    _make_db(tenant_db, "CREATE TABLE records(value TEXT)", (("tenant row",),))
    evidence_dir = Path(str(tenant_db) + ".delivery-evidence")
    evidence_dir.mkdir()
    (evidence_dir / "receipt.txt").write_text("evidence bytes", encoding="utf-8")
    with sqlite3.connect(master) as db:
        db.execute("""CREATE TABLE procureai_tenants(
            tenant_id TEXT PRIMARY KEY, company_name TEXT, status TEXT, database_path TEXT
        )""")
        db.execute("INSERT INTO procureai_tenants VALUES(?,?,?,?)",
                   ("org_test", "Test Company", "active", str(tenant_db)))
    monkeypatch.setenv("PROCUREAI_DB_PATH", str(master))
    monkeypatch.setenv("PROCUREAI_WORKSPACES_DIR", str(workspaces))

    archive_path, temp_dir, filename = database_export.create_volume_export()
    try:
        assert filename.startswith("procureai-volume-export-")
        with zipfile.ZipFile(archive_path) as archive:
            assert set(archive.namelist()) == {
                "master.sqlite3", "tenants/org_test.sqlite3",
                "evidence/org_test/receipt.txt", "manifest.json",
            }
            manifest = json.loads(archive.read("manifest.json"))
            assert manifest["database_count"] == 2
            tenant = next(x for x in manifest["databases"] if x["tenant_id"] == "org_test")
            assert tenant["integrity"] == "ok"
            assert tenant["table_counts"]["records"] == 1
            assert tenant["evidence_file_count"] == 1
            assert archive.read("evidence/org_test/receipt.txt") == b"evidence bytes"
        # Exporting must not mutate either source database.
        with sqlite3.connect(master) as db:
            assert db.execute("SELECT COUNT(*) FROM procureai_tenants").fetchone()[0] == 1
        with sqlite3.connect(tenant_db) as db:
            assert db.execute("SELECT value FROM records").fetchone()[0] == "tenant row"
    finally:
        import shutil
        shutil.rmtree(temp_dir, ignore_errors=True)


def test_export_rejects_tenant_path_outside_workspace(tmp_path, monkeypatch):
    data = tmp_path / "data"
    master = data / "procureai.db"
    outside = tmp_path / "outside.sqlite3"
    _make_db(master, "CREATE TABLE records(value TEXT)")
    _make_db(outside, "CREATE TABLE records(value TEXT)")
    with sqlite3.connect(master) as db:
        db.execute("""CREATE TABLE procureai_tenants(
            tenant_id TEXT PRIMARY KEY, company_name TEXT, status TEXT, database_path TEXT
        )""")
        db.execute("INSERT INTO procureai_tenants VALUES(?,?,?,?)",
                   ("org_bad", "Bad", "active", str(outside)))
    monkeypatch.setenv("PROCUREAI_DB_PATH", str(master))
    monkeypatch.setenv("PROCUREAI_WORKSPACES_DIR", str(data / "workspaces"))
    import pytest
    with pytest.raises(RuntimeError, match="invalid database location"):
        database_export.create_volume_export()


def test_download_tokens_are_single_use_and_expire(tmp_path, monkeypatch):
    archive = tmp_path / "audit.zip"
    archive.write_bytes(b"zip")
    temp_dir = tmp_path / "private"
    temp_dir.mkdir()
    now = [100.0]
    monkeypatch.setattr(database_export.time, "monotonic", lambda: now[0])
    token = database_export._issue_download_token(archive, temp_dir, "audit.zip")
    assert len(token) >= 40
    assert database_export._consume_download_token(token) == (
        archive, temp_dir, "audit.zip", 400.0
    )
    assert database_export._consume_download_token(token) is None

    second_dir = tmp_path / "expired-private"
    second_dir.mkdir()
    expired = database_export._issue_download_token(archive, second_dir, "expired.zip")
    now[0] += database_export.DOWNLOAD_TOKEN_TTL_SECONDS + 1
    assert database_export._consume_download_token(expired) is None
    assert not second_dir.exists()


def test_download_token_registry_stores_only_hashes(tmp_path):
    archive = tmp_path / "audit.zip"
    temp_dir = tmp_path / "private"
    temp_dir.mkdir()
    token = database_export._issue_download_token(archive, temp_dir, "audit.zip")
    assert token not in database_export._download_tokens
    assert database_export.hashlib.sha256(token.encode("utf-8")).hexdigest() in database_export._download_tokens
    database_export._consume_download_token(token)
    import shutil
    shutil.rmtree(temp_dir, ignore_errors=True)


def _make_empty_stage1_database(path: Path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(path) as db:
        db.executescript("""
        CREATE TABLE procureai_migrations(migration_key TEXT PRIMARY KEY, applied_at TEXT NOT NULL);
        CREATE TABLE requests(id INTEGER PRIMARY KEY);
        CREATE TABLE quotes(id INTEGER PRIMARY KEY, request_id INTEGER);
        CREATE TABLE orders(id INTEGER PRIMARY KEY, request_id INTEGER);
        CREATE TABLE goods_receipts(id INTEGER PRIMARY KEY, order_id INTEGER);
        CREATE TABLE supplier_invoices(id INTEGER PRIMARY KEY, order_id INTEGER);
        CREATE TABLE supplier_rfq_invites(id INTEGER PRIMARY KEY, request_id INTEGER);
        CREATE TABLE request_items(id INTEGER PRIMARY KEY, source_type TEXT, request_id INTEGER, line_number INTEGER);
        CREATE TABLE rfq_item_scopes(id INTEGER PRIMARY KEY, invitation_id INTEGER, request_item_id INTEGER, scope_status TEXT);
        CREATE TABLE quotation_items(id INTEGER PRIMARY KEY, quote_id INTEGER, request_item_id INTEGER, line_number INTEGER, source_type TEXT);
        CREATE TABLE item_award_decisions(id INTEGER PRIMARY KEY, order_item_id INTEGER, request_item_id INTEGER);
        CREATE TABLE order_items(id INTEGER PRIMARY KEY, source_type TEXT, order_id INTEGER, request_item_id INTEGER, line_number INTEGER);
        CREATE TABLE goods_receipt_items(id INTEGER PRIMARY KEY, receipt_id INTEGER, order_item_id INTEGER, line_number INTEGER);
        CREATE TABLE supplier_invoice_items(id INTEGER PRIMARY KEY, supplier_invoice_id INTEGER, order_item_id INTEGER, line_number INTEGER);
        CREATE TABLE receipt_evidence(id INTEGER PRIMARY KEY, stored_filename TEXT);
        """)
        db.execute(
            "INSERT INTO procureai_migrations VALUES(?,?)",
            (database_export.STAGE1_MIGRATION_KEY, "2026-12-23T00:00:00Z"),
        )


def test_redacted_audit_covers_default_and_registered_tenants_without_mutation(tmp_path, monkeypatch):
    data = tmp_path / "data"
    master = data / "procureai.db"
    workspaces = data / "workspaces"
    tenant_db = workspaces / "org_private.sqlite3"
    _make_empty_stage1_database(master)
    _make_empty_stage1_database(tenant_db)
    with sqlite3.connect(master) as db:
        db.execute("""CREATE TABLE procureai_tenants(
            tenant_id TEXT PRIMARY KEY, company_name TEXT, status TEXT, database_path TEXT
        )""")
        db.execute("INSERT INTO procureai_tenants VALUES(?,?,?,?)",
                   ("org_private", "Private Company Name", "active", str(tenant_db)))
    monkeypatch.setenv("PROCUREAI_DB_PATH", str(master))
    monkeypatch.setenv("PROCUREAI_WORKSPACES_DIR", str(workspaces))

    report = database_export.create_redacted_volume_audit()

    assert report["overall_status"] == "pass"
    assert report["database_count"] == 2
    assert report["registered_non_default_tenant_count"] == 1
    assert all(report["checks"].values())
    assert all(row["migration_applied"] for row in report["databases"])
    assert all(row["required_tables_present"] for row in report["databases"])
    assert all(row["legacy_backfills_complete"] for row in report["databases"])
    serialized = json.dumps(report)
    assert "org_private" not in serialized
    assert "Private Company Name" not in serialized
    with sqlite3.connect(master) as db:
        assert db.execute("SELECT COUNT(*) FROM procureai_tenants").fetchone()[0] == 1
    with sqlite3.connect(tenant_db) as db:
        assert db.execute("SELECT COUNT(*) FROM procureai_migrations").fetchone()[0] == 1


def test_redacted_audit_reports_missing_stage1_migration(tmp_path, monkeypatch):
    data = tmp_path / "data"
    master = data / "procureai.db"
    master.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(master) as db:
        db.execute("""CREATE TABLE procureai_tenants(
            tenant_id TEXT PRIMARY KEY, company_name TEXT, status TEXT, database_path TEXT
        )""")
    monkeypatch.setenv("PROCUREAI_DB_PATH", str(master))
    monkeypatch.setenv("PROCUREAI_WORKSPACES_DIR", str(data / "workspaces"))

    report = database_export.create_redacted_volume_audit()

    assert report["overall_status"] == "attention_required"
    assert report["checks"]["migration_applied_in_every_database"] is False
    assert report["checks"]["all_seven_tables_present_in_every_database"] is False


def test_backfill_coverage_counts_existing_manual_quotation_line_as_covered(tmp_path):
    path = tmp_path / "coverage.sqlite3"
    with sqlite3.connect(path) as db:
        db.executescript("""
        CREATE TABLE requests(id INTEGER PRIMARY KEY);
        CREATE TABLE quotes(id INTEGER PRIMARY KEY, request_id INTEGER);
        CREATE TABLE orders(id INTEGER PRIMARY KEY, request_id INTEGER);
        CREATE TABLE goods_receipts(id INTEGER PRIMARY KEY, order_id INTEGER);
        CREATE TABLE supplier_invoices(id INTEGER PRIMARY KEY, order_id INTEGER);
        CREATE TABLE supplier_rfq_invites(id INTEGER PRIMARY KEY, request_id INTEGER);
        CREATE TABLE request_items(id INTEGER PRIMARY KEY, request_id INTEGER, line_number INTEGER, source_type TEXT);
        CREATE TABLE quotation_items(id INTEGER PRIMARY KEY, quote_id INTEGER, request_item_id INTEGER, line_number INTEGER, source_type TEXT);
        CREATE TABLE order_items(id INTEGER PRIMARY KEY, order_id INTEGER, request_item_id INTEGER, line_number INTEGER, source_type TEXT);
        CREATE TABLE item_award_decisions(id INTEGER PRIMARY KEY, order_item_id INTEGER, request_item_id INTEGER);
        CREATE TABLE goods_receipt_items(id INTEGER PRIMARY KEY, receipt_id INTEGER, order_item_id INTEGER, line_number INTEGER);
        CREATE TABLE supplier_invoice_items(id INTEGER PRIMARY KEY, supplier_invoice_id INTEGER, order_item_id INTEGER, line_number INTEGER);
        CREATE TABLE rfq_item_scopes(id INTEGER PRIMARY KEY, invitation_id INTEGER, request_item_id INTEGER, scope_status TEXT);
        INSERT INTO requests VALUES(1);
        INSERT INTO quotes VALUES(1,1);
        INSERT INTO request_items VALUES(1,1,1,'legacy_backfill');
        INSERT INTO quotation_items VALUES(1,1,1,1,'manual');
        """)
        result = database_export._legacy_backfill_checks(
            db, database_export._table_names(db)
        )
    assert result["quotation_items"] == {
        "expected": 1, "covered": 1, "backfilled": 1, "missing": 0, "complete": True
    }


def test_backfill_coverage_detects_missing_relationship_not_just_row_count(tmp_path):
    path = tmp_path / "coverage.sqlite3"
    with sqlite3.connect(path) as db:
        db.executescript("""
        CREATE TABLE requests(id INTEGER PRIMARY KEY);
        CREATE TABLE quotes(id INTEGER PRIMARY KEY, request_id INTEGER);
        CREATE TABLE orders(id INTEGER PRIMARY KEY, request_id INTEGER);
        CREATE TABLE goods_receipts(id INTEGER PRIMARY KEY, order_id INTEGER);
        CREATE TABLE supplier_invoices(id INTEGER PRIMARY KEY, order_id INTEGER);
        CREATE TABLE supplier_rfq_invites(id INTEGER PRIMARY KEY, request_id INTEGER);
        CREATE TABLE request_items(id INTEGER PRIMARY KEY, request_id INTEGER, line_number INTEGER, source_type TEXT);
        CREATE TABLE quotation_items(id INTEGER PRIMARY KEY, quote_id INTEGER, request_item_id INTEGER, line_number INTEGER, source_type TEXT);
        CREATE TABLE order_items(id INTEGER PRIMARY KEY, order_id INTEGER, request_item_id INTEGER, line_number INTEGER, source_type TEXT);
        CREATE TABLE item_award_decisions(id INTEGER PRIMARY KEY, order_item_id INTEGER, request_item_id INTEGER);
        CREATE TABLE goods_receipt_items(id INTEGER PRIMARY KEY, receipt_id INTEGER, order_item_id INTEGER, line_number INTEGER);
        CREATE TABLE supplier_invoice_items(id INTEGER PRIMARY KEY, supplier_invoice_id INTEGER, order_item_id INTEGER, line_number INTEGER);
        CREATE TABLE rfq_item_scopes(id INTEGER PRIMARY KEY, invitation_id INTEGER, request_item_id INTEGER, scope_status TEXT);
        INSERT INTO requests VALUES(1);
        INSERT INTO quotes VALUES(1,1);
        INSERT INTO request_items VALUES(1,1,1,'legacy_backfill');
        INSERT INTO quotation_items VALUES(1,999,1,1,'legacy_backfill');
        """)
        result = database_export._legacy_backfill_checks(
            db, database_export._table_names(db)
        )
    assert result["quotation_items"]["expected"] == 1
    assert result["quotation_items"]["covered"] == 0
    assert result["quotation_items"]["missing"] == 1
    assert result["quotation_items"]["complete"] is False


def _prepare_legacy_tenant_for_migration(tmp_path, monkeypatch, with_receipt_invoice=False):
    # These focused fixtures contain one registered tenant; production is
    # deliberately configured to require all four registered tenant databases.
    monkeypatch.setattr(database_export, "EXPECTED_REGISTERED_TENANT_DATABASES", 1)
    import app as dashboard_module
    import main as main_module
    import procureai_store as shared_store

    master = tmp_path / "data" / "procureai.db"
    tenant_root = tmp_path / "data" / "workspaces"
    tenant = tenant_root / "tenant_legacy.sqlite3"
    monkeypatch.setenv("PROCUREAI_DB_PATH", str(master))
    monkeypatch.setenv("PROCUREAI_WORKSPACES_DIR", str(tenant_root))
    monkeypatch.setattr(dashboard_module, "DB", master)
    monkeypatch.setattr(shared_store, "DB_PATH", master)

    main_module._initialize_workspace_database(tenant, {
        "company_name": "Private Test Workspace",
        "registration_number": "",
        "industry": "test",
        "currency": "NGN",
    })
    token = shared_store.set_database_path(tenant)
    try:
        with dashboard_module.connect() as db:
            supplier_id = db.execute(
                "INSERT INTO suppliers(name,city,rating,on_time,contact,status) VALUES('Test supplier','Test',0,0,'','Active')"
            ).lastrowid
            request_id = db.execute(
                """INSERT INTO requests(code,material,category,quantity,unit,site,required_by,
                   priority,status,created_at,additional_information)
                   VALUES('PR-PLAN-01','Test item','General',2,'units','Test site','2027-01-30',
                   'Normal','Open','2026-12-23','Test specification')"""
            ).lastrowid
            quote_id = db.execute(
                """INSERT INTO quotes(supplier_id,request_id,unit_price,freight,tax_rate,
                   lead_days,payment_days,note,created_at)
                   VALUES(?,?,100,0,0,5,30,'test','2026-12-23')""",
                (supplier_id, request_id),
            ).lastrowid
            db.execute(
                """INSERT INTO orders(code,supplier_id,request_id,quantity,unit_price,freight,
                   tax,total,status,required_by,created_at,decision_note,quote_id,analysis_estimate,
                   lead_days,payment_days)
                   VALUES('PO-PLAN-01',?,?,2,100,0,0,200,'Approved','2027-01-30',
                   '2026-12-23','test',?,200,5,30)""",
                (supplier_id, request_id, quote_id),
            )
            # Remove both additive layers to model the four older tenant
            # databases. Keep the dashboard's canonical request/quote/order
            # records intact; the maintenance flow must rebuild only additive
            # lifecycle and line-item structures.
            for table in (
                "item_award_decisions", "supplier_invoice_items", "goods_receipt_items",
                "order_items", "quotation_items", "rfq_item_scopes", "request_items",
                "procurement_lifecycle_events", "supplier_invoice_approvals",
                "invoice_reconciliations", "receipt_evidence", "goods_receipts",
                "supplier_invoices", "award_explanations",
                "quotation_evaluation_criteria", "quotation_evaluations",
            ):
                db.execute(f'DROP TABLE IF EXISTS "{table}"')
            db.execute(
                "DELETE FROM procureai_migrations WHERE migration_key=?",
                (database_export.STAGE1_MIGRATION_KEY,),
            )
            if with_receipt_invoice:
                order_id = db.execute("SELECT id FROM orders LIMIT 1").fetchone()[0]
                db.execute("""CREATE TABLE goods_receipts(
                    id INTEGER PRIMARY KEY AUTOINCREMENT, order_id INTEGER NOT NULL,
                    receipt_number TEXT NOT NULL UNIQUE, delivery_date TEXT NOT NULL,
                    received_by TEXT NOT NULL, delivery_note_number TEXT NOT NULL DEFAULT '',
                    condition TEXT NOT NULL, notes TEXT NOT NULL DEFAULT '',
                    quantity_received REAL NOT NULL, accepted_quantity REAL NOT NULL,
                    quantity_variance REAL NOT NULL, created_by TEXT NOT NULL, created_at TEXT NOT NULL)""")
                db.execute("""CREATE TABLE supplier_invoices(
                    id INTEGER PRIMARY KEY AUTOINCREMENT, order_id INTEGER NOT NULL,
                    invoice_number TEXT NOT NULL, invoice_date TEXT NOT NULL, due_date TEXT NOT NULL,
                    amount REAL NOT NULL, currency TEXT NOT NULL DEFAULT 'NGN',
                    notes TEXT NOT NULL DEFAULT '', status TEXT NOT NULL DEFAULT 'received',
                    created_by TEXT NOT NULL, created_at TEXT NOT NULL, UNIQUE(order_id,invoice_number))""")
                db.execute("""INSERT INTO goods_receipts
                    (order_id,receipt_number,delivery_date,received_by,condition,
                     quantity_received,accepted_quantity,quantity_variance,created_by,created_at)
                    VALUES(?,?,?,?,?,?,?,?,?,?)""",
                    (order_id, "GR-LEGACY-01", "2026-12-20", "Storekeeper", "intact",
                     2, 2, 0, "legacy", "2026-12-20"))
                db.execute("""INSERT INTO supplier_invoices
                    (order_id,invoice_number,invoice_date,due_date,amount,currency,created_by,created_at)
                    VALUES(?,?,?,?,?,?,?,?)""",
                    (order_id, "INV-LEGACY-01", "2026-12-21", "2027-01-20",
                     200, "NGN", "legacy", "2026-12-21"))
    finally:
        shared_store.reset_database_path(token)

    master.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(master) as db:
        db.execute("""CREATE TABLE procureai_tenants(
            tenant_id TEXT PRIMARY KEY, company_name TEXT, status TEXT, database_path TEXT
        )""")
        db.execute("INSERT INTO procureai_tenants VALUES(?,?,?,?)",
                   ("tenant_legacy", "Private Test Workspace", "active", str(tenant)))
    return master, tenant


def test_tenant_migration_plan_simulates_without_mutating_live_database(tmp_path, monkeypatch):
    master, tenant = _prepare_legacy_tenant_for_migration(tmp_path, monkeypatch)
    before = tenant.read_bytes()

    report = database_export.create_tenant_migration_plan()

    assert report["all_tenants_ready"] is True
    assert report["execution_performed"] is False
    assert report["tenant_database_count"] == 1
    assert report["databases"][0]["status"] == "ready"
    assert report["databases"][0]["existing_header_counts_preserved"] is True
    assert report["databases"][0]["existing_records_preserved"] is True
    assert report["databases"][0]["lifecycle_tables_present"] is True
    assert report["databases"][0]["stage1_tables_present"] is True
    assert report["databases"][0]["lifecycle_coverage"]["award_explanation_coverage_complete"] is True
    assert tenant.read_bytes() == before
    with sqlite3.connect(tenant) as db:
        names = {row[0] for row in db.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        )}
        assert "request_items" not in names
        assert "award_explanations" not in names
        assert "goods_receipts" not in names
        assert "supplier_invoices" not in names
        assert db.execute(
            "SELECT 1 FROM procureai_migrations WHERE migration_key=?",
            (database_export.STAGE1_MIGRATION_KEY,),
        ).fetchone() is None


def test_tenant_migration_execution_is_explicit_idempotent_and_preserves_headers(tmp_path, monkeypatch):
    _master, tenant = _prepare_legacy_tenant_for_migration(tmp_path, monkeypatch)
    import pytest

    with pytest.raises(ValueError, match="confirmation"):
        database_export.execute_tenant_migrations("")

    first = database_export.execute_tenant_migrations("MIGRATE_REGISTERED_TENANTS_STAGE1")
    second = database_export.execute_tenant_migrations("MIGRATE_REGISTERED_TENANTS_STAGE1")

    assert first["all_tenants_migrated"] is True
    assert second["all_tenants_migrated"] is True
    assert first["databases"][0]["lifecycle_tables_present"] is True
    assert first["databases"][0]["stage1_tables_present"] is True
    assert first["databases"][0]["existing_records_preserved"] is True
    with sqlite3.connect(tenant) as db:
        assert db.execute("SELECT COUNT(*) FROM requests").fetchone()[0] == 1
        assert db.execute("SELECT COUNT(*) FROM quotes").fetchone()[0] == 1
        assert db.execute("SELECT COUNT(*) FROM orders").fetchone()[0] == 1
        assert db.execute("SELECT COUNT(*) FROM request_items").fetchone()[0] == 1
        assert db.execute("SELECT COUNT(*) FROM quotation_items").fetchone()[0] == 1
        assert db.execute("SELECT COUNT(*) FROM order_items").fetchone()[0] == 1
        assert db.execute("SELECT COUNT(*) FROM item_award_decisions").fetchone()[0] == 1
        rationale, snapshot = db.execute(
            "SELECT buyer_rationale,system_json FROM award_explanations WHERE order_id=(SELECT id FROM orders LIMIT 1)"
        ).fetchone()
        assert rationale == ""
        historical = json.loads(snapshot)
        assert historical["source"] == "historical_record_reconstruction"
        assert "does not infer undocumented award reasoning" in historical["limitation"]
        assert db.execute("SELECT COUNT(*) FROM goods_receipts").fetchone()[0] == 0
        assert db.execute("SELECT COUNT(*) FROM supplier_invoices").fetchone()[0] == 0
        assert db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []

def test_migration_schema_preflight_reports_missing_tables_and_columns(tmp_path):
    path = tmp_path / "schema-contract.sqlite3"
    with sqlite3.connect(path) as db:
        db.executescript("""
        CREATE TABLE requests(id INTEGER PRIMARY KEY, code TEXT);
        CREATE TABLE quotes(id INTEGER PRIMARY KEY, request_id INTEGER);
        """)
        result = database_export._migration_schema_preflight(db)
    assert result["status"] == "blocked"
    assert any(item["table"] == "orders" for item in result["missing_tables"])
    assert "award_explanations" in result["lifecycle_tables_to_create"]
    request_columns = next(item for item in result["missing_columns"] if item["table"] == "requests")
    assert "material" in request_columns["columns"]
    assert request_columns["required_by"] == "lifecycle and Stage 1 prerequisite: requests source columns"


def test_tenant_plan_reports_schema_blockers_without_mutating_tenant(tmp_path, monkeypatch):
    _master, tenant = _prepare_legacy_tenant_for_migration(tmp_path, monkeypatch)
    with sqlite3.connect(tenant) as db:
        db.execute("DROP TABLE IF EXISTS award_explanations")
        db.execute("ALTER TABLE quotes DROP COLUMN payment_days")
    before = tenant.read_bytes()

    report = database_export.create_tenant_migration_plan()

    assert report["execution_performed"] is False
    assert report["all_tenants_ready"] is False
    result = report["databases"][0]
    assert result["status"] == "blocked"
    assert result["reason"] == "SchemaPrerequisiteError"
    assert "award_explanations" in result["schema_preflight"]["lifecycle_tables_to_create"]
    quote_columns = next(item for item in result["schema_preflight"]["missing_columns"] if item["table"] == "quotes")
    assert "payment_days" in quote_columns["columns"]
    assert tenant.read_bytes() == before
    serialized = json.dumps(report)
    assert str(tenant) not in serialized
    assert "Private Test Workspace" not in serialized


def test_safe_sqlite_diagnostic_withholds_unrecognized_details():
    error = sqlite3.OperationalError("unable to open database file /private/customer/path")
    diagnostic = database_export._safe_sqlite_diagnostic(error)
    assert diagnostic["diagnostic_message"] == "SQLite operation failed; details withheld"
    assert "/private/customer/path" not in json.dumps(diagnostic)



def test_combined_plan_backfills_existing_receipts_and_invoices_without_changing_headers(tmp_path, monkeypatch):
    _master, tenant = _prepare_legacy_tenant_for_migration(
        tmp_path, monkeypatch, with_receipt_invoice=True
    )
    before = tenant.read_bytes()

    report = database_export.create_tenant_migration_plan()

    assert report["all_tenants_ready"] is True
    row = report["databases"][0]
    assert row["legacy_backfills"]["goods_receipt_items"] == {
        "expected": 1, "covered": 1, "backfilled": 1, "missing": 0, "complete": True
    }
    assert row["legacy_backfills"]["supplier_invoice_items"] == {
        "expected": 1, "covered": 1, "backfilled": 1, "missing": 0, "complete": True
    }
    assert row["existing_records_preserved"] is True
    assert tenant.read_bytes() == before


def test_existing_partial_lifecycle_table_blocks_snapshot_preflight(tmp_path, monkeypatch):
    _master, tenant = _prepare_legacy_tenant_for_migration(tmp_path, monkeypatch)
    with sqlite3.connect(tenant) as db:
        db.execute("CREATE TABLE award_explanations(order_id INTEGER PRIMARY KEY)")
    before = tenant.read_bytes()

    report = database_export.create_tenant_migration_plan()

    assert report["all_tenants_ready"] is False
    result = report["databases"][0]
    assert result["status"] == "blocked"
    blocker = next(item for item in result["schema_preflight"]["missing_columns"]
                   if item["table"] == "award_explanations")
    assert "buyer_rationale" in blocker["columns"]
    assert tenant.read_bytes() == before


def test_tenant_plan_requires_all_four_registered_tenants(tmp_path, monkeypatch):
    _master, _tenant = _prepare_legacy_tenant_for_migration(tmp_path, monkeypatch)
    monkeypatch.setattr(database_export, "EXPECTED_REGISTERED_TENANT_DATABASES", 4)

    report = database_export.create_tenant_migration_plan()

    assert report["tenant_database_count"] == 1
    assert report["expected_tenant_database_count"] == 4
    assert report["all_tenants_ready"] is False
    assert report["execution_performed"] is False


def test_receipt_and_invoice_coverage_counts_orphan_headers_as_missing(tmp_path, monkeypatch):
    _master, tenant = _prepare_legacy_tenant_for_migration(
        tmp_path, monkeypatch, with_receipt_invoice=True
    )
    with sqlite3.connect(tenant) as db:
        db.execute("UPDATE goods_receipts SET order_id=999")
        db.execute("UPDATE supplier_invoices SET order_id=999")
        db.execute("CREATE TABLE order_items(id INTEGER PRIMARY KEY, order_id INTEGER, line_number INTEGER)")
        db.execute("CREATE TABLE goods_receipt_items(id INTEGER PRIMARY KEY, receipt_id INTEGER, order_item_id INTEGER, line_number INTEGER)")
        db.execute("CREATE TABLE supplier_invoice_items(id INTEGER PRIMARY KEY, supplier_invoice_id INTEGER, order_item_id INTEGER, line_number INTEGER)")
        result = database_export._legacy_backfill_checks(db, database_export._table_names(db))

    assert result["goods_receipt_items"]["expected"] == 1
    assert result["goods_receipt_items"]["covered"] == 0
    assert result["goods_receipt_items"]["complete"] is False
    assert result["supplier_invoice_items"]["expected"] == 1
    assert result["supplier_invoice_items"]["covered"] == 0
    assert result["supplier_invoice_items"]["complete"] is False


def test_execution_refuses_to_start_when_four_registered_tenants_are_not_present(tmp_path, monkeypatch):
    _master, tenant = _prepare_legacy_tenant_for_migration(tmp_path, monkeypatch)
    monkeypatch.setattr(database_export, "EXPECTED_REGISTERED_TENANT_DATABASES", 4)
    with sqlite3.connect(tenant) as db:
        before_counts = {
            table: db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            for table in ("requests", "quotes", "orders")
        }
        before_tables = database_export._table_names(db)

    report = database_export.execute_tenant_migrations(
        "MIGRATE_REGISTERED_TENANTS_STAGE1"
    )

    assert report["tenant_database_count"] == 1
    assert report["expected_tenant_database_count"] == 4
    assert report["execution_performed"] is False
    assert report["preflight_passed_for_every_tenant"] is False
    assert report["all_tenants_migrated"] is False
    with sqlite3.connect(tenant) as db:
        after_counts = {
            table: db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            for table in ("requests", "quotes", "orders")
        }
        after_tables = database_export._table_names(db)
        assert after_counts == before_counts
        assert after_tables == before_tables
        assert database_export.STAGE1_MIGRATION_KEY not in {
            row[0] for row in db.execute("SELECT migration_key FROM procureai_migrations")
        }


def test_execution_does_not_modify_any_tenant_when_one_preflight_is_blocked(tmp_path, monkeypatch):
    _master, tenant = _prepare_legacy_tenant_for_migration(tmp_path, monkeypatch)
    with sqlite3.connect(tenant) as db:
        db.execute("ALTER TABLE quotes DROP COLUMN payment_days")
    before = tenant.read_bytes()

    report = database_export.execute_tenant_migrations(
        "MIGRATE_REGISTERED_TENANTS_STAGE1"
    )

    assert report["execution_performed"] is False
    assert report["preflight_passed_for_every_tenant"] is False
    assert report["databases"][0]["status"] == "blocked"
    assert tenant.read_bytes() == before


def test_safe_sql_operation_reports_created_schema_object_without_values():
    assert database_export._safe_sql_operation(
        "CREATE TABLE IF NOT EXISTS award_explanations(order_id INTEGER)"
    ) == "CREATE award_explanations"
    assert database_export._safe_sql_operation(
        "CREATE INDEX IF NOT EXISTS idx_goods_receipts_order ON goods_receipts(order_id)"
    ) == "CREATE idx_goods_receipts_order"
    assert database_export._safe_sql_operation(
        "ALTER TABLE supplier_invoices ADD COLUMN quantity_billed REAL"
    ) == "ALTER supplier_invoices"


def test_lifecycle_prerequisite_does_not_commit_callers_transaction(tmp_path, monkeypatch):
    _master, tenant = _prepare_legacy_tenant_for_migration(tmp_path, monkeypatch)
    with sqlite3.connect(tenant) as db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN IMMEDIATE")
        database_export.initialize_lifecycle_schema(db)
        assert db.in_transaction
        db.rollback()

    with sqlite3.connect(tenant) as db:
        tables = database_export._table_names(db)
        assert "award_explanations" not in tables
        assert "goods_receipts" not in tables
        assert "supplier_invoices" not in tables


def test_missing_legacy_quote_technical_status_is_recorded_as_unknown(tmp_path, monkeypatch):
    _master, tenant = _prepare_legacy_tenant_for_migration(tmp_path, monkeypatch)
    with sqlite3.connect(tenant) as db:
        db.execute("ALTER TABLE quotes DROP COLUMN technical_status")
    before = tenant.read_bytes()

    report = database_export.create_tenant_migration_plan()

    assert report["all_tenants_ready"] is True
    optional_missing = report["databases"][0]["schema_preflight"]["optional_source_columns_missing"]
    assert {"table": "quotes", "column": "technical_status", "fallback": "unknown"} in optional_missing
    assert tenant.read_bytes() == before


def test_historical_award_reconstruction_uses_unknown_when_technical_status_is_absent(tmp_path, monkeypatch):
    _master, tenant = _prepare_legacy_tenant_for_migration(tmp_path, monkeypatch)
    with sqlite3.connect(tenant) as db:
        db.execute("ALTER TABLE quotes DROP COLUMN technical_status")

    report = database_export.execute_tenant_migrations(
        "MIGRATE_REGISTERED_TENANTS_STAGE1"
    )

    assert report["all_tenants_migrated"] is True
    with sqlite3.connect(tenant) as db:
        snapshot = db.execute(
            "SELECT system_json FROM award_explanations WHERE order_id=(SELECT id FROM orders LIMIT 1)"
        ).fetchone()[0]
    assert json.loads(snapshot)["technical_status"] == "unknown"


def test_combined_migration_is_idempotent_when_stage1_marker_is_missing(tmp_path, monkeypatch):
    _master, tenant = _prepare_legacy_tenant_for_migration(
        tmp_path, monkeypatch, with_receipt_invoice=True
    )
    first = database_export.execute_tenant_migrations(
        "MIGRATE_REGISTERED_TENANTS_STAGE1"
    )
    assert first["all_tenants_migrated"] is True
    with sqlite3.connect(tenant) as db:
        before = {
            table: db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            for table in (
                "request_items", "quotation_items", "order_items",
                "item_award_decisions", "goods_receipt_items",
                "supplier_invoice_items",
            )
        }
        db.execute(
            "DELETE FROM procureai_migrations WHERE migration_key=?",
            (database_export.STAGE1_MIGRATION_KEY,),
        )

    second = database_export.execute_tenant_migrations(
        "MIGRATE_REGISTERED_TENANTS_STAGE1"
    )

    assert second["all_tenants_migrated"] is True
    with sqlite3.connect(tenant) as db:
        after = {
            table: db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            for table in before
        }
    assert after == before


def test_redacted_volume_audit_route_is_registered_and_admin_protected(monkeypatch):
    from fastapi import HTTPException
    from starlette.requests import Request

    route = next(
        route for route in database_export.router.routes
        if getattr(route, "path", None) == "/api/admin/maintenance/volume-audit"
    )
    assert route.endpoint.__name__ == "run_redacted_volume_audit"
    assert route.dependant.query_params == []

    scope = {
        "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1",
        "method": "POST", "scheme": "https",
        "path": "/api/admin/maintenance/volume-audit", "raw_path": b"/api/admin/maintenance/volume-audit",
        "query_string": b"", "headers": [], "client": ("testclient", 123),
        "server": ("testserver", 443),
    }
    request = Request(scope)
    request.state.auth_tenant_id = "default"
    request.state.auth_role = "admin"
    expected = {"overall_status": "pass", "database_count": 5, "checks": {}}
    monkeypatch.setattr(database_export, "create_redacted_volume_audit", lambda: expected)

    response = database_export.run_redacted_volume_audit(request)
    assert response.status_code == 200
    assert json.loads(response.body) == expected
    assert response.headers["cache-control"] == "no-store"

    request.state.auth_role = "member"
    try:
        database_export.run_redacted_volume_audit(request)
    except HTTPException as exc:
        assert exc.status_code == 403
    else:
        raise AssertionError("Non-admin request must be rejected")
