# ProcureAI MLOps Foundation v1

## Actual data layout
The master SQLite database contains `procureai_tenants`. Each active tenant has
an independent workspace database. The default tenant uses the master database;
other tenant paths must resolve beneath its `workspaces` directory. The extractor
resolves one workspace at a time and never pools data across companies.

Within a workspace it reads structured fields from `requests`, `quotes`, and
`company_profile`. Currency comes from the workspace profile, never inference.
Supplier identities/contact details, quotation notes, request site/client details,
user identities and raw documents are excluded.

## Model and KPI contract
- Model: `procurement_price_v1`
- Outcome: reduce avoidable purchase-price variance without weakening technical compliance.
- KPI: WAPE on a chronological holdout of unseen purchase requests.
- Proposed pilot target: WAPE <= 15%; a hypothesis, not an achieved result.
- Baseline: historical median by item/category/unit with category/unit and global fallback.
- Candidate: random-forest regression using item/category/unit, quantity and calendar features.
- Candidate must beat the same temporal baseline by >=5% relative and meet the KPI target.
- Quotes from one purchase request are kept together in one split.
- One workspace and one currency per experiment; no FX conversion or cross-tenant training.

## Readiness
Baseline requires >=20 usable quotes, >=5 items, >=10 distinct requests, one currency.
Candidate requires >=50 usable quotes, >=10 items, >=20 distinct requests, one currency.
These are minimum engineering gates, not guarantees of statistical sufficiency.

## Commands
```bash
python -m mlops.cli audit
python -m mlops.cli audit --tenant-id default
python -m mlops.cli baseline --tenant-id default
pip install -r mlops/requirements.txt
python -m mlops.cli evaluate --tenant-id default --output candidate.joblib
```

Artifacts are saved only when both KPI gates pass. Passing offline evaluation
does not authorize production deployment; business-owner approval, registry,
monitoring and rollback remain required.

## Temporary production evaluation endpoint
The API exposes `GET /api/mlops/price-intelligence/evaluate` only when
`PROCUREAI_MLOPS_AUDIT_ENABLED=true`. The flag is deliberately not enabled by
this change. The existing browser-session middleware authenticates the request;
the endpoint then verifies the default password-authenticated administrator or
the signed-in workspace user's `admin` membership. Tenant selection comes only
from the authenticated session, never a query parameter.

The endpoint reads one workspace in SQLite read-only mode, evaluates the
chronological baseline and (when data-ready) the Random Forest candidate in
memory, and returns aggregate counts and metrics only. It does not return
tenant IDs, company names, item names, quote/request IDs, supplier details,
notes, project/client/site fields, database paths or raw observations. It
does not persist a model, artifact, report or procurement record. Responses
are marked `Cache-Control: no-store`. Cross-tenant pooling is disabled.

Railway currently builds this service with Railpack, so the pinned scikit-learn
and joblib packages are also declared in the root `requirements.txt` (and in
`mlops/requirements.txt` for isolated CLI use). The Dockerfile installs the same
MLOps requirements and copies the package for Docker-based deployments.
Scikit-learn remains lazily imported when an administrator requests evaluation,
not at application startup. This increases the image size; it does not change
procurement logic.

### Enable, run and roll back
1. Review and merge the feature branch only after CI passes.
2. Deploy the reviewed commit with `PROCUREAI_MLOPS_AUDIT_ENABLED` unset or
   false. Confirm the route returns 404 while disabled.
3. Enable `PROCUREAI_MLOPS_AUDIT_ENABLED=true` in the intended Railway
   environment and redeploy.
4. While signed in as the workspace administrator, request
   `/api/mlops/price-intelligence/evaluate`. Save only the aggregate response
   needed for the KPI review. Do not expose the endpoint to suppliers or members.
5. Disable the flag and redeploy to close the temporary endpoint. A code rollback
   can also remove the endpoint and optional runtime dependency.

No endpoint has been enabled or deployed by this code change. A passing
candidate is not production-approved; keep human approval and the existing
procurement decision gates in place.

This code change has not queried the production database. Railway mounts the
persistent volume at `/data`; this GitHub editing environment cannot read that
volume. Real baseline/model metrics must run against an approved read-only
snapshot or a read-only execution context inside the Railway service.
