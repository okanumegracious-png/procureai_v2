"""Read-only, tenant-scoped procurement dataset extraction.

Only structured fields required for price benchmarking are exported. Supplier
contacts, notes, free-text site details, project/client names and credentials are
intentionally excluded.
"""
from __future__ import annotations

import re
import sqlite3
from pathlib import Path
from typing import Any

from procureai_store import get_database_path

REQUIRED_TABLES = {"requests", "quotes"}
REQUIRED_COLUMNS = {
    "requests": {"id", "material", "category", "quantity", "unit"},
    "quotes": {"id", "request_id", "supplier_id", "unit_price", "freight",
               "tax_rate", "lead_days", "created_at"},
}
EXPORT_FIELDS = (
    "quote_id", "request_id", "supplier_id", "item_key", "category",
    "quantity", "unit", "unit_price", "freight", "tax_rate",
    "lead_days", "created_at", "currency",
)


class DatasetNotReady(RuntimeError):
    """Raised when the current tenant database cannot support a safe extract."""


def _read_only_connection(path: Path) -> sqlite3.Connection:
    if not path.is_file():
        raise DatasetNotReady("The current workspace database does not exist yet.")
    uri = path.resolve().as_uri() + "?mode=ro"
    db = sqlite3.connect(uri, uri=True, timeout=10)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA query_only = ON")
    return db


def _columns(db: sqlite3.Connection, table: str) -> set[str]:
    return {row["name"] for row in db.execute(f"PRAGMA table_info({table})")}


def normalize_item(value: Any) -> str:
    """Normalize an item label for grouping; retain no unrelated free-text fields."""
    text = str(value or "").casefold().strip()
    return re.sub(r"[^a-z0-9]+", " ", text).strip()


def extract_price_observations(database_path: str | Path | None = None) -> list[dict]:
    """Return a PII-minimized quote dataset from the active tenant database."""
    path = Path(database_path) if database_path else get_database_path()
    db = _read_only_connection(path)
    try:
        tables = {row["name"] for row in db.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        )}
        missing_tables = REQUIRED_TABLES - tables
        if missing_tables:
            raise DatasetNotReady(
                "Required procurement tables are missing: " + ", ".join(sorted(missing_tables))
            )
        for table, required in REQUIRED_COLUMNS.items():
            missing = required - _columns(db, table)
            if missing:
                raise DatasetNotReady(
                    f"Table {table} is missing required columns: {', '.join(sorted(missing))}"
                )

        currency = ""
        if "company_profile" in tables and "currency" in _columns(db, "company_profile"):
            row = db.execute("SELECT currency FROM company_profile WHERE id=1").fetchone()
            currency = str(row["currency"] or "").strip().upper() if row else ""

        rows = db.execute("""
            SELECT q.id AS quote_id, q.request_id, q.supplier_id,
                   r.material, r.category, r.quantity, r.unit,
                   q.unit_price, q.freight, q.tax_rate, q.lead_days, q.created_at
            FROM quotes AS q
            INNER JOIN requests AS r ON r.id = q.request_id
            ORDER BY q.created_at ASC, q.id ASC
        """).fetchall()

        result = []
        for row in rows:
            item_key = normalize_item(row["material"])
            unit = str(row["unit"] or "").strip().casefold()
            category = str(row["category"] or "").strip().casefold()
            try:
                quantity = float(row["quantity"])
                unit_price = float(row["unit_price"])
                freight = float(row["freight"] or 0)
                tax_rate = float(row["tax_rate"] or 0)
                lead_days = int(row["lead_days"] or 0)
            except (TypeError, ValueError, OverflowError):
                continue
            created_at = str(row["created_at"] or "").strip()
            if (not item_key or not unit or quantity <= 0 or unit_price <= 0
                    or not created_at or not currency):
                continue
            result.append({
                "quote_id": int(row["quote_id"]),
                "request_id": int(row["request_id"]),
                "supplier_id": int(row["supplier_id"]),
                "item_key": item_key,
                "category": category,
                "quantity": quantity,
                "unit": unit,
                "unit_price": unit_price,
                "freight": max(0.0, freight),
                "tax_rate": max(0.0, tax_rate),
                "lead_days": max(0, lead_days),
                "created_at": created_at,
                "currency": currency,
            })
        return result
    finally:
        db.close()


def audit_price_dataset(database_path: str | Path | None = None) -> dict:
    """Return a non-sensitive readiness summary; never return source records."""
    path = Path(database_path) if database_path else get_database_path()
    db = _read_only_connection(path)
    try:
        tables = {row["name"] for row in db.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        )}
        missing = sorted(REQUIRED_TABLES - tables)
        table_counts = {}
        for table in sorted(REQUIRED_TABLES & tables):
            table_counts[table] = int(db.execute(
                f"SELECT COUNT(*) FROM {table}"
            ).fetchone()[0])
        db.close()
        observations = extract_price_observations(path) if not missing else []
        distinct_items = len({row["item_key"] for row in observations})
        currency = sorted({row["currency"] for row in observations})
        return {
            "dataset": "procurement_price_observations",
            "read_only": True,
            "source_tables": sorted(REQUIRED_TABLES & tables),
            "missing_tables": missing,
            "source_row_counts": table_counts,
            "usable_observations": len(observations),
            "distinct_items": distinct_items,
            "currencies": currency,
            "ready_for_baseline": len(observations) >= 20 and distinct_items >= 5,
            "blocking_reasons": (
                (["missing_required_tables"] if missing else [])
                + (["fewer_than_20_usable_observations"] if len(observations) < 20 else [])
                + (["fewer_than_5_distinct_items"] if distinct_items < 5 else [])
                + (["currency_not_recorded"] if not currency else [])
            ),
        }
    finally:
        try:
            db.close()
        except Exception:
            pass
