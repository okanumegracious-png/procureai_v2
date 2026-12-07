# ProcureAI v2 technical and functional audit

**Audit date:** 7 December 2026  
**Repository:** `okanumegracious-png/procureai_v2`  
**Working branch:** `feature/ap-saas-foundation`  
**Pull request:** #97 (draft, open)

## Scope reviewed

The review covered the existing FastAPI procurement routes, tenant database routing, supplier RFQ dispatch and supplier portal, quotation and purchase-order transitions, invoice creation and billing quota helpers, project lifecycle routes, and the related regression tests.

No production environment, production database, live email provider, Bachs account, or Railway staging environment was accessed or changed.

## Fixes committed to PR #97

- **Invoice duplication:** invoice creation performs a read-only duplicate check, reserves quota before opening the tenant write transaction, then rechecks under a serialized SQLite write lock before allocating an invoice number. This avoids a same-file lock when the default workspace shares its database with the billing master store. The unique order and invoice-number constraints remain the final safeguards.
- **Quota compensation:** invoice credit reservations retain their original UTC usage period. If invoice persistence fails after the month changes, the compensation releases the credit from the month in which it was reserved. Trial evaluation and quota-period calculation use the same timestamp.
- **Purchase-request history:** a purchase request with a linked purchase-order proposal or a closed project can no longer be hard-deleted. This prevents its order, payable invoice and project history from becoming orphaned.
- **Project closure:** project deletion remains a soft removal. Linked purchase requests and quotations remain in the database. Requests were already read-only after closure; quotation creation, editing and deletion are now also blocked for completed or terminated projects. Requests in closed projects cannot be deleted, new POs cannot be created from closed projects, and completion/termination is blocked while a PO is awaiting approval.
- **Quotation ownership:** a quotation cannot be reassigned to another supplier or purchase request during editing, which would otherwise leave project quotation links pointing at the wrong procurement record.
- **Purchase-order creation:** dashboard PO creation serializes the existence check and insert, complementing the unique index on quotation ID. A follow-up review found the separate `/api/v1/workflows/approve-award/{quotation_id}` path still relied only on the unique index and could surface a database error on a repeat request. It now takes an immediate write lock, checks for an existing proposal and returns HTTP 409 instead of an unhandled integrity error. A regression test verifies that only one proposal is created per quotation. The seller overview endpoint refuses to send a pending proposal; it can be sent only after the PO is approved. Project completion/termination is blocked while PO approval is pending.
- **RFQ email consistency:** the manual quotation-request email path now uses the same configured delivery adapter as supplier-portal RFQs. This removes the separate legacy Gmail/Resend/SMTP implementation that could behave differently from the portal path.
- **Supplier records:** supplier deletion now checks quotations, direct PO references and RFQ invitations, preventing a seller with a sent invitation but no submitted quote from being deleted and leaving a broken portal link.
- **Supplier submissions:** the existing portal implementation uses hash-only invitation tokens, expiry checks, a serialized single-use submission, and duplicate supplier/request checks. The audit found two integration defects: invitation rows were not committed before the email was sent (so an immediate click could return 404), and a portal-submitted quotation did not create the RFQ-delivery evidence required by the PO-generation gate. Invitations are now committed before sending, and portal submissions record the successful RFQ delivery in the same transaction as the quotation. Regression tests cover both behaviours and repeat-submission rejection.

## Findings still requiring work or verification

### High priority

1. **Full role-based permissions remain incomplete.** The authenticated middleware now loads the workspace role and fails closed unless it is `admin`, preventing an unconfigured `viewer`, `procurement` or `finance` account from inheriting administrator access. This is an interim admin-only policy, not a finished team-permissions system. There is still no in-app user/role management workflow or agreed permission matrix for admin, procurement, finance and read-only users.
2. **Supplier invoice intake is missing.** There is no supplier invoice upload/OCR ingestion workflow yet. The existing invoice endpoint creates an internal payable record from an approved PO; it is not an uploaded supplier invoice and does not perform three-way matching against goods received.
3. **Real RFQ delivery is not verified.** Automated tests can confirm the provider adapter is called and that message content is built correctly, but they cannot prove delivery to a real supplier mailbox. A controlled provider-level test is still required. It must be performed in an explicitly approved non-production environment; no live supplier emails were sent during this audit.
4. **CI verification:** the last completed GitHub Actions run before the workflow-API PO guard follow-up passed. It reported **79 passed, 1 xfailed, 7 warnings**. The new PO guard and regression test were committed after that run, so their CI result is still pending and must be confirmed before the PR is considered verified. The single strict expected failure in the prior run is the Bachs subscription status-mapping test; Bachs implementation code was not changed because that integration remains on hold.

### Product completeness

- There is currently no project-edit API route. Project details are created with the project and then updated only through the available lifecycle/update routes; a dedicated safe project-edit workflow remains to be designed.
- The full AP value proposition still requires supplier invoice intake, document extraction, PO-to-invoice matching, goods-received matching, exception handling, and payment-readiness reporting.

## Branch and CI status

- The feature branch has been synchronized with the current `main` tree; it is no longer behind `main` and GitHub now reports it as mergeable. The PR itself remains a draft.
- The latest Vercel preview checks are blocked by the account deployment-rate limit (`api-deployments-free-per-day`) and request-flood limit (`api-deployments-flood`). These are infrastructure limits, not successful preview builds. The duplicate Vercel projects have preview deployments disabled; the canonical `procureai-v2` project remains retained.
- Both GitHub Actions workflows completed successfully on the latest code head after the workflow-API PO guard and regression test were added. The regression suite reported **80 passed, 1 xfailed, 7 warnings**. Both CI workflows expose a manual `workflow_dispatch` trigger for future verification.

## Current safety state

- PR #97 remains a draft and has not been merged.
- No production code or data was changed.
- No Railway staging project was created or modified.
- No Bachs integration implementation or live payment test was performed. The existing sandbox-only code in PR #97 remains on hold; its known status-mapping test is marked as a strict expected failure until approved sandbox work resumes.
- No real RFQ or PO email was sent as part of this audit.

## Next verification gate

Before considering the draft ready for review, complete the role-permission design and controlled supplier-email delivery test. Keep the Bachs expected failure until the integration is explicitly resumed. Supplier invoice upload/OCR and three-way matching remain the next AP product build.
