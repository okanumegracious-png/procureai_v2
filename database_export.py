"""Authenticated, point-in-time export of ProcureAI SQLite workspaces and evidence."""
from __future__ import annotations

import json
import os
import re
import shutil
import sqlite3
import tempfile
import zipfile
import hashlib
import secrets
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from starlette.background import BackgroundTask

from procureai_store import get_default_database_path

router = APIRouter()
MAX_ARCHIVE_BYTES = 2 * 1024 * 1024 * 1024


def _workspace_root() -> Path:
    configured = os.getenv("PROCUREAI_WORKSPACES_DIR", "").strip()
    return Path(configured).expanduser().resolve() if configured else (get_default_database_path().parent / "workspaces").resolve()


def _safe_tenant_filename(tenant_id: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", tenant_id):
        raise RuntimeError("A registered tenant has an unsafe identifier")
    return f"tenants/{tenant_id}.sqlite3"


def _snapshot_database(source_path: Path, destination: Path) -> dict:
    if not source_path.is_file():
        raise RuntimeError(f"A registered database is missing: {source_path.name}")
    destination.parent.mkdir(parents=True, exist_ok=True)
    uri = source_path.resolve().as_uri() + "?mode=ro"
    with sqlite3.connect(uri, uri=True, timeout=30) as source, sqlite3.connect(str(destination), timeout=30) as target:
        source.backup(target)
        integrity_row = target.execute("PRAGMA integrity_check").fetchone()
        integrity = integrity_row[0] if integrity_row else "missing result"
        fk_violations = target.execute("PRAGMA foreign_key_check").fetchall()
        tables = target.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name").fetchall()
        counts = {}
        for (table_name,) in tables:
            quoted = '"' + table_name.replace('"', '""') + '"'
            counts[table_name] = int(target.execute(f"SELECT COUNT(*) FROM {quoted}").fetchone()[0])
    if integrity != "ok":
        raise RuntimeError(f"SQLite integrity check failed for {source_path.name}")
    return {
        "integrity": integrity,
        "foreign_key_violation_count": len(fk_violations),
        "table_count": len(tables),
        "table_counts": counts,
        "size_bytes": destination.stat().st_size,
    }


def create_volume_export() -> tuple[Path, Path, str]:
    """Create an archive in a private temp directory; never write to the live volume."""
    master_path = get_default_database_path()
    temp_dir = Path(tempfile.mkdtemp(prefix="procureai-volume-export-"))
    os.chmod(temp_dir, 0o700)
    work_dir = temp_dir / "snapshot"
    work_dir.mkdir(mode=0o700)
    archive_path = temp_dir / "procureai-volume-export.zip"
    try:
        master_snapshot = work_dir / "master.sqlite3"
        master_info = _snapshot_database(master_path, master_snapshot)
        with sqlite3.connect(f"file:{master_snapshot}?mode=ro", uri=True, timeout=30) as master:
            master.row_factory = sqlite3.Row
            table_exists = master.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='procureai_tenants'").fetchone()
            if not table_exists:
                raise RuntimeError("Tenant registry is missing from the master database")
            tenants = master.execute("SELECT tenant_id,company_name,status,database_path FROM procureai_tenants ORDER BY tenant_id").fetchall()

        entries = [{
            "tenant_id": "default", "status": "default", "archive_path": "master.sqlite3",
            **master_info, "evidence_file_count": 0,
        }]
        evidence_sources = [(master_path, "default")]
        with zipfile.ZipFile(archive_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=3) as archive:
            archive.write(master_snapshot, "master.sqlite3")
            for tenant in tenants:
                tenant_id = str(tenant["tenant_id"])
                raw_path = Path(str(tenant["database_path"])).expanduser()
                source_path = raw_path.resolve()
                if tenant_id == "default":
                    if source_path != master_path.resolve():
                        raise RuntimeError("Default tenant database path does not match the master database")
                    continue
                root = _workspace_root()
                if root not in source_path.parents or source_path.suffix not in (".db", ".sqlite3"):
                    raise RuntimeError(f"Tenant {tenant_id} has an invalid database location")
                relative_name = _safe_tenant_filename(tenant_id)
                snapshot_path = work_dir / relative_name
                info = _snapshot_database(source_path, snapshot_path)
                archive.write(snapshot_path, relative_name)
                entries.append({
                    "tenant_id": tenant_id, "status": str(tenant["status"]),
                    "company_name": str(tenant["company_name"]), "archive_path": relative_name,
                    **info, "evidence_file_count": 0,
                })
                evidence_sources.append((source_path, tenant_id))

            # Evidence is stored beside each SQLite file in a sibling .delivery-evidence directory.
            for source_path, tenant_id in evidence_sources:
                evidence_root = Path(str(source_path) + ".delivery-evidence")
                if not evidence_root.exists():
                    continue
                if evidence_root.is_symlink() or not evidence_root.is_dir():
                    raise RuntimeError(f"Evidence storage for {tenant_id} is not a regular directory")
                for evidence_file in sorted(evidence_root.rglob("*")):
                    if evidence_file.is_symlink():
                        continue
                    if not evidence_file.is_file():
                        continue
                    resolved = evidence_file.resolve()
                    if evidence_root.resolve() not in resolved.parents:
                        raise RuntimeError(f"Evidence path escaped its workspace for {tenant_id}")
                    relative = resolved.relative_to(evidence_root.resolve())
                    archive_name = f"evidence/{tenant_id}/{relative.as_posix()}"
                    archive.write(resolved, archive_name)
                    next(entry for entry in entries if entry["tenant_id"] == tenant_id)["evidence_file_count"] += 1

            manifest = {
                "format": "procureai-volume-export-v1",
                "created_at": datetime.now(timezone.utc).isoformat(),
                "database_count": len(entries),
                "tenant_count": len(tenants),
                "databases": entries,
                "notes": [
                    "Each SQLite database was copied using SQLite's online backup API.",
                    "Evidence files are copied from each database's .delivery-evidence directory.",
                    "Foreign-key violations are reported, not repaired, by this export.",
                    "Secrets and environment variables are not included.",
                ],
            }
            archive.writestr("manifest.json", json.dumps(manifest, indent=2, sort_keys=True))
        if archive_path.stat().st_size > MAX_ARCHIVE_BYTES:
            raise RuntimeError("Export exceeds the configured 2 GiB archive limit")
        os.chmod(archive_path, 0o600)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        return archive_path, temp_dir, f"procureai-volume-export-{stamp}.zip"
    except Exception:
        shutil.rmtree(temp_dir, ignore_errors=True)
        raise


# Tickets are process-local, short-lived and single-use. Production currently runs
# one Railway replica; a restart invalidates outstanding tickets rather than exposing
# a durable download URL. Only token hashes are retained in memory.
DOWNLOAD_TOKEN_TTL_SECONDS = 300
_download_tokens: dict[str, tuple[Path, Path, str, float]] = {}
_download_tokens_lock = threading.Lock()


def _purge_expired_download_tokens(now: float | None = None) -> None:
    current = time.monotonic() if now is None else now
    expired = []
    for digest, record in list(_download_tokens.items()):
        if record[3] <= current:
            expired.append(_download_tokens.pop(digest))
    for _, temp_dir, _, _ in expired:
        shutil.rmtree(temp_dir, ignore_errors=True)


def _issue_download_token(archive_path: Path, temp_dir: Path, filename: str) -> str:
    token = secrets.token_urlsafe(32)
    digest = hashlib.sha256(token.encode("utf-8")).hexdigest()
    with _download_tokens_lock:
        _purge_expired_download_tokens()
        _download_tokens[digest] = (archive_path, temp_dir, filename, time.monotonic() + DOWNLOAD_TOKEN_TTL_SECONDS)
    return token


def _consume_download_token(token: str):
    digest = hashlib.sha256(token.encode("utf-8")).hexdigest()
    with _download_tokens_lock:
        _purge_expired_download_tokens()
        return _download_tokens.pop(digest, None)


def _is_default_workspace_admin(request: Request) -> bool:
    return (
        getattr(request.state, "auth_tenant_id", None) == "default"
        and getattr(request.state, "auth_role", None) == "admin"
    )


@router.post("/api/admin/maintenance/volume-export")
def create_volume_export_download(request: Request):
    # POST is protected by the application's session and CSRF middleware.
    if not _is_default_workspace_admin(request):
        raise HTTPException(status_code=403, detail="Only the default workspace administrator can export the full volume.")
    try:
        archive_path, temp_dir, filename = create_volume_export()
        token = _issue_download_token(archive_path, temp_dir, filename)
    except (OSError, sqlite3.Error, RuntimeError, ValueError) as exc:
        raise HTTPException(status_code=503, detail=f"Volume export could not be completed: {type(exc).__name__}")
    return JSONResponse(
        {"download_url": f"/api/admin/maintenance/volume-export/{token}",
         "filename": filename, "expires_in_seconds": DOWNLOAD_TOKEN_TTL_SECONDS},
        headers={"Cache-Control": "no-store", "Pragma": "no-cache"},
    )


@router.get("/api/admin/maintenance/volume-export/{token}")
def download_volume_export_token(token: str, request: Request):
    # The one-time ticket is an additional authorization layer; the active
    # default-workspace admin session is checked again on the native GET.
    if not _is_default_workspace_admin(request):
        raise HTTPException(status_code=403, detail="Only the default workspace administrator can download the full volume.")
    if not re.fullmatch(r"[A-Za-z0-9_-]{40,100}", token):
        raise HTTPException(status_code=404, detail="This export link is invalid or has expired.")
    record = _consume_download_token(token)
    if record is None:
        raise HTTPException(status_code=404, detail="This export link is invalid, expired or already used.")
    archive_path, temp_dir, filename, _expires_at = record
    if not archive_path.is_file():
        shutil.rmtree(temp_dir, ignore_errors=True)
        raise HTTPException(status_code=410, detail="This export archive is no longer available.")
    return FileResponse(
        archive_path, media_type="application/zip", filename=filename,
        headers={"Cache-Control": "no-store", "Pragma": "no-cache",
                 "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer"},
        background=BackgroundTask(shutil.rmtree, temp_dir, ignore_errors=True),
    )


# Stage 1 audit is deliberately a compact, redacted report. It operates on
# private SQLite online-backup snapshots and never returns procurement rows,
# company names, database paths, evidence filenames, or document contents.
STAGE1_MIGRATION_KEY = "2026-12-23-multiline-procurement-stage-1"
STAGE1_TABLES = (
    "request_items", "rfq_item_scopes", "quotation_items",
    "item_award_decisions", "order_items", "goods_receipt_items",
    "supplier_invoice_items",
)


def _table_names(db: sqlite3.Connection) -> set[str]:
    return {str(row[0]) for row in db.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
    ).fetchall()}


