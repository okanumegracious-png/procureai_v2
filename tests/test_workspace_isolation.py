from pathlib import Path

import app as dashboard_module
from agentic.intake import SQLiteRequestStore
from procureai_store import connect, reset_database_path, set_database_path


def test_dashboard_and_intake_use_the_active_company_database(tmp_path):
    first_path = tmp_path / "company-one.sqlite3"
    second_path = tmp_path / "company-two.sqlite3"

    first_context = set_database_path(first_path)
    try:
        with dashboard_module.connect() as db:
            db.execute("CREATE TABLE tenant_probe (value TEXT NOT NULL)")
            db.execute("INSERT INTO tenant_probe(value) VALUES('company one')")
        intake = SQLiteRequestStore()
        intake.save("PR-ONE", "draft", __import__("agentic.intake", fromlist=["ProcurementRequest"]).ProcurementRequest(
            description="Company one request", item="Cable", quantity=None
        ))
    finally:
        reset_database_path(first_context)

    second_context = set_database_path(second_path)
    try:
        with connect() as db:
            db.execute("CREATE TABLE tenant_probe (value TEXT NOT NULL)")
            db.execute("INSERT INTO tenant_probe(value) VALUES('company two')")
            assert db.execute("SELECT value FROM tenant_probe").fetchone()[0] == "company two"
            assert db.execute("SELECT COUNT(*) FROM procurement_intake").fetchone()[0] == 0
    finally:
        reset_database_path(second_context)

    first_context = set_database_path(first_path)
    try:
        with connect() as db:
            assert db.execute("SELECT value FROM tenant_probe").fetchone()[0] == "company one"
            assert db.execute("SELECT COUNT(*) FROM procurement_intake").fetchone()[0] == 1
    finally:
        reset_database_path(first_context)


def test_new_company_database_is_initialized_without_seed_suppliers(tmp_path):
    import main

    database_path = tmp_path / "workspaces" / "org_test.sqlite3"
    profile = {
        "company_name": "Example Engineering Ltd",
        "registration_number": "RC 123456",
        "industry": "Industrial engineering",
        "currency": "NGN",
    }

    main._initialize_workspace_database(database_path, profile)

    context = set_database_path(database_path)
    try:
        with connect() as db:
            company = db.execute("SELECT company_name,registration_number,industry,currency FROM company_profile WHERE id=1").fetchone()
            assert tuple(company) == (
                "Example Engineering Ltd", "RC 123456", "Industrial engineering", "NGN"
            )
            assert db.execute("SELECT COUNT(*) FROM suppliers").fetchone()[0] == 0
            assert db.execute("SELECT COUNT(*) FROM requests").fetchone()[0] == 0
            assert db.execute("SELECT COUNT(*) FROM quotes").fetchone()[0] == 0
    finally:
        reset_database_path(context)
