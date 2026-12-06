from __future__ import annotations

import sqlite3
from types import SimpleNamespace

import pytest
from fastapi import HTTPException, Response

import mlops.api as api


def _request(tenant="default", username="root-admin"):
    return SimpleNamespace(state=SimpleNamespace(auth_tenant_id=tenant, auth_user=username))


def test_endpoint_is_hidden_when_feature_flag_is_off(monkeypatch):
    monkeypatch.delenv("PROCUREAI_MLOPS_AUDIT_ENABLED", raising=False)
    with pytest.raises(HTTPException) as exc:
        api.evaluate_production_price_intelligence(_request(), Response())
    assert exc.value.status_code == 404


def test_endpoint_rejects_non_admin_default_user(monkeypatch):
    monkeypatch.setenv("PROCUREAI_MLOPS_AUDIT_ENABLED", "true")
    monkeypatch.setenv("PROCUREAI_ADMIN_USERNAME", "root-admin")
    with pytest.raises(HTTPException) as exc:
        api.evaluate_production_price_intelligence(_request(username="read-only-user"), Response())
    assert exc.value.status_code == 403


def test_workspace_admin_role_is_verified_read_only(tmp_path, monkeypatch):
    master = tmp_path / "master.sqlite"
    db = sqlite3.connect(master)
    db.execute("CREATE TABLE procureai_workspace_users(tenant_id TEXT,email TEXT,role TEXT)")
    db.execute("INSERT INTO procureai_workspace_users VALUES('tenant-a','admin@example.com','admin')")
    db.execute("INSERT INTO procureai_workspace_users VALUES('tenant-a','member@example.com','member')")
    db.commit()
    db.close()
    before = master.read_bytes()
    monkeypatch.setattr(api, "get_default_database_path", lambda: master)
    assert api._workspace_admin("tenant-a", "admin@example.com")
    assert not api._workspace_admin("tenant-a", "member@example.com")
    assert master.read_bytes() == before


def test_endpoint_returns_aggregate_metrics_only(monkeypatch, tmp_path):
    monkeypatch.setenv("PROCUREAI_MLOPS_AUDIT_ENABLED", "true")
    monkeypatch.setenv("PROCUREAI_ADMIN_USERNAME", "root-admin")
    monkeypatch.setattr(api, "resolve_tenant_database", lambda tenant: tmp_path / "private-workspace.sqlite3")
    monkeypatch.setattr(api, "audit_price_dataset", lambda path: {
        "source_row_counts": {"requests": 30, "quotes": 60},
        "usable_observations": 60, "distinct_items": 12,
        "distinct_purchase_requests": 60, "currencies": ["NGN"],
        "ready_for_baseline": True, "ready_for_model": True,
        "blocking_reasons": [], "model_blocking_reasons": [],
    })
    monkeypatch.setattr(api, "extract_price_observations", lambda path: [
        {"item_key": "confidential-pump-name", "quote_id": i, "request_id": i,
         "created_at": f"2026-01-{i:02d}T10:00:00", "unit_price": 100.0, "currency": "NGN"}
        for i in range(1, 11)
    ])
    monkeypatch.setattr(api, "evaluate_group_median_baseline", lambda rows: {
        "baseline": "temporal_group_median", "wape": 0.22, "currency": "NGN",
        "train_rows": 48, "test_rows": 12, "train_requests": 48,
        "test_requests": 12, "evaluation": "chronological_purchase_request_holdout",
    })
    monkeypatch.setattr(api, "evaluate_price_candidate", lambda rows: (object(), {
        "candidate_wape": 0.14, "currency": "NGN", "train_quotes": 48,
        "test_quotes": 12, "distinct_items": 12, "distinct_purchase_requests": 60,
        "promotion": {"passed": True, "relative_improvement": 0.36},
    }))

    response = Response()
    result = api.evaluate_production_price_intelligence(_request(), response)
    serialized = repr(result)
    assert result["read_only"] is True
    assert result["workspace_ref"] != "default"
    assert result["baseline"]["wape"] == 0.22
    assert result["baseline"]["holdout_start"] == "2026-01-09T10:00:00"
    assert result["baseline"]["holdout_end"] == "2026-01-10T10:00:00"
    assert result["candidate"]["wape"] == 0.14
    assert result["candidate"]["train_requests"] == 8
    assert result["candidate"]["test_requests"] == 2
    assert result["candidate"]["promotion"]["passed"] is True
    assert result["production_ready"] is False
    assert result["human_approval_required"] is True
    assert "confidential-pump-name" not in serialized
    assert "quote_id" not in serialized and "request_id" not in serialized
    assert "supplier" not in serialized.lower()
    assert response.headers["Cache-Control"].startswith("no-store")