def _count(db: sqlite3.Connection, table: str) -> int:
    quoted = '"' + table.replace('"', '""') + '"'
    return int(db.execute(f"SELECT COUNT(*) FROM {quoted}").fetchone()[0])


def _legacy_backfill_checks(db: sqlite3.Connection, tables: set[str]) -> dict:
    # Expected counts are derived only from legacy header rows with the parent
    # records needed by the migration. Actual counts include only rows marked
    # legacy_backfill (or award rows linked to a legacy order line).
    definitions = {
        "request_items": (
            "SELECT COUNT(*) FROM requests",
            "SELECT COUNT(*) FROM request_items WHERE source_type='legacy_backfill'",
        ),
        "quotation_items": (
            "SELECT COUNT(*) FROM quotes q JOIN requests r ON r.id=q.request_id "
            "JOIN request_items ri ON ri.request_id=r.id AND ri.line_number=1",
            "SELECT COUNT(*) FROM quotation_items WHERE source_type='legacy_backfill'",
        ),
        "order_items": (
            "SELECT COUNT(*) FROM orders o JOIN requests r ON r.id=o.request_id "
            "JOIN request_items ri ON ri.request_id=r.id AND ri.line_number=1",
            "SELECT COUNT(*) FROM order_items WHERE source_type='legacy_backfill'",
        ),
        "item_award_decisions": (
            "SELECT COUNT(*) FROM orders o JOIN requests r ON r.id=o.request_id "
            "JOIN request_items ri ON ri.request_id=r.id AND ri.line_number=1",
            "SELECT COUNT(*) FROM item_award_decisions d JOIN order_items oi ON oi.id=d.order_item_id "
            "WHERE oi.source_type='legacy_backfill'",
        ),
        "goods_receipt_items": (
            "SELECT COUNT(*) FROM goods_receipts gr JOIN order_items oi "
            "ON oi.order_id=gr.order_id AND oi.line_number=1 "
            "WHERE oi.source_type='legacy_backfill'",
            "SELECT COUNT(*) FROM goods_receipt_items gri JOIN order_items oi "
            "ON oi.id=gri.order_item_id WHERE oi.source_type='legacy_backfill'",
        ),
        "supplier_invoice_items": (
            "SELECT COUNT(*) FROM supplier_invoices si JOIN order_items oi "
            "ON oi.order_id=si.order_id AND oi.line_number=1 "
            "WHERE oi.source_type='legacy_backfill'",
            "SELECT COUNT(*) FROM supplier_invoice_items WHERE source_type='legacy_backfill'",
        ),
        "rfq_item_scopes": (
            "SELECT COUNT(*) FROM supplier_rfq_invites i JOIN request_items ri "
            "ON ri.request_id=i.request_id",
            "SELECT COUNT(*) FROM rfq_item_scopes WHERE scope_status='included'",
        ),
    }
    result = {}
    for table, (expected_sql, actual_sql) in definitions.items():
        if table not in tables:
            result[table] = {"expected": None, "backfilled": None, "complete": False}
            continue
        if table == "rfq_item_scopes" and "supplier_rfq_invites" not in tables:
            expected = 0
        else:
            expected = int(db.execute(expected_sql).fetchone()[0])
        actual = int(db.execute(actual_sql).fetchone()[0])
        result[table] = {
            "expected": expected, "backfilled": actual,
            "complete": actual >= expected,
        }
    return result


