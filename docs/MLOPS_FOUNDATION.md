# ProcureAI MLOps Foundation v1

## Scope

This change adds a read-only data-readiness and baseline-evaluation layer for the
first proposed model, procurement price intelligence. It does not train or
deploy a predictive model, add a prediction endpoint, change procurement
decisions, or modify the production database schema.

## Data contract

The extractor reads the active tenant database using the existing
`get_database_path()` context. It opens SQLite in read-only/query-only mode and
uses only structured fields from `requests`, `quotes`, and the workspace
currency in `company_profile`.

It deliberately excludes supplier names and contacts, quotation notes, free-text
site/client details, credentials, and raw documents. Rows with missing currency,
invalid/non-positive quantities or prices, missing units, item labels, or
timestamps are excluded from the price dataset. No currency is inferred from a
geographic location or hard-coded.

## First model KPI contract

- Business outcome: reduce avoidable purchase-price variance without weakening
  technical compliance.
- Primary metric: WAPE (weighted absolute percentage error) on a chronological
  holdout.
- Proposed pilot target: WAPE <= 15%; this is a hypothesis, not a measured result.
- Baseline: historical group median by normalized item, category, and unit,
  falling back to category/unit median and then global median.
- Minimum data readiness: 20 usable quote observations and five distinct items.
  This is a conservative initial gate, not a guarantee of statistical sufficiency.
- Any future candidate must beat the baseline by at least 5% relative and meet
  the approved KPI target before registry promotion.

## Safety and governance

- Extraction is read-only and tenant-scoped.
- No supplier award, purchase order, RFQ, or payment action is automated.
- Currency must be explicit in the tenant workspace; mixed currencies must be
  split into separate evaluation cohorts before modelling.
- Technical compliance remains an independent human approval gate.
- Production model promotion, serving, drift monitoring, and retraining are not
  enabled in this foundation release.

## Commands

```bash
python -m mlops.cli audit
python -m mlops.cli baseline
python -m pytest -q
```

The baseline command exits with status 2 when data readiness requirements are
not met. This is an intentional fail-closed outcome.
