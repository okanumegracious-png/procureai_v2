from __future__ import annotations

import sqlite3
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

import mlops.customer_data as customer_data


def _request(tenant="default", username="root-admin"):
    return SimpleNamespace(state=SimpleNamespace(auth_tenant_id=tenant, auth_user=username))


def test_customer_data_status_is_admin_only(monkeypatch, tmp_path):
    monkeypatch.setenv("PROCUREAI_ADMIN_USERNAME", "root-admin")
    monkeypatch.setattr(customer_data, "get_database_path", lambda: tmp_path / "workspace.sqlite3")
    monkeypatch.setattr(customer_data, "audit_price_dataset", lambda path: {
        "source_row_counts": {"requests": 11, "quotes": 7},
        "usable_observations": 7, "distinct_items": 4,
        "distinct_purchase_requests": 5, "currencies": ["NGN"],
        "ready_for_baseline": False, "ready_for_model": False,
        "blocking_reasons": ["fewer_than_20_usable_quotes"],
        "model_blocking_reasons": ["fewer_than_50_usable_quotes"],
    })
    result = customer_data.customer_data_status(_request())
    assert result["development_only"] is True
    assert result["production_predictions_enabled"] is False
    assert result["audit"]["usable_observations"] == 7
    assert result["consent"]["allow_model_improvement"] is False
    with pytest.raises(HTTPException) as exc:
        customer_data.customer_data_status(_request(username="member"))
    assert exc.value.status_code == 403


def test_consent_is_explicit_reversible_and_workspace_local(monkeypatch, tmp_path):
    workspace = tmp_path / "workspace.sqlite3"
    sqlite3.connect(workspace).close()
    monkeypatch.setenv("PROCUREAI_ADMIN_USERNAME", "root-admin")
    monkeypatch.setattr(customer_data, "get_database_path", lambda: workspace)
    allowed = customer_data.update_customer_data_consent(
        customer_data.DataConsentPayload(allow_model_improvement=True), _request()
    )
    assert allowed["consent"]["allow_model_improvement"] is True
    assert allowed["cross_tenant_training"] is False
    denied = customer_data.update_customer_data_consent(
        customer_data.DataConsentPayload(allow_model_improvement=False), _request()
    )
    assert denied["consent"]["allow_model_improvement"] is False
    db = sqlite3.connect(workspace)
    rows = db.execute("SELECT allow_model_improvement,actor FROM procureai_data_consent ORDER BY id").fetchall()
    db.close()
    assert rows == [(1, "root-admin"), (0, "root-admin")]


def test_customer_data_status_does_not_leak_source_rows(monkeypatch, tmp_path):
    workspace = tmp_path / "workspace.sqlite3"
    sqlite3.connect(workspace).close()
    monkeypatch.setenv("PROCUREAI_ADMIN_USERNAME", "root-admin")
    monkeypatch.setattr(customer_data, "get_database_path", lambda: workspace)
    monkeypatch.setattr(customer_data, "audit_price_dataset", lambda path: {
        "source_row_counts": {"requests": 0, "quotes": 0},
        "usable_observations": 0, "distinct_items": 0,
        "distinct_purchase_requests": 0, "currencies": [],
        "ready_for_baseline": False, "ready_for_model": False,
        "blocking_reasons": [], "model_blocking_reasons": [],
    })
    result = customer_data.customer_data_status(_request())
    serialized = repr(result)
    assert "supplier" not in serialized.lower()
    assert "quote_id" not in serialized
    assert "request_id" not in serialized
