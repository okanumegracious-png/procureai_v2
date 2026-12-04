"""Admin-only, read-only production price-intelligence audit endpoint."""
from __future__ import annotations

import hashlib
import os
import sqlite3
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request, Response

from procureai_store import get_default_database_path
from mlops.baseline import evaluate_group_median_baseline, temporal_split
from mlops.data import (
    DatasetNotReady,
    audit_price_dataset,
    extract_price_observations,
    resolve_tenant_database,
)
from mlops.model import evaluate_price_candidate

router = APIRouter()


def _workspace_admin(tenant_id: str, username: str) -> bool:
    """Verify admin role without relying on client-supplied tenant or role data."""
    if not tenant_id or not username:
        return False
    if tenant_id == "default":
        configured = os.getenv("PROCUREAI_ADMIN_USERNAME", "").strip()
        return bool(configured and username == configured)

    master_path = Path(get_default_database_path()).expanduser().resolve()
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


@router.get("/api/mlops/price-intelligence/evaluate")
def evaluate_production_price_intelligence(request: Request, response: Response):
    """Evaluate the authenticated workspace only; return aggregate metrics, never source rows."""
    if os.getenv("PROCUREAI_MLOPS_AUDIT_ENABLED", "").strip().lower() != "true":
        raise HTTPException(status_code=404, detail="Not found")

    tenant_id = str(getattr(request.state, "auth_tenant_id", "") or "")
    username = str(getattr(request.state, "auth_user", "") or "")
    if not tenant_id or not username:
        raise HTTPException(status_code=401, detail="Authentication required")
    if not _workspace_admin(tenant_id, username):
        raise HTTPException(status_code=403, detail="Workspace administrator access required")

    response.headers["Cache-Control"] = "no-store, max-age=0"
    response.headers["Pragma"] = "no-cache"

    workspace_ref = hashlib.sha256(tenant_id.encode("utf-8")).hexdigest()[:12]
    try:
        database_path = resolve_tenant_database(tenant_id)
        audit = audit_price_dataset(database_path)
        result = {
            "model_id": "procurement_price_v1",
            "workspace_ref": workspace_ref,
            "read_only": True,
            "cross_tenant_training": False,
            "production_ready": False,
            "human_approval_required": True,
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
            "baseline": None,
            "candidate": None,
        }
        if not audit.get("ready_for_baseline"):
            return result

        observations = extract_price_observations(database_path)
        train_rows, test_rows = temporal_split(observations)
        holdout_timestamps = sorted(str(row["created_at"]) for row in test_rows)
        baseline = evaluate_group_median_baseline(observations)
        result["baseline"] = {
            "name": baseline["baseline"],
            "wape": baseline["wape"],
            "currency": baseline["currency"],
            "train_quotes": baseline["train_rows"],
            "test_quotes": baseline["test_rows"],
            "train_requests": baseline["train_requests"],
            "test_requests": baseline["test_requests"],
            "holdout_start": holdout_timestamps[0] if holdout_timestamps else None,
            "holdout_end": holdout_timestamps[-1] if holdout_timestamps else None,
            "evaluation": baseline["evaluation"],
        }

        if audit.get("ready_for_model"):
            try:
                _, candidate = evaluate_price_candidate(observations)
                result["candidate"] = {
                    "wape": candidate["candidate_wape"],
                    "currency": candidate["currency"],
                    "train_quotes": candidate["train_quotes"],
                    "test_quotes": candidate["test_quotes"],
                    "train_requests": len({row.get("request_id", row.get("quote_id")) for row in train_rows}),
                    "test_requests": len({row.get("request_id", row.get("quote_id")) for row in test_rows}),
                    "holdout_start": holdout_timestamps[0] if holdout_timestamps else None,
                    "holdout_end": holdout_timestamps[-1] if holdout_timestamps else None,
                    "distinct_items": candidate["distinct_items"],
                    "distinct_purchase_requests": candidate["distinct_purchase_requests"],
                    "promotion": candidate["promotion"],
                    "production_ready": False,
                    "human_approval_required": True,
                }
            except (ImportError, RuntimeError):
                result["candidate"] = {
                    "status": "unavailable",
                    "reason": "model_runtime_dependency_unavailable",
                }
            except (ValueError, DatasetNotReady):
                result["candidate"] = {
                    "status": "blocked",
                    "reason": "candidate_evaluation_requirements_not_met",
                }
        return result
    except DatasetNotReady:
        raise HTTPException(status_code=409, detail="Workspace pricing data is not ready for evaluation")
    except sqlite3.Error:
        raise HTTPException(status_code=503, detail="Read-only workspace data access failed")
