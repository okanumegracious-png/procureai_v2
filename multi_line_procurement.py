"""Relational multi-line procurement schema and legacy single-line backfill.

The dashboard procurement tables remain canonical for the Milestone 04 lifecycle.
This migration adds line-level records without rewriting or deleting legacy rows.
It is executed against the active tenant database selected by procureai_store.
"""
from __future__ import annotations

import json
from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP
import sqlite3

MIGRATION_KEY = "2026-12-23-multiline-procurement-stage-1"


def _stamp() -> str:
    return datetime.utcnow().replace(microsecond=0).isoformat() + "Z"


def _money(value) -> float:
    return float(Decimal(str(value or 0)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def migrate_multi_line_schema(db: sqlite3.Connection) -> None:
    """Create line-level tables and backfill existing dashboard records once.

    DDL uses individual execute calls so the caller's SQLite transaction can
    commit or roll back the schema and data migration together.
    """
    db.execute("""CREATE TABLE IF NOT EXISTS procureai_migrations (
        migration_key TEXT PRIMARY KEY, applied_at TEXT NOT NULL
    )""")

    statements = [
        """CREATE TABLE IF NOT EXISTS request_items (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            request_id INTEGER NOT NULL REFERENCES requests(id) ON DELETE CASCADE,
            line_number INTEGER NOT NULL CHECK(line_number > 0),
            item_code TEXT NOT NULL DEFAULT '',
            description TEXT NOT NULL,
            category TEXT NOT NULL DEFAULT 'General',
            specification TEXT NOT NULL DEFAULT '',
            quantity REAL NOT NULL CHECK(quantity > 0),
            unit TEXT NOT NULL DEFAULT '',
            required_by TEXT,
            currency TEXT NOT NULL DEFAULT 'NGN' CHECK(length(currency)=3),
            budget_unit_price REAL CHECK(budget_unit_price IS NULL OR budget_unit_price >= 0),
            source_type TEXT NOT NULL DEFAULT 'manual'
                CHECK(source_type IN ('manual','boq_import','legacy_backfill')),
            source_document_id TEXT,
            source_page INTEGER CHECK(source_page IS NULL OR source_page > 0),
            extraction_confidence REAL CHECK(extraction_confidence IS NULL OR (extraction_confidence >= 0 AND extraction_confidence <= 1)),
            source_snapshot_json TEXT NOT NULL DEFAULT '{}',
            created_by TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            UNIQUE(request_id, line_number)
        )""",
        "CREATE INDEX IF NOT EXISTS idx_request_items_request ON request_items(request_id,line_number,id)",
        """CREATE TABLE IF NOT EXISTS rfq_item_scopes (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            invitation_id INTEGER NOT NULL,
            request_item_id INTEGER NOT NULL REFERENCES request_items(id) ON DELETE CASCADE,
            scope_status TEXT NOT NULL DEFAULT 'included'
                CHECK(scope_status IN ('included','excluded')),
            created_at TEXT NOT NULL,
            UNIQUE(invitation_id,request_item_id)
        )""",
        "CREATE INDEX IF NOT EXISTS idx_rfq_item_scopes_item ON rfq_item_scopes(request_item_id)",
        """CREATE TABLE IF NOT EXISTS quotation_items (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            quote_id INTEGER NOT NULL REFERENCES quotes(id) ON DELETE CASCADE,
            line_number INTEGER NOT NULL CHECK(line_number > 0),
            request_item_id INTEGER REFERENCES request_items(id) ON DELETE RESTRICT,
            alternative_to_request_item_id INTEGER REFERENCES request_items(id) ON DELETE RESTRICT,
            description TEXT NOT NULL,
            specification TEXT NOT NULL DEFAULT '',
            quantity_quoted REAL CHECK(quantity_quoted IS NULL OR quantity_quoted >= 0),
            unit TEXT NOT NULL DEFAULT '',
            unit_price REAL CHECK(unit_price IS NULL OR unit_price >= 0),
            freight_amount REAL NOT NULL DEFAULT 0 CHECK(freight_amount >= 0),
            tax_rate REAL NOT NULL DEFAULT 0 CHECK(tax_rate >= 0),
            tax_amount REAL NOT NULL DEFAULT 0 CHECK(tax_amount >= 0),
            line_subtotal REAL NOT NULL DEFAULT 0 CHECK(line_subtotal >= 0),
            line_total REAL NOT NULL DEFAULT 0 CHECK(line_total >= 0),
            currency TEXT NOT NULL DEFAULT 'NGN' CHECK(length(currency)=3),
            delivery_days INTEGER CHECK(delivery_days IS NULL OR delivery_days >= 0),
            payment_days INTEGER CHECK(payment_days IS NULL OR payment_days >= 0),
            line_status TEXT NOT NULL DEFAULT 'quoted'
                CHECK(line_status IN ('quoted','partial','not_quoted','alternative','withdrawn')),
            source_type TEXT NOT NULL DEFAULT 'manual'
                CHECK(source_type IN ('manual','supplier_portal','legacy_backfill')),
            source_snapshot_json TEXT NOT NULL DEFAULT '{}',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            UNIQUE(quote_id,line_number),
            CHECK(request_item_id IS NOT NULL OR alternative_to_request_item_id IS NOT NULL OR line_status='not_quoted')
        )""",
        "CREATE INDEX IF NOT EXISTS idx_quotation_items_quote ON quotation_items(quote_id,line_number)",
        "CREATE INDEX IF NOT EXISTS idx_quotation_items_request_item ON quotation_items(request_item_id)",
        """CREATE TABLE IF NOT EXISTS order_items (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            order_id INTEGER NOT NULL REFERENCES orders(id) ON DELETE CASCADE,
            line_number INTEGER NOT NULL CHECK(line_number > 0),
            request_item_id INTEGER NOT NULL REFERENCES request_items(id) ON DELETE RESTRICT,
            quote_item_id INTEGER REFERENCES quotation_items(id) ON DELETE RESTRICT,
            description TEXT NOT NULL,
            specification TEXT NOT NULL DEFAULT '',
            quantity REAL NOT NULL CHECK(quantity > 0),
            unit TEXT NOT NULL DEFAULT '',
            unit_price REAL NOT NULL CHECK(unit_price >= 0),
            freight_amount REAL NOT NULL DEFAULT 0 CHECK(freight_amount >= 0),
            tax_amount REAL NOT NULL DEFAULT 0 CHECK(tax_amount >= 0),
            discount_amount REAL NOT NULL DEFAULT 0 CHECK(discount_amount >= 0),
            line_total REAL NOT NULL CHECK(line_total >= 0),
            currency TEXT NOT NULL DEFAULT 'NGN' CHECK(length(currency)=3),
            source_type TEXT NOT NULL DEFAULT 'manual'
                CHECK(source_type IN ('manual','legacy_backfill','amendment')),
            source_snapshot_json TEXT NOT NULL DEFAULT '{}',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            UNIQUE(order_id,line_number)
        )""",
        "CREATE INDEX IF NOT EXISTS idx_order_items_order ON order_items(order_id,line_number)",
        "CREATE INDEX IF NOT EXISTS idx_order_items_request_item ON order_items(request_item_id)",
        """CREATE TABLE IF NOT EXISTS item_award_decisions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            request_item_id INTEGER NOT NULL REFERENCES request_items(id) ON DELETE RESTRICT,
            quote_item_id INTEGER REFERENCES quotation_items(id) ON DELETE RESTRICT,
            order_item_id INTEGER REFERENCES order_items(id) ON DELETE RESTRICT,
            supplier_id INTEGER NOT NULL REFERENCES suppliers(id) ON DELETE RESTRICT,
            awarded_quantity REAL NOT NULL CHECK(awarded_quantity >= 0),
            status TEXT NOT NULL CHECK(status IN ('proposed','approved','rejected','superseded','withdrawn')),
            rationale TEXT NOT NULL DEFAULT '',
            decided_by TEXT NOT NULL DEFAULT '',
            decided_at TEXT,
            created_at TEXT NOT NULL
        )""",
        "CREATE INDEX IF NOT EXISTS idx_item_awards_request_item ON item_award_decisions(request_item_id,status)",
        "CREATE INDEX IF NOT EXISTS idx_item_awards_order_item ON item_award_decisions(order_item_id)",
        """CREATE TABLE IF NOT EXISTS goods_receipt_items (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            receipt_id INTEGER NOT NULL REFERENCES goods_receipts(id) ON DELETE CASCADE,
            order_item_id INTEGER NOT NULL REFERENCES order_items(id) ON DELETE RESTRICT,
            line_number INTEGER NOT NULL CHECK(line_number > 0),
            quantity_received REAL NOT NULL CHECK(quantity_received > 0),
            accepted_quantity REAL NOT NULL CHECK(accepted_quantity >= 0 AND accepted_quantity <= quantity_received),
            rejected_quantity REAL NOT NULL DEFAULT 0 CHECK(rejected_quantity >= 0),
            condition TEXT NOT NULL CHECK(condition IN ('intact','damaged','expired','mixed','rejected')),
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            CHECK(abs(rejected_quantity - (quantity_received - accepted_quantity)) < 0.000001)
        )""",
        "CREATE INDEX IF NOT EXISTS idx_receipt_items_receipt ON goods_receipt_items(receipt_id,line_number)",
        "CREATE INDEX IF NOT EXISTS idx_receipt_items_order_item ON goods_receipt_items(order_item_id)",
        """CREATE TABLE IF NOT EXISTS supplier_invoice_items (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            supplier_invoice_id INTEGER NOT NULL REFERENCES supplier_invoices(id) ON DELETE CASCADE,
            order_item_id INTEGER NOT NULL REFERENCES order_items(id) ON DELETE RESTRICT,
            line_number INTEGER NOT NULL CHECK(line_number > 0),
            quantity_billed REAL CHECK(quantity_billed IS NULL OR quantity_billed > 0),
            unit_price REAL CHECK(unit_price IS NULL OR unit_price >= 0),
            line_amount REAL NOT NULL CHECK(line_amount >= 0),
            tax_amount REAL NOT NULL DEFAULT 0 CHECK(tax_amount >= 0),
            freight_amount REAL NOT NULL DEFAULT 0 CHECK(freight_amount >= 0),
            discount_amount REAL NOT NULL DEFAULT 0 CHECK(discount_amount >= 0),
            currency TEXT NOT NULL DEFAULT 'NGN' CHECK(length(currency)=3),
            source_type TEXT NOT NULL DEFAULT 'manual'
                CHECK(source_type IN ('manual','ocr','legacy_backfill')),
            source_snapshot_json TEXT NOT NULL DEFAULT '{}',
            created_at TEXT NOT NULL,
            UNIQUE(supplier_invoice_id,line_number)
        )""",
        "CREATE INDEX IF NOT EXISTS idx_supplier_invoice_items_invoice ON supplier_invoice_items(supplier_invoice_id,line_number)",
        "CREATE INDEX IF NOT EXISTS idx_supplier_invoice_items_order_item ON supplier_invoice_items(order_item_id)",
    ]
    for statement in statements:
        db.execute(statement)

    if db.execute("SELECT 1 FROM procureai_migrations WHERE migration_key=?", (MIGRATION_KEY,)).fetchone():
        return

    stamp = _stamp()

    # Each historic dashboard request becomes one canonical line. Original
    # request columns remain untouched and continue to serve older code paths.
    for row in db.execute("SELECT * FROM requests ORDER BY id").fetchall():
        db.execute("""INSERT OR IGNORE INTO request_items
            (request_id,line_number,item_code,description,category,specification,quantity,unit,
             required_by,currency,source_type,source_snapshot_json,created_at,updated_at)
            VALUES(?,1,?,?,?,?,?,?,?,?, 'legacy_backfill',?,?,?)""",
            (row["id"], str(row["code"]) + "-001", row["material"], row["category"],
             row["additional_information"] if "additional_information" in row.keys() else "",
             row["quantity"], row["unit"], row["required_by"], "NGN",
             json.dumps({"legacy_request_id": row["id"], "legacy_request_code": row["code"]}, sort_keys=True),
             row["created_at"] or stamp, row["created_at"] or stamp))

    # A legacy quotation becomes a one-line offer linked to the backfilled
    # request line. Freight is kept on that line so the historical total is
    # reconstructable; future line allocation is explicit in Stage 2.
    for row in db.execute("""SELECT q.*,r.quantity request_quantity,r.unit request_unit,
            r.material request_material,r.category request_category,r.required_by,
            r.additional_information,ri.id request_item_id
        FROM quotes q JOIN requests r ON r.id=q.request_id
        JOIN request_items ri ON ri.request_id=r.id AND ri.line_number=1
        ORDER BY q.id""").fetchall():
        qty = float(row["request_quantity"])
        price = float(row["unit_price"])
        subtotal = _money(Decimal(str(qty)) * Decimal(str(price)))
        tax = _money(Decimal(str(subtotal)) * Decimal(str(row["tax_rate"] or 0)) / Decimal("100"))
        freight = _money(row["freight"])
        db.execute("""INSERT OR IGNORE INTO quotation_items
            (quote_id,line_number,request_item_id,description,specification,quantity_quoted,unit,
             unit_price,freight_amount,tax_rate,tax_amount,line_subtotal,line_total,currency,
             delivery_days,payment_days,line_status,source_type,source_snapshot_json,created_at,updated_at)
            VALUES(?,1,?,?,?,?,?,?,?,?,?,?,?,?,?,?,'quoted','legacy_backfill',?,?,?)""",
            (row["id"], row["request_item_id"], row["request_material"], row["additional_information"] or "",
             qty, row["request_unit"], price, freight, float(row["tax_rate"] or 0), tax,
             subtotal, _money(subtotal + tax + freight), "NGN", row["lead_days"], row["payment_days"],
             json.dumps({"legacy_quote_id": row["id"], "legacy_header_freight": freight}, sort_keys=True),
             row["created_at"] or stamp, row["created_at"] or stamp))

    # Existing purchase orders are retained as headers and get one line-level
    # snapshot. Quote linkage is optional for historic/manual orders.
    for row in db.execute("""SELECT o.*,r.material,r.unit,r.additional_information,
            ri.id request_item_id,qi.id quote_item_id
        FROM orders o JOIN requests r ON r.id=o.request_id
        JOIN request_items ri ON ri.request_id=r.id AND ri.line_number=1
        LEFT JOIN quotation_items qi ON qi.quote_id=o.quote_id AND qi.line_number=1
        ORDER BY o.id""").fetchall():
        qty = float(row["quantity"])
        price = float(row["unit_price"])
        db.execute("""INSERT OR IGNORE INTO order_items
            (order_id,line_number,request_item_id,quote_item_id,description,specification,quantity,unit,
             unit_price,freight_amount,tax_amount,discount_amount,line_total,currency,source_type,
             source_snapshot_json,created_at,updated_at)
            VALUES(?,1,?,?,?,?,?,?,?,?,?,0,?,'NGN','legacy_backfill',?,?,?)""",
            (row["id"], row["request_item_id"], row["quote_item_id"], row["material"],
             row["additional_information"] or "", qty, row["unit"], price,
             _money(row["freight"]), _money(row["tax"]), _money(row["total"]),
             json.dumps({"legacy_order_id": row["id"], "legacy_order_code": row["code"]}, sort_keys=True),
             row["created_at"] or stamp, row["created_at"] or stamp))

        order_item = db.execute("SELECT id FROM order_items WHERE order_id=? AND line_number=1", (row["id"],)).fetchone()
        quote_item = row["quote_item_id"]
        status = "approved" if str(row["status"]).casefold() == "approved" else (
            "rejected" if str(row["status"]).casefold() == "rejected" else "proposed")
        rationale_row = db.execute("SELECT buyer_rationale,recorded_by,recorded_at FROM award_explanations WHERE order_id=?", (row["id"],)).fetchone()
        rationale = rationale_row["buyer_rationale"] if rationale_row else (row["decision_note"] or "")
        decided_by = rationale_row["recorded_by"] if rationale_row else "system migration"
        decided_at = rationale_row["recorded_at"] if rationale_row else row["created_at"]
        # A pre-existing/manual decision already linked to this order line is
        # preserved. The migration must not duplicate it when repairing a
        # partially applied schema whose migration marker is absent.
        db.execute("""INSERT INTO item_award_decisions
            (request_item_id,quote_item_id,order_item_id,supplier_id,awarded_quantity,status,
             rationale,decided_by,decided_at,created_at)
            SELECT ?,?,?,?,?,?,?,?,?,?
            WHERE NOT EXISTS (
                SELECT 1 FROM item_award_decisions
                WHERE request_item_id=? AND order_item_id=?
            )""",
            (row["request_item_id"], quote_item, order_item["id"], row["supplier_id"], qty,
             status, rationale, decided_by, decided_at, stamp,
             row["request_item_id"], order_item["id"]))

    # Preserve receipt-level quantities as one legacy line per receipt.
    for row in db.execute("""SELECT gr.*,oi.id order_item_id FROM goods_receipts gr
        JOIN order_items oi ON oi.order_id=gr.order_id AND oi.line_number=1
        ORDER BY gr.id""").fetchall():
        received = float(row["quantity_received"])
        accepted = float(row["accepted_quantity"])
        rejected = max(0.0, _money(received - accepted))
        db.execute("""INSERT INTO goods_receipt_items
            (receipt_id,order_item_id,line_number,quantity_received,accepted_quantity,
             rejected_quantity,condition,notes,created_at)
            SELECT ?,?,1,?,?,?,?,?,?
            WHERE NOT EXISTS (
                SELECT 1 FROM goods_receipt_items
                WHERE receipt_id=? AND order_item_id=? AND line_number=1
            )""",
            (row["id"], row["order_item_id"], received, accepted, rejected,
             row["condition"], row["notes"] or "", row["created_at"] or stamp,
             row["id"], row["order_item_id"]))

    # Legacy supplier invoice amount remains a single line total. When a billed
    # quantity exists it is preserved; no quantity is inferred when absent.
    for row in db.execute("""SELECT i.*,oi.id order_item_id FROM supplier_invoices i
        JOIN order_items oi ON oi.order_id=i.order_id AND oi.line_number=1
        ORDER BY i.id""").fetchall():
        billed = row["quantity_billed"]
        unit_price = (_money(Decimal(str(row["amount"])) / Decimal(str(billed)))
                      if billed not in (None, 0) else None)
        db.execute("""INSERT OR IGNORE INTO supplier_invoice_items
            (supplier_invoice_id,order_item_id,line_number,quantity_billed,unit_price,line_amount,
             tax_amount,freight_amount,discount_amount,currency,source_type,source_snapshot_json,created_at)
            VALUES(?,?,1,?,?,?,0,0,0,?,'legacy_backfill',?,?)""",
            (row["id"], row["order_item_id"], billed, unit_price, _money(row["amount"]),
             row["currency"] or "NGN",
             json.dumps({"legacy_invoice_id": row["id"], "legacy_header_amount": row["amount"]}, sort_keys=True),
             row["created_at"] or stamp))

    # RFQ invitations were historically request-scoped. Backfill every current
    # line as included so existing invitations retain their original scope.
    invite_table = db.execute("""SELECT 1 FROM sqlite_master
        WHERE type='table' AND name='supplier_rfq_invites'""").fetchone()
    if invite_table:
        for row in db.execute("""SELECT i.id invitation_id,ri.id request_item_id
            FROM supplier_rfq_invites i JOIN request_items ri ON ri.request_id=i.request_id""").fetchall():
            db.execute("""INSERT OR IGNORE INTO rfq_item_scopes
                (invitation_id,request_item_id,scope_status,created_at)
                VALUES(?,?, 'included', ?)""", (row["invitation_id"], row["request_item_id"], stamp))

    db.execute("INSERT INTO procureai_migrations(migration_key,applied_at) VALUES(?,?)", (MIGRATION_KEY, stamp))