def _inspect_audit_snapshot(snapshot_path: Path, evidence_root: Path, tenant_key: str) -> dict:
    with sqlite3.connect(f"file:{snapshot_path}?mode=ro", uri=True, timeout=30) as db:
        db.row_factory = sqlite3.Row
        integrity_rows = db.execute("PRAGMA integrity_check").fetchall()
        integrity = "ok" if integrity_rows and all(row[0] == "ok" for row in integrity_rows) else "failed"
        fk_violations = db.execute("PRAGMA foreign_key_check").fetchall()
        tables = _table_names(db)
        table_counts = {name: _count(db, name) for name in STAGE1_TABLES if name in tables}
        marker_exists = "procureai_migrations" in tables
        migration_applied = False
        if marker_exists:
            migration_applied = db.execute(
                "SELECT 1 FROM procureai_migrations WHERE migration_key=?",
                (STAGE1_MIGRATION_KEY,),
            ).fetchone() is not None
        missing_tables = [name for name in STAGE1_TABLES if name not in tables]
        backfills = _legacy_backfill_checks(db, tables) if not missing_tables else {}
        evidence_references = 0
        if "receipt_evidence" in tables:
            columns = {str(row["name"]) for row in db.execute("PRAGMA table_info(receipt_evidence)")}
            if "stored_filename" in columns:
                evidence_references = _count(db, "receipt_evidence")
                referenced = [str(row[0]) for row in db.execute(
                    "SELECT stored_filename FROM receipt_evidence WHERE stored_filename IS NOT NULL"
                )]
            else:
                referenced = []
        else:
            referenced = []

    evidence_files = 0
    missing_evidence = 0
    if evidence_root.exists() and evidence_root.is_dir() and not evidence_root.is_symlink():
        for item in evidence_root.rglob("*"):
            if item.is_symlink() or not item.is_file():
                continue
            resolved = item.resolve()
            if evidence_root.resolve() in resolved.parents:
                evidence_files += 1
    elif evidence_root.exists():
        raise RuntimeError("An evidence directory is not a regular directory")

    for filename in referenced:
        candidate = (evidence_root / Path(filename).name).resolve()
        if Path(filename).name != filename or evidence_root.resolve() not in candidate.parents or not candidate.is_file():
            missing_evidence += 1

    backfills_complete = bool(backfills) and all(item["complete"] for item in backfills.values())
    return {
        "workspace_key": tenant_key,
        "integrity": integrity,
        "foreign_key_violation_count": len(fk_violations),
        "migration_marker_present": marker_exists,
        "migration_applied": migration_applied,
        "required_tables_present": len(missing_tables) == 0,
        "missing_tables": missing_tables,
        "line_item_row_counts": table_counts,
        "legacy_backfills": backfills,
        "legacy_backfills_complete": backfills_complete,
        "evidence": {
            "referenced_receipt_evidence_records": evidence_references,
            "files_found": evidence_files,
            "missing_referenced_files": missing_evidence,
        },
    }


