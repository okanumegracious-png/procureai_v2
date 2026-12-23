# ProcureAI — Procurement & Project Operations Platform

**Production:** https://procureaiv2-production.up.railway.app/welcome

ProcureAI manages procurement from project intake and purchase requests through supplier sourcing, quotation capture, bid evaluation, purchase-order approval, invoicing, delivery tracking and job completion reporting.

Security note: Never publish demo credentials, API keys, OAuth tokens, or production passwords in source files or documentation. Configure secrets in the hosting provider's environment variables.

## Operating principles

**AI assists. Calculations are traceable. People approve.**

ProcureAI does not treat an AI recommendation or an emailed request for quotation as an award or purchase commitment. Purchase orders require internal human approval and the applicable buyer and supplier checks.

## Technology

- **Backend:** Python 3.11, FastAPI and Uvicorn.
- **Frontend:** HTML, CSS and vanilla JavaScript.
- **Database:** SQLite with WAL mode and a shared `PROCUREAI_DB_PATH`.
- **Production storage:** Railway Volume mounted at `/data`; the Docker image configures `/data/procureai.db`.
- **Email:** Gmail API OAuth, with optional HTTPS provider support.
- **AI:** Optional OpenAI integration; deterministic rules remain available when no API key is configured.
- **Hosting and source control:** Railway and GitHub.

## Main procurement workflow

1. Create a project with location, budget, category, priority and duration.
2. Add one or more purchase requests to the project.
3. Source suppliers and complete supplier verification.
4. Send a formal RFQ and record supplier quotations.
5. Capture structured quotations manually or parse a supplier message with Magic Extraction. Multi-line supplier messages can be split into independently priced line items for administrator selection.
6. Record buyer confirmation of requirements, budget and delivery.
7. Run bid analysis and review commercial, delivery and supplier risks.
8. Generate a purchase-order proposal and obtain human approval.
9. Generate and track invoices from approved orders.
10. Record project progress, delivery evidence and job completion reports.
11. Complete or archive the project while preserving its records.

## Approval controls

- Requests must belong to an active managed project before analysis or PO processing.
- Buyer confirmation must be recorded as confirmed, with explicit budget and delivery acceptance.
- Supplier verification and successful RFQ dispatch are checked before dashboard PO creation.
- Buyer confirmation and supplier verification are rechecked at approval time.
- Each quotation starts with technical compliance set to pending; an administrator must record evidence and mark it compliant before a PO proposal or approval.
- Bid analysis separates project budget, existing approved/pending commitments, delivery, supplier verification and technical compliance. A missing project budget is explicitly reported rather than treated as a pass.
- AI recommendations never approve or award a supplier automatically.
- Completed, cancelled and terminated projects cannot progress through procurement.

## Data protection and backups

The SQLite database is stored at `PROCUREAI_DB_PATH`. In production this resolves to `/data/procureai.db` on the Railway Volume.

ProcureAI can create a consistent SQLite online backup, verify it with `PRAGMA integrity_check`, and retain the seven newest backup files. Automatic backup checks run hourly and create a backup when the latest one is at least 24 hours old. Administrators can inspect backups and request an immediate backup through:

- `GET /api/admin/database/backups`
- `POST /api/admin/database/backups`

These backups are stored on the same Railway Volume as the live database. The Company setup page lets an administrator download a backup for independent storage and run an isolated restore verification. The verification copies the selected backup into a temporary database, checks SQLite integrity and foreign keys, and never overwrites the live database. Download a verified copy to independent storage regularly: same-volume copies are not off-site disaster recovery. A full operational restore into a replacement production service still requires a controlled maintenance procedure.

## Local development

```bash
python -m pip install -r requirements.txt
uvicorn main:app --reload
```

Configure the required administrator credentials and email settings in environment variables. Never commit API keys, OAuth secrets, passwords, production databases or backup files.

## Technical compliance review

Dashboard quotations can be reviewed through `POST /api/quotes/{quote_id}/technical-review` with `status` set to `compliant`, `deviation`, `non_compliant` or `pending`, plus evidence notes. Workflow API quotations use `POST /api/v1/workflows/quotations/{quotation_id}/technical-review` with the API key. Marking a quote compliant requires written notes; editing its commercial quotation resets the review to pending. The purchase-order creation and approval paths recheck the review status.

## Automated checks

