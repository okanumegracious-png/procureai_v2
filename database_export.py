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