def create_redacted_volume_audit() -> dict:
    """Audit point-in-time snapshots of master + all registered tenant databases."""
    master_path = get_default_database_path()
    temp_dir = Path(tempfile.mkdtemp(prefix="procureai-volume-audit-"))
    os.chmod(temp_dir, 0o700)
    try:
        master_snapshot = temp_dir / "master.sqlite3"
        master_snapshot.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(master_path.resolve().as_uri() + "?mode=ro", uri=True, timeout=30) as source, sqlite3.connect(master_snapshot) as target:
            source.backup(target)
        with sqlite3.connect(f"file:{master_snapshot}?mode=ro", uri=True, timeout=30) as master:
            master.row_factory = sqlite3.Row
            if "procureai_tenants" not in _table_names(master):
                raise RuntimeError("Tenant registry is missing from the master database")
            registered = master.execute(
                "SELECT tenant_id,status,database_path FROM procureai_tenants ORDER BY tenant_id"
            ).fetchall()

        databases = []
        sources = [("default", master_path, master_snapshot)]
        root = _workspace_root()
        for tenant in registered:
            tenant_id = str(tenant["tenant_id"])
            if tenant_id == "default":
                continue
            source_path = Path(str(tenant["database_path"])).expanduser().resolve()
            if root not in source_path.parents or source_path.suffix not in (".db", ".sqlite3"):
                raise RuntimeError("A registered tenant database has an invalid location")
            snapshot = temp_dir / _safe_tenant_filename(tenant_id)
            snapshot.parent.mkdir(parents=True, exist_ok=True)
            with sqlite3.connect(source_path.as_uri() + "?mode=ro", uri=True, timeout=30) as source, sqlite3.connect(snapshot) as target:
                source.backup(target)
            sources.append((tenant_id, source_path, snapshot))

        for index, (tenant_id, source_path, snapshot) in enumerate(sources):
            # Stable only within this report; do not expose or hash predictable tenant IDs.
            workspace_key = "default" if tenant_id == "default" else f"tenant-{index}"
            evidence_root = Path(str(source_path) + ".delivery-evidence")
            databases.append(_inspect_audit_snapshot(snapshot, evidence_root, workspace_key))

        checks = {
            "all_registered_tenants_inspected": len(databases) == 1 + sum(1 for row in registered if str(row["tenant_id"]) != "default"),
            "migration_applied_in_every_database": all(row["migration_applied"] for row in databases),
            "all_seven_tables_present_in_every_database": all(row["required_tables_present"] for row in databases),
            "all_legacy_backfills_complete": all(row["legacy_backfills_complete"] for row in databases),
            "all_databases_integrity_ok": all(row["integrity"] == "ok" for row in databases),
            "no_foreign_key_violations": all(row["foreign_key_violation_count"] == 0 for row in databases),
            "no_missing_referenced_evidence": all(row["evidence"]["missing_referenced_files"] == 0 for row in databases),
        }
        return {
            "report_format": "procureai-redacted-stage1-audit-v1",
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "database_count": len(databases),
            "registered_non_default_tenant_count": sum(1 for row in registered if str(row["tenant_id"]) != "default"),
            "checks": checks,
            "overall_status": "pass" if all(checks.values()) else "attention_required",
            "databases": databases,
            "limitations": [
                "The audit reads SQLite online-backup snapshots; it does not migrate or write to production databases.",
                "Tenant identifiers are represented by report-local labels; company names, database paths, procurement rows, filenames and document contents are excluded.",
                "Evidence file totals include files found in each workspace evidence directory; only receipt_evidence references are cross-checked.",
            ],
        }
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)


@router.post("/api/admin/maintenance/volume-audit")
def run_redacted_volume_audit(request: Request):
    if not _is_default_workspace_admin(request):
        raise HTTPException(status_code=403, detail="Only the default workspace administrator can run the full volume audit.")
    try:
        report = create_redacted_volume_audit()
    except (OSError, sqlite3.Error, RuntimeError, ValueError) as exc:
        raise HTTPException(status_code=503, detail=f"Volume audit could not be completed: {type(exc).__name__}")
    return JSONResponse(
        report,
        headers={"Cache-Control": "no-store", "Pragma": "no-cache", "X-Content-Type-Options": "nosniff"},
    )