```bash
python -m compileall -q app.py main.py procureai_store.py agentic tests
python -m pytest -q
```

## Current architecture note

The dashboard procurement register and the namespaced BOQ/workflow API currently use distinct table families inside the same SQLite database. They are not yet a single canonical supplier/quotation record set. Do not assume a supplier or quotation created in one workflow is automatically available in the other. A safe, ID-preserving consolidation migration is tracked as a separate hardening task; no existing production records should be deleted or silently merged.


## Continuous integration

GitHub Actions runs Python compilation and the regression suite on pull requests and pushes to `main`. The suite covers database backup integrity/restore checks, procurement approval gates, technical-review migrations, multi-line supplier quotation parsing, authenticated API/CSRF behaviour, the main buyer → quotation → technical review → RFQ dispatch gate sequence, invoice generation/payment, job completion reports with before/after evidence, project completion and project termination. Integration tests use temporary SQLite databases and do not connect to production data.


## Traceable procurement lifecycle

The authenticated dashboard APIs extend the existing purchase-request, quotation and purchase-order records. They do not create a second procurement register.

- `GET /api/requests/{request_id}/procurement-record` reconstructs the request, supplier invitations, quotations, purchase orders, receipts, invoices and lifecycle events.
- `GET /api/requests/{request_id}/quotation-comparison` exposes the separate technical gate and explainable commercial score components.
- `POST /api/quotes/{quote_id}/evaluation` records criterion-level technical evidence. A mandatory failure blocks commercial ranking; technical status is never blended into the commercial score.
- Commercial scoring is currently transparent and fixed-weight: landed price 70%, delivery lead time 20%, payment terms 10%. The method and component formulas are returned by the API. Only technically compliant quotations are ranked.
- `GET/POST /api/orders/{order_id}/award-explanation` reads and records the system evidence summary and buyer's written award rationale separately.
- `POST /api/orders/{order_id}/receipts` records partial or full physical receipts, accepted quantity, condition and over/under-delivery variance. Only approved orders can receive goods.
- `POST /api/receipts/{receipt_id}/evidence` stores private JPEG, PNG, WEBP or PDF delivery evidence (maximum 12 MB per file); `GET /api/receipt-evidence/{evidence_id}` requires an authenticated workspace session.
- `POST /api/orders/{order_id}/supplier-invoices` records a supplier invoice and performs a three-way PO / accepted-receipt / invoice amount comparison. New receipts automatically refresh existing invoice reconciliations.
- `GET /api/orders/{order_id}/reconciliation` returns receipt and invoice reconciliation details.

Current model limitation: the dashboard purchase order is a single-line order. Invoice matching allocates PO tax and freight pro rata by accepted quantity; it does not yet support invoice line items, line-specific tax, discounts, retention or multi-line PO schedules. Supplier invoice files are not yet uploaded through this API. The existing invoices generated by ProcureAI remain separate from supplier-submitted invoice records. All lifecycle endpoints are session- and CSRF-protected by the existing browser middleware and operate within the active tenant database.


## Multi-line procurement foundation — Stage 1

The Stage 1 migration adds relational line-level tables to the existing dashboard procurement register while retaining the legacy request, quotation and purchase-order header columns for compatibility. Existing single-line records are backfilled into one line each; source IDs and original header records are preserved.

New tenant-database tables:
- `request_items`: canonical BOQ/request lines, stable line identity, specification, quantity/unit, source-document metadata and extraction confidence.
- `rfq_item_scopes`: invitation-to-request-line scope. Existing request-wide invitations are backfilled to include every existing request line.
- `quotation_items`: supplier quotation lines, including partial/alternative offer relationships and line-level commercial values.
- `item_award_decisions`: auditable proposed/approved/rejected award decisions and awarded quantities by request line.
- `order_items`: purchase-order lines linked to request and quotation lines.
- `goods_receipt_items`: receipt quantities, accepted/rejected quantities and condition by PO line.
- `supplier_invoice_items`: supplier invoice lines linked to PO lines, preserving billed quantity and amount.

The migration is idempotent, runs in the active tenant database context, and records its version in `procureai_migrations`. It does not modify production data at development time, merge the separate `workflow_*` tables into the dashboard register, or remove legacy columns. Multi-line APIs, UI, award execution and line-level reconciliation are subsequent stages; the schema alone does not claim those workflows are active.
