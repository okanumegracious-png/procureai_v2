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
