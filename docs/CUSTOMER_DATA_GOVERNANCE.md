# Customer Data Governance and Price Intelligence Beta

## Product position

ProcureAI's procurement history is the source of truth. Price intelligence is a development capability, not a production prediction service. The customer-facing Data & Intelligence workspace reports aggregate data readiness and explains the beta roadmap. It does not generate prices, savings claims, supplier rankings, or purchase recommendations.

## Data captured

The application continues to capture operational procurement records through its existing workflows, including purchase requests and supplier quotations. The readiness audit reads structured fields from the current authenticated workspace's `requests`, `quotes`, and `company_profile` tables. It reports aggregate counts and readiness blockers only.

The current extractor excludes supplier identity/contact fields, quotation notes, user identities, project/client/site details, and raw documents from model features. It does not infer currency; it reads the workspace currency setting. Invalid or incomplete observations are excluded from the usable-observation count.

## Tenant isolation

- Each company has its own workspace database.
- The dashboard and API evaluate only the authenticated workspace.
- The API does not accept a tenant ID from the browser.
- No cross-tenant pooling, training, or inference is enabled.
- The status endpoint returns aggregate readiness information, not source rows or identifiers.

## Customer contribution preference

The workspace administrator can opt in or out using the Data & Intelligence page. The default is opted out. Each change is appended to `procureai_data_consent` inside that workspace database with the choice, policy version, actor and timestamp.

**Important:** In this beta, saving an opt-in records the customer's preference for possible future model-improvement participation. It does not trigger an export, move records to a shared dataset, enable cross-customer training, or start a model-training job. Those capabilities remain disabled until a separately reviewed governance design, customer-facing explanation, safeguards and release approval are in place. Existing service processing needed to operate the customer's own workspace is separate from optional model-improvement contribution.

Only workspace administrators can read or change the preference through the new endpoints. A customer can revoke the preference at any time; the latest recorded choice is authoritative for future programme decisions.

## Readiness thresholds

- Baseline evaluation: at least 20 usable quotations, 5 distinct items, 10 distinct purchase requests and one workspace currency.
- Candidate model evaluation: at least 50 usable quotations, 10 distinct items, 20 distinct purchase requests and one workspace currency.

These are minimum engineering gates, not evidence of statistical sufficiency. A passing threshold does not establish model quality.

## Model and KPI status

- Model ID: `procurement_price_v1`
- Business outcome: reduce avoidable purchase-price variance without weakening technical compliance.
- KPI: WAPE on a chronological holdout of unseen purchase requests.
- Proposed pilot target: WAPE <= 15%, still a hypothesis and not an achieved result.
- Candidate promotion also requires at least 5% relative improvement over the measured baseline.
- Human approval remains mandatory.

The model remains in development. No production predictions, automated supplier awards, purchase-order creation, RFQ dispatch or payment actions are driven by this model.

## Beta customer-facing wording

> ProcureAI Price Intelligence is in development. As your team records genuine purchase requests and supplier quotations, ProcureAI can assess how complete and useful your procurement history is for future benchmarking and forecasting. Predictions are not currently available. Your workspace remains separate, and optional model-improvement participation is off by default.

## Operational controls before any shared training

Before enabling any cross-customer contribution or training, the product owner must separately approve:
1. A clear data-use notice and customer opt-in scope.
2. Data minimization, de-identification and re-identification risk review.
3. Tenant-level export and deletion/withdrawal handling.
4. Access controls, audit trail, retention and incident response.
5. A documented training dataset lineage and evaluation protocol.
6. A model card, KPI results, bias/segment checks, rollback plan and human approval.
7. Applicable legal/privacy review for the jurisdictions and customer contracts involved.

Until then, keep the contribution preference as a recorded future preference only and keep cross-tenant training disabled.
