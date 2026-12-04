from __future__ import annotations

import sqlite3

import pytest

from mlops.baseline import evaluate_group_median_baseline, temporal_split
from mlops.data import audit_price_dataset, extract_price_observations
from mlops.metrics import promotion_gate, wape


def make_database(path, rows=30, currency="NGN"):
    db = sqlite3.connect(path)
    db.executescript("""
        CREATE TABLE requests (
            id INTEGER PRIMARY KEY, material TEXT, category TEXT,
            quantity REAL, unit TEXT
        );
        CREATE TABLE quotes (
            id INTEGER PRIMARY KEY, request_id INTEGER, supplier_id INTEGER,
            unit_price REAL, freight REAL, tax_rate REAL, lead_days INTEGER,
            created_at TEXT, note TEXT
        );
        CREATE TABLE company_profile (
            id INTEGER PRIMARY KEY, currency TEXT
        );
    """)
    db.execute("INSERT INTO company_profile VALUES (1, ?)", (currency,))
    for index in range(rows):
        item = "Industrial Pump" if index % 2 == 0 else "Control Panel"
        db.execute("INSERT INTO requests VALUES (?, ?, ?, ?, ?)",
                   (index + 1, item, "equipment", 1, "ea"))
        db.execute("INSERT INTO quotes VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                   (index + 1, index + 1, (index % 3) + 1,
                    100 + (index % 2) * 30 + index, 5, 7.5, 4,
                    f"2026-01-{(index // 3) + 1:02d}T10:00:00", "private supplier note"))
    db.commit()
    db.close()


def test_extract_is_read_only_and_excludes_free_text(tmp_path):
    path = tmp_path / "tenant.sqlite"
    make_database(path)
    before = path.read_bytes()
    rows = extract_price_observations(path)
    after = path.read_bytes()
    assert len(rows) == 30
    assert "note" not in rows[0]
    assert "supplier_name" not in rows[0]
    assert rows[0]["currency"] == "NGN"
    assert before == after


def test_audit_requires_currency_and_minimum_data(tmp_path):
    path = tmp_path / "tenant.sqlite"
    make_database(path, rows=8, currency="")
    report = audit_price_dataset(path)
    assert report["read_only"] is True
    assert report["usable_observations"] == 0
    assert report["ready_for_baseline"] is False
    assert "currency_not_recorded" in report["blocking_reasons"]


def test_temporal_split_keeps_future_rows_out_of_training():
    rows = [{"quote_id": i, "created_at": f"2026-01-{i:02d}", "unit_price": i}
            for i in range(1, 11)]
    train, test = temporal_split(rows)
    assert max(row["quote_id"] for row in train) < min(row["quote_id"] for row in test)


def test_group_median_baseline_reports_holdout_metrics():
    path_rows = []
    for index in range(30):
        path_rows.append({
            "quote_id": index + 1,
            "created_at": f"2026-01-{index + 1:02d}",
            "item_key": "pump",
            "category": "equipment",
            "unit": "ea",
            "unit_price": 100 + (index % 4),
            "currency": "NGN",
        })
    result = evaluate_group_median_baseline(path_rows)
    assert result["evaluation"] == "chronological_holdout"
    assert result["train_rows"] == 24
    assert result["test_rows"] == 6
    assert 0 <= result["wape"] < 0.1


def test_wape_and_promotion_gate():
    assert wape([100, 200], [90, 210]) == pytest.approx(0.0666667)
    assert promotion_gate(0.10, 0.20, 0.15)["passed"] is True
    assert promotion_gate(0.18, 0.20, 0.15)["passed"] is False


def test_missing_required_tables_fail_closed(tmp_path):
    path = tmp_path / "empty.sqlite"
    sqlite3.connect(path).close()
    with pytest.raises(Exception):
        extract_price_observations(path)
