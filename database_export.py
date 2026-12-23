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
from multi_line_procurement import MIGRATION_KEY, migrate_multi_line_schema
from procurement_lifecycle import initialize_lifecycle_schema

router = APIRouter()
MAX_ARCHIVE_BYTES = 2 * 1024 * 1024 * 1024
EXPECTED_REGISTERED_TENANT_DATABASES = 4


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
STAGE1_MIGRATION_KEY = MIGRATION_KEY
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
    """Measure legacy-record coverage by relationship, not source_type labels.

    Existing/manual line items are valid coverage when they represent the
    corresponding legacy header. This avoids false failures when INSERT OR
    IGNORE correctly preserves a pre-existing line instead of duplicating it.
    """
    definitions = {
        "request_items": (
            {"requests", "request_items"},
            "SELECT COUNT(*) FROM requests",
            """SELECT COUNT(*) FROM requests r WHERE EXISTS (
                SELECT 1 FROM request_items ri WHERE ri.request_id=r.id AND ri.line_number=1)""",
        ),
        "quotation_items": (
            {"quotes", "requests", "request_items", "quotation_items"},
            """SELECT COUNT(*) FROM quotes""",
            """SELECT COUNT(*) FROM quotes q JOIN requests r ON r.id=q.request_id
               JOIN request_items ri ON ri.request_id=r.id AND ri.line_number=1
               WHERE EXISTS (SELECT 1 FROM quotation_items qi
                 WHERE qi.quote_id=q.id AND qi.line_number=1
                   AND qi.request_item_id=ri.id)""",
        ),
        "order_items": (
            {"orders", "requests", "request_items", "order_items"},
            """SELECT COUNT(*) FROM orders""",
            """SELECT COUNT(*) FROM orders o JOIN requests r ON r.id=o.request_id
               JOIN request_items ri ON ri.request_id=r.id AND ri.line_number=1
               WHERE EXISTS (SELECT 1 FROM order_items oi
                 WHERE oi.order_id=o.id AND oi.line_number=1
                   AND oi.request_item_id=ri.id)""",
        ),
        "item_award_decisions": (
            {"orders", "requests", "request_items", "order_items", "item_award_decisions"},
            """SELECT COUNT(*) FROM orders""",
            """SELECT COUNT(*) FROM orders o JOIN requests r ON r.id=o.request_id
               JOIN request_items ri ON ri.request_id=r.id AND ri.line_number=1
               JOIN order_items oi ON oi.order_id=o.id AND oi.line_number=1
                 AND oi.request_item_id=ri.id
               WHERE EXISTS (SELECT 1 FROM item_award_decisions d
                 WHERE d.order_item_id=oi.id AND d.request_item_id=ri.id)""",
        ),
        "goods_receipt_items": (
            {"goods_receipts", "order_items", "goods_receipt_items"},
            """SELECT COUNT(*) FROM goods_receipts""",
            """SELECT COUNT(*) FROM goods_receipts gr JOIN order_items oi
               ON oi.order_id=gr.order_id AND oi.line_number=1
               WHERE EXISTS (SELECT 1 FROM goods_receipt_items gri
                 WHERE gri.receipt_id=gr.id AND gri.order_item_id=oi.id AND gri.line_number=1)""",
        ),
        "supplier_invoice_items": (
            {"supplier_invoices", "order_items", "supplier_invoice_items"},
            """SELECT COUNT(*) FROM supplier_invoices""",
            """SELECT COUNT(*) FROM supplier_invoices si JOIN order_items oi
               ON oi.order_id=si.order_id AND oi.line_number=1
               WHERE EXISTS (SELECT 1 FROM supplier_invoice_items sii
                 WHERE sii.supplier_invoice_id=si.id AND sii.order_item_id=oi.id
                   AND sii.line_number=1)""",
        ),
        "rfq_item_scopes": (
            {"request_items", "rfq_item_scopes"},
            """SELECT COUNT(*) FROM supplier_rfq_invites i
               LEFT JOIN request_items ri ON ri.request_id=i.request_id""",
            """SELECT COUNT(*) FROM supplier_rfq_invites i
               JOIN request_items ri ON ri.request_id=i.request_id
               WHERE EXISTS (SELECT 1 FROM rfq_item_scopes s
                 WHERE s.invitation_id=i.id AND s.request_item_id=ri.id
                   AND s.scope_status='included')""",
        ),
    }
    result = {}
    for table, (required, expected_sql, covered_sql) in definitions.items():
        if not required.issubset(tables):
            result[table] = {
                "expected": None, "covered": None, "backfilled": None,
                "missing": None, "complete": False,
            }
            continue
        if table == "rfq_item_scopes" and "supplier_rfq_invites" not in tables:
            # RFQ invitations were optional in older workspace schemas.
            expected = covered = 0
        else:
            if expected_sql is None or covered_sql is None:
                expected = covered = 0
            else:
                expected = int(db.execute(expected_sql).fetchone()[0])
                covered = int(db.execute(covered_sql).fetchone()[0])
        result[table] = {
            "expected": expected, "covered": covered, "backfilled": covered,
            "missing": max(0, expected - covered), "complete": covered == expected,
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
        marker_table_exists = "procureai_migrations" in tables
        migration_applied = False
        if marker_table_exists:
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
        "migration_history_table_present": marker_table_exists,
        "migration_marker_present": migration_applied,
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
        raise HTTPException(status_code=403, detail="Only the default workspace administrator can run the five-database audit.")
    try:
        report = create_redacted_volume_audit()
    except (OSError, sqlite3.Error, RuntimeError, ValueError) as exc:
        raise HTTPException(status_code=503, detail=f"Five-database audit could not be completed: {type(exc).__name__}")
    return JSONResponse(report, headers={"Cache-Control": "no-store", "Pragma": "no-cache"})


def _registered_tenant_paths(master_path: Path) -> list[tuple[str, Path]]:
    """Return validated registered tenant DB paths without exposing IDs in reports."""
    with sqlite3.connect(master_path.resolve().as_uri() + "?mode=ro", uri=True, timeout=30) as master:
        master.row_factory = sqlite3.Row
        if "procureai_tenants" not in _table_names(master):
            raise RuntimeError("Tenant registry is missing from the master database")
        rows = master.execute(
            "SELECT tenant_id,database_path FROM procureai_tenants "
            "WHERE tenant_id <> 'default' ORDER BY tenant_id"
        ).fetchall()
    root = _workspace_root()
    result = []
    for row in rows:
        tenant_id = str(row["tenant_id"])
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", tenant_id):
            raise RuntimeError("A registered tenant has an unsafe identifier")
        path = Path(str(row["database_path"])).expanduser().resolve()
        if root not in path.parents or path.suffix not in (".db", ".sqlite3"):
            raise RuntimeError("A registered tenant database has an invalid location")
        if not path.is_file():
            raise RuntimeError("A registered tenant database is missing")
        result.append((tenant_id, path))
    return result


def _core_table_counts(db: sqlite3.Connection) -> dict[str, int]:
    """Return stable counts, treating not-yet-created additive tables as zero."""
    names = ("requests", "quotes", "orders", "goods_receipts", "supplier_invoices",
             "suppliers", "supplier_rfq_invites", "receipt_evidence")
    tables = _table_names(db)
    return {name: _count(db, name) if name in tables else 0 for name in names}


# The lifecycle initializer is a prerequisite to Stage 1. Parent/source tables
# must already exist; lifecycle tables may be created additively in the
# maintenance transaction. Existing partial lifecycle tables are not silently
# rebuilt: incompatible columns block the plan.
MIGRATION_SOURCE_SCHEMA = {
    "requests": ("id", "code", "material", "category", "additional_information", "quantity", "unit", "required_by", "created_at"),
    "quotes": ("id", "request_id", "unit_price", "tax_rate", "freight", "lead_days", "payment_days", "created_at"),
    "orders": ("id", "request_id", "quote_id", "quantity", "unit_price", "freight", "tax", "total", "code", "supplier_id", "status", "decision_note", "created_at"),
    "suppliers": ("id", "name"),
}
MIGRATION_SOURCE_OPERATIONS = {
    "requests": "lifecycle and Stage 1 prerequisite: requests source columns",
    "quotes": "historical award reconstruction and Stage 1 quotation backfill: quotes source columns",
    "orders": "historical award reconstruction and Stage 1 order backfill: orders source columns",
    "suppliers": "historical award reconstruction and item-award foreign-key prerequisite: suppliers",
}
OPTIONAL_MIGRATION_SOURCE_SCHEMA = {"supplier_rfq_invites": ("id", "request_id")}
OPTIONAL_LIFECYCLE_SOURCE_COLUMNS = {"quotes": ("technical_status",)}
LIFECYCLE_TABLE_SCHEMA = {
    "quotation_evaluations": ("id", "quote_id", "request_id", "technical_status", "notes", "reviewed_by", "reviewed_at"),
    "quotation_evaluation_criteria": ("id", "evaluation_id", "criterion", "mandatory", "result", "evidence"),
    "award_explanations": ("order_id", "quote_id", "system_json", "buyer_rationale", "recorded_by", "recorded_at"),
    "goods_receipts": ("id", "order_id", "receipt_number", "delivery_date", "received_by", "delivery_note_number", "condition", "notes", "quantity_received", "accepted_quantity", "quantity_variance", "created_by", "created_at"),
    "receipt_evidence": ("id", "receipt_id", "original_filename", "stored_filename", "content_type", "size_bytes", "sha256", "uploaded_by", "created_at"),
    "supplier_invoices": ("id", "order_id", "invoice_number", "invoice_date", "due_date", "amount", "currency", "notes", "status", "created_by", "created_at"),
    "invoice_reconciliations": ("id", "supplier_invoice_id", "order_id", "ordered_quantity", "received_quantity", "accepted_quantity", "po_value", "received_value", "invoice_value", "amount_variance", "status", "details_json", "reviewed_by", "reviewed_at"),
    "supplier_invoice_approvals": ("supplier_invoice_id", "order_id", "status", "approved_by", "approved_at", "paid_by", "paid_at", "note", "updated_at"),
    "procurement_lifecycle_events": ("id", "request_id", "entity_type", "entity_id", "event_type", "actor", "details_json", "created_at"),
}
LIFECYCLE_TABLES = tuple(LIFECYCLE_TABLE_SCHEMA)
# This column is the only supported additive alteration to an existing
# lifecycle table. The initializer adds it without rewriting invoice rows.
LIFECYCLE_ADDITIVE_COLUMNS = {"supplier_invoices": ("quantity_billed",)}
EXISTING_STAGE1_TABLE_SCHEMA = {
    "procureai_migrations": ("migration_key", "applied_at"),
    "request_items": ("id", "request_id", "line_number", "item_code", "description", "category", "specification", "quantity", "unit", "required_by", "currency", "budget_unit_price", "source_type", "source_document_id", "source_page", "extraction_confidence", "source_snapshot_json", "created_by", "created_at", "updated_at"),
    "rfq_item_scopes": ("id", "invitation_id", "request_item_id", "scope_status", "created_at"),
    "quotation_items": ("id", "quote_id", "line_number", "request_item_id", "alternative_to_request_item_id", "description", "specification", "quantity_quoted", "unit", "unit_price", "freight_amount", "tax_rate", "tax_amount", "line_subtotal", "line_total", "currency", "delivery_days", "payment_days", "line_status", "source_type", "source_snapshot_json", "created_at", "updated_at"),
    "order_items": ("id", "order_id", "line_number", "request_item_id", "quote_item_id", "description", "specification", "quantity", "unit", "unit_price", "freight_amount", "tax_amount", "discount_amount", "line_total", "currency", "source_type", "source_snapshot_json", "created_at", "updated_at"),
    "item_award_decisions": ("id", "request_item_id", "quote_item_id", "order_item_id", "supplier_id", "awarded_quantity", "status", "rationale", "decided_by", "decided_at", "created_at"),
    "goods_receipt_items": ("id", "receipt_id", "order_item_id", "line_number", "quantity_received", "accepted_quantity", "rejected_quantity", "condition", "notes", "created_at"),
    "supplier_invoice_items": ("id", "supplier_invoice_id", "order_item_id", "line_number", "quantity_billed", "unit_price", "line_amount", "tax_amount", "freight_amount", "discount_amount", "currency", "source_type", "source_snapshot_json", "created_at"),
}
STAGE1_TABLES = tuple(name for name in EXISTING_STAGE1_TABLE_SCHEMA if name != "procureai_migrations")
PRESERVATION_TABLES = (
    "requests", "quotes", "orders", "suppliers", "supplier_rfq_invites",
    "goods_receipts", "supplier_invoices", "receipt_evidence",
    *LIFECYCLE_TABLES, *EXISTING_STAGE1_TABLE_SCHEMA.keys(),
)


class TenantMigrationPreflightError(RuntimeError):
    def __init__(self, diagnostic: dict):
        super().__init__("Tenant migration preflight failed")
        self.diagnostic = diagnostic


def _migration_schema_preflight(db: sqlite3.Connection) -> dict:
    """Check parent schemas and compatibility before any simulated writes."""
    tables = _table_names(db)
    missing_tables, missing_columns = [], []
    for table, required_columns in MIGRATION_SOURCE_SCHEMA.items():
        if table not in tables:
            missing_tables.append({"table": table, "required_by": MIGRATION_SOURCE_OPERATIONS[table]})
            continue
        present = {str(row[1]) for row in db.execute(f'PRAGMA table_info("{table}")')}
        absent = sorted(set(required_columns) - present)
        if absent:
            missing_columns.append({"table": table, "columns": absent, "required_by": MIGRATION_SOURCE_OPERATIONS[table]})

    for table, required_columns in OPTIONAL_MIGRATION_SOURCE_SCHEMA.items():
        if table in tables:
            present = {str(row[1]) for row in db.execute(f'PRAGMA table_info("{table}")')}
            absent = sorted(set(required_columns) - present)
            if absent:
                missing_columns.append({"table": table, "columns": absent,
                                        "required_by": "optional RFQ-scope source compatibility"})

    for table, required_columns in LIFECYCLE_TABLE_SCHEMA.items():
        if table in tables:
            present = {str(row[1]) for row in db.execute(f'PRAGMA table_info("{table}")')}
            addable = set(LIFECYCLE_ADDITIVE_COLUMNS.get(table, ()))
            absent = sorted(set(required_columns) - present - addable)
            if absent:
                missing_columns.append({"table": table, "columns": absent,
                                        "required_by": "existing lifecycle table compatibility"})

    for table, required_columns in EXISTING_STAGE1_TABLE_SCHEMA.items():
        if table in tables:
            present = {str(row[1]) for row in db.execute(f'PRAGMA table_info("{table}")')}
            absent = sorted(set(required_columns) - present)
            if absent:
                missing_columns.append({"table": table, "columns": absent,
                                        "required_by": "existing Stage 1 table compatibility"})

    optional_source_columns_missing = []
    for table, optional_columns in OPTIONAL_LIFECYCLE_SOURCE_COLUMNS.items():
        if table in tables:
            present = {str(row[1]) for row in db.execute(f'PRAGMA table_info("{table}")')}
            optional_source_columns_missing.extend(
                {"table": table, "column": column, "fallback": "unknown"}
                for column in optional_columns if column not in present
            )

    lifecycle_tables_to_create = sorted(set(LIFECYCLE_TABLES) - tables)
    additive_columns_to_add = [
        {"table": table, "column": column}
        for table, columns in LIFECYCLE_ADDITIVE_COLUMNS.items() if table in tables
        for column in columns
        if column not in {str(row[1]) for row in db.execute(f'PRAGMA table_info("{table}")')}
    ]
    return {
        "status": "pass" if not missing_tables and not missing_columns else "blocked",
        "missing_tables": missing_tables,
        "missing_columns": missing_columns,
        "verified_parent_tables": sorted(set(MIGRATION_SOURCE_SCHEMA) & tables),
        "lifecycle_tables_present": sorted(set(LIFECYCLE_TABLES) & tables),
        "stage1_tables_present": sorted(set(STAGE1_TABLES) & tables),
        "optional_source_columns_missing": optional_source_columns_missing,
        "lifecycle_tables_to_create": lifecycle_tables_to_create,
        "lifecycle_additive_columns_to_add": additive_columns_to_add,
        "optional_tables_present": sorted(set(OPTIONAL_MIGRATION_SOURCE_SCHEMA) & tables),
    }


def _record_preservation_snapshot(db: sqlite3.Connection) -> dict:
    """Hash existing rows by rowid and original columns for exact preservation checks."""
    tables = _table_names(db)
    snapshot = {}
    for table in PRESERVATION_TABLES:
        if table not in tables:
            continue
        columns = [str(row[1]) for row in db.execute(f'PRAGMA table_info("{table}")')]
        if not columns:
            continue
        selected = ",".join('"' + name.replace('"', '""') + '"' for name in columns)
        rows = db.execute(f'SELECT rowid,{selected} FROM "{table}" ORDER BY rowid').fetchall()
        row_hashes = {}
        for row in rows:
            values = []
            for value in row[1:]:
                values.append({"bytes": value.hex()} if isinstance(value, bytes) else value)
            row_hashes[int(row[0])] = hashlib.sha256(
                json.dumps(values, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
            ).hexdigest()
        snapshot[table] = {"columns": columns, "rows": row_hashes}
    return snapshot


def _verify_record_preservation(db: sqlite3.Connection, snapshot: dict) -> dict:
    tables = _table_names(db)
    results = {}
    for table, original in snapshot.items():
        if table not in tables:
            results[table] = False
            continue
        present = {str(row[1]) for row in db.execute(f'PRAGMA table_info("{table}")')}
        if not set(original["columns"]).issubset(present):
            results[table] = False
            continue
        selected = ",".join('"' + name.replace('"', '""') + '"' for name in original["columns"])
        current = db.execute(f'SELECT rowid,{selected} FROM "{table}" ORDER BY rowid').fetchall()
        current_hashes = {}
        for row in current:
            values = [{"bytes": value.hex()} if isinstance(value, bytes) else value for value in row[1:]]
            current_hashes[int(row[0])] = hashlib.sha256(
                json.dumps(values, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
            ).hexdigest()
        results[table] = all(current_hashes.get(rowid) == digest
                             for rowid, digest in original["rows"].items())
    return results


def _apply_lifecycle_and_stage1(db: sqlite3.Connection) -> dict:
    """Apply both additive migrations inside the caller's single transaction."""
    lifecycle_result = initialize_lifecycle_schema(db)
    migrate_multi_line_schema(db)
    return lifecycle_result



def _safe_sql_operation(statement: str) -> str:
    """Return only SQL verb + referenced schema object; never SQL values."""
    verb_match = re.match(r"\s*(SELECT|INSERT|UPDATE|DELETE|CREATE|ALTER|DROP|PRAGMA)", statement, re.I)
    verb = verb_match.group(1).upper() if verb_match else "SQL"
    if verb in ("CREATE", "DROP"):
        object_match = re.search(
            r'\b(?:TABLE|INDEX)\s+(?:IF\s+(?:NOT\s+)?EXISTS\s+)?["\[]?([A-Za-z_][A-Za-z0-9_]*)',
            statement, re.I,
        )
    elif verb == "ALTER":
        object_match = re.search(r'\bTABLE\s+["\[]?([A-Za-z_][A-Za-z0-9_]*)', statement, re.I)
    else:
        object_match = re.search(
            r'\b(?:FROM|INTO|UPDATE|JOIN)\s+["\[]?([A-Za-z_][A-Za-z0-9_]*)',
            statement, re.I,
        )
    obj = object_match.group(1) if object_match else "schema"
    return f"{verb} {obj}"

def _safe_sqlite_diagnostic(exc: sqlite3.Error) -> dict:
    """Expose stable SQLite codes and allow-listed schema-only messages."""
    raw = str(exc)
    safe_message = "SQLite operation failed; details withheld"
    patterns = (
        r"no such table: [A-Za-z_][A-Za-z0-9_]*",
        r"no such column: [A-Za-z_][A-Za-z0-9_.]*",
        r"table [A-Za-z_][A-Za-z0-9_]* has no column named [A-Za-z_][A-Za-z0-9_]*",
        r"UNIQUE constraint failed: [A-Za-z0-9_., ]+",
        r"FOREIGN KEY constraint failed",
        r"NOT NULL constraint failed: [A-Za-z0-9_.]+",
        r"CHECK constraint failed(?:: [A-Za-z_][A-Za-z0-9_]*)?",
        r"database is locked",
        r"database schema is locked",
        r"database disk image is malformed",
        r"attempt to write a readonly database",
    )
    for pattern in patterns:
        match = re.fullmatch(pattern, raw, re.I)
        if match:
            safe_message = match.group(0)
            break
    return {
        "sqlite_errorcode": getattr(exc, "sqlite_errorcode", None),
        "sqlite_errorname": getattr(exc, "sqlite_errorname", None),
        "diagnostic_message": safe_message,
    }

def _simulate_tenant_migration(source_path: Path, snapshot_path: Path) -> dict:
    """Simulate lifecycle prerequisites + Stage 1 on a private snapshot only."""
    with sqlite3.connect(source_path.resolve().as_uri() + "?mode=ro", uri=True, timeout=30) as source, sqlite3.connect(snapshot_path) as target:
        source.backup(target)
    trace = []
    with sqlite3.connect(snapshot_path) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        before_integrity = db.execute("PRAGMA integrity_check").fetchone()[0]
        before_fk = len(db.execute("PRAGMA foreign_key_check").fetchall())
        before_counts = _core_table_counts(db)
        before_records = _record_preservation_snapshot(db)
        schema = _migration_schema_preflight(db)
        if before_integrity != "ok" or before_fk:
            raise TenantMigrationPreflightError({
                "failing_operation": "source snapshot integrity/foreign-key preflight",
                "diagnostic_message": "Source snapshot failed integrity or foreign-key preflight",
                "sqlite_errorcode": None, "sqlite_errorname": None, "schema_preflight": schema,
            })
        if schema["status"] != "pass":
            blockers = schema["missing_tables"] + schema["missing_columns"]
            first = blockers[0]
            raise TenantMigrationPreflightError({
                "failing_operation": first["required_by"],
                "diagnostic_message": "Required parent schema or existing-table compatibility check failed; migration simulation was not started",
                "sqlite_errorcode": None, "sqlite_errorname": None, "schema_preflight": schema,
            })
        db.set_trace_callback(lambda statement: trace.append(_safe_sql_operation(statement)))
        try:
            db.execute("BEGIN IMMEDIATE")
            lifecycle_result = _apply_lifecycle_and_stage1(db)
            db.commit()
        except sqlite3.Error as exc:
            db.rollback()
            diagnostic = _safe_sqlite_diagnostic(exc)
            diagnostic.update({"failing_operation": trace[-1] if trace else "lifecycle prerequisite or Stage 1 operation",
                               "schema_preflight": schema})
            raise TenantMigrationPreflightError(diagnostic) from None
        except Exception:
            db.rollback()
            raise
        finally:
            db.set_trace_callback(None)

        after_integrity = db.execute("PRAGMA integrity_check").fetchone()[0]
        after_fk = len(db.execute("PRAGMA foreign_key_check").fetchall())
        after_counts = _core_table_counts(db)
        preservation = _verify_record_preservation(db, before_records)
        tables = _table_names(db)
        missing_lifecycle = [name for name in LIFECYCLE_TABLES if name not in tables]
        missing_stage1 = [name for name in STAGE1_TABLES if name not in tables]
        marker = db.execute(
            "SELECT 1 FROM procureai_migrations WHERE migration_key=?", (STAGE1_MIGRATION_KEY,)
        ).fetchone() is not None
        post_schema = _migration_schema_preflight(db)
        backfills = _legacy_backfill_checks(db, tables) if not missing_stage1 else {}
        coverage_ok = bool(backfills) and all(item["complete"] for item in backfills.values())
        order_count = _count(db, "orders")
        explained_order_count = int(db.execute(
            "SELECT COUNT(*) FROM orders o JOIN award_explanations a ON a.order_id=o.id"
        ).fetchone()[0]) if "award_explanations" in tables else 0
        lifecycle_coverage = {
            "historical_order_count": order_count,
            "orders_with_award_explanation": explained_order_count,
            "award_explanation_coverage_complete": order_count == explained_order_count,
            "historical_award_explanations_reconstructed": lifecycle_result.get(
                "historical_award_explanations_reconstructed", 0
            ),
        }
        headers_preserved = before_counts == after_counts
        records_preserved = all(preservation.values())
        passed = (
            after_integrity == "ok" and after_fk == 0
            and not missing_lifecycle and not missing_stage1 and marker
            and coverage_ok and post_schema["status"] == "pass"
            and headers_preserved and records_preserved
            and lifecycle_coverage["award_explanation_coverage_complete"]
        )
        if not passed:
            raise TenantMigrationPreflightError({
                "failing_operation": "post-migration lifecycle, Stage 1, relationship, preservation and integrity verification",
                "diagnostic_message": "Combined migration simulation did not pass every post-migration verification",
                "sqlite_errorcode": None, "sqlite_errorname": None,
                "schema_preflight": schema,
                "post_migration_schema_preflight": post_schema,
                "missing_lifecycle_tables": missing_lifecycle,
                "missing_stage1_tables": missing_stage1,
                "lifecycle_tables_present": sorted(set(LIFECYCLE_TABLES) & tables),
                "stage1_tables_present": sorted(set(STAGE1_TABLES) & tables),
                "record_preservation": preservation,
                "lifecycle_coverage": lifecycle_coverage,
                "legacy_backfills": backfills,
                "integrity": after_integrity,
                "foreign_key_violation_count": after_fk,
                "existing_header_counts_preserved": headers_preserved,
            })
        return {
            "preflight_integrity": before_integrity,
            "preflight_foreign_key_violation_count": before_fk,
            "postflight_integrity": after_integrity,
            "postflight_foreign_key_violation_count": after_fk,
            "lifecycle_tables_present": True,
            "lifecycle_table_names": sorted(set(LIFECYCLE_TABLES) & tables),
            "stage1_tables_present": True,
            "stage1_table_names": sorted(set(STAGE1_TABLES) & tables),
            "migration_marker_present": marker,
            "schema_preflight": schema,
            "post_migration_schema_preflight": post_schema,
            "lifecycle_coverage": lifecycle_coverage,
            "legacy_backfills": backfills,
            "record_preservation": preservation,
            "existing_records_preserved": records_preserved,
            "existing_header_counts_preserved": headers_preserved,
        }

def create_tenant_migration_plan() -> dict:
    """Read-only plan: simulate Stage 1 on snapshots for every registered tenant."""
    master_path = get_default_database_path()
    temp_dir = Path(tempfile.mkdtemp(prefix="procureai-tenant-migration-plan-"))
    os.chmod(temp_dir, 0o700)
    results = []
    try:
        tenants = _registered_tenant_paths(master_path)
        for index, (_tenant_id, source_path) in enumerate(tenants, 1):
            snapshot = temp_dir / f"tenant-{index}.sqlite3"
            try:
                simulation = _simulate_tenant_migration(source_path, snapshot)
                results.append({"workspace_key": f"tenant-{index}", "status": "ready", **simulation})
            except TenantMigrationPreflightError as exc:
                results.append({
                    "workspace_key": f"tenant-{index}", "status": "blocked",
                    "reason": "SchemaPrerequisiteError" if exc.diagnostic.get("schema_preflight", {}).get("status") == "blocked" else "MigrationSimulationError",
                    **exc.diagnostic,
                })
            except (OSError, sqlite3.Error, RuntimeError, ValueError) as exc:
                diagnostic = _safe_sqlite_diagnostic(exc) if isinstance(exc, sqlite3.Error) else {
                    "sqlite_errorcode": None, "sqlite_errorname": None,
                    "diagnostic_message": "Snapshot or migration preflight failed; details withheld",
                }
                results.append({
                    "workspace_key": f"tenant-{index}", "status": "blocked",
                    "reason": type(exc).__name__,
                    "failing_operation": "tenant snapshot or migration preflight",
                    **diagnostic,
                })
        ready = (len(tenants) == EXPECTED_REGISTERED_TENANT_DATABASES
                 and len(results) == len(tenants)
                 and all(row["status"] == "ready" for row in results))
        return {
            "report_format": "procureai-stage1-tenant-migration-plan-v2",
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "tenant_database_count": len(tenants),
            "expected_tenant_database_count": EXPECTED_REGISTERED_TENANT_DATABASES,
            "all_tenants_ready": ready,
            "execution_performed": False,
            "databases": results,
            "limitations": [
                "The lifecycle prerequisite and exact Stage 1 migration were executed only against private SQLite snapshots.",
                "Production tenant databases were opened read-only and were not modified; ordinary application requests never invoke either migration.",
                "A successful plan is a preflight, not authorization to execute the production migration.",
            ],
        }
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)


def execute_tenant_migrations(confirmation: str) -> dict:
    """Explicit maintenance-only execution of lifecycle prerequisites + Stage 1."""
    if confirmation != "MIGRATE_REGISTERED_TENANTS_STAGE1":
        raise ValueError("Explicit migration confirmation is required")
    master_path = get_default_database_path()
    tenants = _registered_tenant_paths(master_path)
    temp_dir = Path(tempfile.mkdtemp(prefix="procureai-tenant-migration-preflight-"))
    preflight = []
    try:
        # Simulate the exact combined transaction for every tenant before any
        # production write. One blocked tenant prevents the batch from starting.
        for index, (_tenant_id, path) in enumerate(tenants, 1):
            try:
                simulation = _simulate_tenant_migration(path, temp_dir / f"tenant-{index}.sqlite3")
                preflight.append({"workspace_key": f"tenant-{index}", "status": "ready", **simulation})
            except TenantMigrationPreflightError as exc:
                preflight.append({"workspace_key": f"tenant-{index}", "status": "blocked",
                                  "reason": "SchemaPrerequisiteError" if exc.diagnostic.get("schema_preflight", {}).get("status") == "blocked" else "MigrationSimulationError",
                                  **exc.diagnostic})
            except (OSError, sqlite3.Error, RuntimeError, ValueError) as exc:
                diagnostic = _safe_sqlite_diagnostic(exc) if isinstance(exc, sqlite3.Error) else {
                    "sqlite_errorcode": None, "sqlite_errorname": None,
                    "diagnostic_message": "Snapshot or combined migration preflight failed; details withheld",
                }
                preflight.append({"workspace_key": f"tenant-{index}", "status": "blocked",
                                  "reason": type(exc).__name__, **diagnostic})
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)

    if (len(tenants) != EXPECTED_REGISTERED_TENANT_DATABASES
            or len(preflight) != len(tenants)
            or any(row["status"] != "ready" for row in preflight)):
        return {
            "report_format": "procureai-stage1-tenant-migration-execution-v2",
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "tenant_database_count": len(tenants),
            "expected_tenant_database_count": EXPECTED_REGISTERED_TENANT_DATABASES,
            "all_tenants_migrated": False,
            "execution_performed": False,
            "preflight_passed_for_every_tenant": False,
            "databases": preflight,
            "limitations": [
                "No live tenant database was modified because at least one combined snapshot preflight was blocked.",
                "Resolve every blocker and rerun the read-only lifecycle-plus-Stage-1 plan before requesting execution approval.",
            ],
        }

    results = []
    for index, (_tenant_id, path) in enumerate(tenants, 1):
        db = None
        try:
            db = sqlite3.connect(path, timeout=30)
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("BEGIN IMMEDIATE")
            # Recheck prerequisites after acquiring the write lock, then hash
            # every pre-existing row before the additive operations begin.
            schema = _migration_schema_preflight(db)
            if schema["status"] != "pass":
                raise RuntimeError("Tenant source schema changed after preflight")
            before_integrity = db.execute("PRAGMA integrity_check").fetchone()[0]
            before_fk = len(db.execute("PRAGMA foreign_key_check").fetchall())
            if before_integrity != "ok" or before_fk:
                raise RuntimeError("Tenant integrity changed after preflight")
            before_counts = _core_table_counts(db)
            before_records = _record_preservation_snapshot(db)

            lifecycle_result = _apply_lifecycle_and_stage1(db)
            integrity = db.execute("PRAGMA integrity_check").fetchone()[0]
            fk_count = len(db.execute("PRAGMA foreign_key_check").fetchall())
            tables = _table_names(db)
            missing_lifecycle = [name for name in LIFECYCLE_TABLES if name not in tables]
            missing_stage1 = [name for name in STAGE1_TABLES if name not in tables]
            marker = db.execute(
                "SELECT 1 FROM procureai_migrations WHERE migration_key=?", (STAGE1_MIGRATION_KEY,)
            ).fetchone() is not None
            post_schema = _migration_schema_preflight(db)
            backfills = _legacy_backfill_checks(db, tables) if not missing_stage1 else {}
            coverage_complete = bool(backfills) and all(row["complete"] for row in backfills.values())
            after_counts = _core_table_counts(db)
            preservation = _verify_record_preservation(db, before_records)
            records_preserved = all(preservation.values())
            order_count = _count(db, "orders")
            explained_count = int(db.execute(
                "SELECT COUNT(*) FROM orders o JOIN award_explanations a ON a.order_id=o.id"
            ).fetchone()[0])
            award_coverage_complete = order_count == explained_count
            passed = (
                integrity == "ok" and fk_count == 0 and not missing_lifecycle
                and not missing_stage1 and marker and post_schema["status"] == "pass"
                and coverage_complete and before_counts == after_counts
                and records_preserved and award_coverage_complete
            )
            if not passed:
                raise RuntimeError("Post-migration verification failed; tenant transaction rolled back")
            db.commit()
            results.append({
                "workspace_key": f"tenant-{index}", "status": "success",
                "lifecycle_tables_present": True,
                "lifecycle_table_names": sorted(set(LIFECYCLE_TABLES) & tables),
                "stage1_tables_present": True,
                "stage1_table_names": sorted(set(STAGE1_TABLES) & tables),
                "migration_marker_present": marker, "integrity": integrity,
                "foreign_key_violation_count": fk_count,
                "legacy_backfills": backfills, "record_preservation": preservation,
                "existing_records_preserved": records_preserved,
                "existing_header_counts_preserved": True,
                "historical_order_award_explanation_coverage": {
                    "orders": order_count, "explained_orders": explained_count,
                    "complete": award_coverage_complete,
                    "newly_reconstructed": lifecycle_result.get("historical_award_explanations_reconstructed", 0),
                },
            })
        except (OSError, sqlite3.Error, RuntimeError, ValueError) as exc:
            if db is not None:
                db.rollback()
            diagnostic = _safe_sqlite_diagnostic(exc) if isinstance(exc, sqlite3.Error) else {
                "sqlite_errorcode": None, "sqlite_errorname": None,
                "diagnostic_message": "Combined tenant migration failed verification; transaction rolled back",
            }
            results.append({
                "workspace_key": f"tenant-{index}", "status": "failed",
                "reason": type(exc).__name__, **diagnostic,
            })
        finally:
            if db is not None:
                db.close()

    all_migrated = len(results) == len(tenants) and all(row["status"] == "success" for row in results)
    return {
        "report_format": "procureai-stage1-tenant-migration-execution-v2",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "tenant_database_count": len(tenants),
        "expected_tenant_database_count": EXPECTED_REGISTERED_TENANT_DATABASES,
        "all_tenants_migrated": all_migrated,
        "execution_performed": True,
        "preflight_passed_for_every_tenant": True,
        "databases": results,
        "limitations": [
            "Each tenant lifecycle-plus-Stage-1 migration is committed in its own SQLite transaction.",
            "A tenant transaction rolls back if any schema, coverage, preservation, foreign-key or integrity check fails.",
            "The default workspace database is not modified by this tenant-only operation.",
        ],
    }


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



@router.post("/api/admin/maintenance/tenant-migration-plan")
def run_tenant_migration_plan(request: Request):
    if not _is_default_workspace_admin(request):
        raise HTTPException(status_code=403, detail="Only the default workspace administrator can plan tenant migrations.")
    try:
        report = create_tenant_migration_plan()
    except (OSError, sqlite3.Error, RuntimeError, ValueError) as exc:
        raise HTTPException(status_code=503, detail=f"Tenant migration plan could not be completed: {type(exc).__name__}")
    return JSONResponse(report, headers={"Cache-Control": "no-store", "Pragma": "no-cache"})


@router.post("/api/admin/maintenance/tenant-migrations")
async def run_tenant_migrations(request: Request):
    if not _is_default_workspace_admin(request):
        raise HTTPException(status_code=403, detail="Only the default workspace administrator can execute tenant migrations.")
    try:
        payload = await request.json()
    except Exception:
        payload = {}
    confirmation = payload.get("confirmation") if isinstance(payload, dict) else None
    if confirmation != "MIGRATE_REGISTERED_TENANTS_STAGE1":
        raise HTTPException(status_code=400, detail="Explicit tenant migration confirmation is required.")
    try:
        report = execute_tenant_migrations(confirmation)
    except (OSError, sqlite3.Error, RuntimeError, ValueError) as exc:
        raise HTTPException(status_code=503, detail=f"Tenant migration execution could not be completed: {type(exc).__name__}")
    return JSONResponse(report, headers={"Cache-Control": "no-store", "Pragma": "no-cache"})
