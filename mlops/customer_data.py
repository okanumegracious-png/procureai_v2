"""Customer-facing procurement data governance and readiness endpoints.

All operations are scoped to the authenticated workspace. Consent is recorded
per workspace; it does not enable cross-tenant pooling or model training.
"""
from __future__ import annotations

import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from procureai_store import get_database_path, get_default_database_path
from mlops.data import audit_price_dataset, DatasetNotReady

router = APIRouter()


class DataConsentPayload(BaseModel):
    allow_model_improvement: bool
    policy_version: str = Field(default="2026-12-04-v1", min_length=1, max_length=40)


def _is_workspace_admin(tenant_id: str, username: str) -> bool:
    if not tenant_id or not username:
        return False
    master_path = Path(get_default_database_path()).expanduser().resolve()
    if tenant_id == "default":
        configured = os.getenv("PROCUREAI_ADMIN_USERNAME", "").strip()
        return bool(configured and username == configured)
    if not master_path.is_file():
        return False
    try:
        db = sqlite3.connect(master_path.as_uri() + "?mode=ro", uri=True, timeout=5)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA query_only=ON")
        try:
            row = db.execute(
                """SELECT role FROM procureai_workspace_users
                   WHERE tenant_id=? AND lower(email)=lower(?) LIMIT 1""",
                (tenant_id, username),
            ).fetchone()
            return bool(row and str(row["role"]).strip().lower() == "admin")
        finally:
            db.close()
    except sqlite3.Error:
        return False


def _require_admin(request: Request) -> tuple[str, str]:
    tenant_id = str(getattr(request.state, "auth_tenant_id", "") or "")
    username = str(getattr(request.state, "auth_user", "") or "")
    if not tenant_id or not username:
        raise HTTPException(status_code=401, detail="Authentication required")
    if not _is_workspace_admin(tenant_id, username):
        raise HTTPException(status_code=403, detail="Workspace administrator access required")
    return tenant_id, username


def _latest_consent(path: Path) -> dict:
    if not path.is_file():
        return {"allow_model_improvement": False, "updated_at": None, "policy_version": None}
    db = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=5)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA query_only=ON")
    try:
        exists = db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='procureai_data_consent'"
        ).fetchone()
        if not exists:
            return {"allow_model_improvement": False, "updated_at": None, "policy_version": None}
        row = db.execute(
            """SELECT allow_model_improvement, created_at, policy_version
               FROM procureai_data_consent ORDER BY id DESC LIMIT 1"""
        ).fetchone()
        if not row:
            return {"allow_model_improvement": False, "updated_at": None, "policy_version": None}
        return {
            "allow_model_improvement": bool(row["allow_model_improvement"]),
            "updated_at": row["created_at"],
            "policy_version": row["policy_version"],
        }
    finally:
        db.close()


@router.get("/api/mlops/customer-data/status")
def customer_data_status(request: Request):
    _require_admin(request)
    path = get_database_path().expanduser().resolve()
    try:
        audit = audit_price_dataset(path)
    except DatasetNotReady:
        audit = {
            "source_row_counts": {}, "usable_observations": 0, "distinct_items": 0,
            "distinct_purchase_requests": 0, "currencies": [], "ready_for_baseline": False,
            "ready_for_model": False, "blocking_reasons": ["workspace_data_not_ready"],
            "model_blocking_reasons": ["workspace_data_not_ready"],
        }
    return {
        "model_id": "procurement_price_v1",
        "development_only": True,
        "production_predictions_enabled": False,
        "cross_tenant_training": False,
        "human_approval_required": True,
        "consent": _latest_consent(path),
        "audit": {
            "source_row_counts": audit.get("source_row_counts", {}),
            "usable_observations": audit.get("usable_observations", 0),
            "distinct_items": audit.get("distinct_items", 0),
            "distinct_purchase_requests": audit.get("distinct_purchase_requests", 0),
            "currencies": audit.get("currencies", []),
            "ready_for_baseline": audit.get("ready_for_baseline", False),
            "ready_for_model": audit.get("ready_for_model", False),
            "blocking_reasons": audit.get("blocking_reasons", []),
            "model_blocking_reasons": audit.get("model_blocking_reasons", []),
        },
    }


@router.post("/api/mlops/customer-data/consent")
def update_customer_data_consent(payload: DataConsentPayload, request: Request):
    tenant_id, username = _require_admin(request)
    path = get_database_path().expanduser().resolve()
    if not path.is_file():
        raise HTTPException(status_code=503, detail="Workspace database is unavailable")
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    db = sqlite3.connect(path, timeout=10)
    try:
        db.execute("PRAGMA busy_timeout=10000")
        db.execute(
            """CREATE TABLE IF NOT EXISTS procureai_data_consent (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                allow_model_improvement INTEGER NOT NULL CHECK(allow_model_improvement IN (0,1)),
                policy_version TEXT NOT NULL,
                actor TEXT NOT NULL,
                created_at TEXT NOT NULL
            )"""
        )
        db.execute(
            """INSERT INTO procureai_data_consent
               (allow_model_improvement, policy_version, actor, created_at)
               VALUES(?,?,?,?)""",
            (int(payload.allow_model_improvement), payload.policy_version, username, now),
        )
        db.commit()
    except sqlite3.Error:
        db.rollback()
        raise HTTPException(status_code=503, detail="Could not save the workspace data preference")
    finally:
        db.close()
    return {
        "saved": True,
        "workspace_scoped": True,
        "cross_tenant_training": False,
        "consent": {
            "allow_model_improvement": payload.allow_model_improvement,
            "updated_at": now,
            "policy_version": payload.policy_version,
        },
    }
