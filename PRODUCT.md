# Product

<!-- impeccable:product-schema 1 -->

## Platform

web

## Users

Primary: procurement, project and finance teams at construction, engineering and industrial operations firms. They run project-based procurement: buyers raise and source requests, approvers sign off purchase orders, administrators manage the workspace, and suppliers respond to RFQs through a public portal.

Nigeria-first audience, globally credible product. The supplier portal is used by external vendors, not only internal staff.

## Product Purpose

ProcureAI manages procurement from project intake and purchase requests through supplier sourcing, quotation capture, bid evaluation, purchase-order approval, invoicing, delivery tracking and job-completion reporting. Success means a team controls procurement from request to PO with every step tied to a project, a budget, an approval and a record.

## Positioning

Project-linked procurement control: every request is tied to a project, budget, approval gate, supplier quotation, purchase order, invoice and delivery record. AI reads requests and quotations, the math stays traceable, and people make and record the decisions. A neighbouring tool could not truthfully copy this because it depends on the connected procurement workflow, not on a single AI feature.

## Operating Context

- Project-based industrial procurement with budgets, milestones and site locations.
- Suppliers are contacted by formal RFQ email; quotations arrive by email, WhatsApp or the supplier portal.
- Purchase orders and invoices are generated from approved quotations; documents are exported as PDF.
- Workspaces are per company; users join after verifying an email address that has access.
- Used as a PWA on desktop and Android, including on site.
- Commercial plans exist (Starter, Professional, Business, Enterprise) with a Professional trial; current prices live in `billing.py`.

## Capabilities and Constraints

- AI-assisted purchase-request intake and quotation extraction (no external AI API required).
- Supplier management, RFQs, quotation capture, bid analysis.
- Purchase-order approval workflows, invoices, delivery tracking, job-completion reports.
- Project workspace with budgets, milestones, trends and purchase-request registers.
- Supplier performance history, audit trail and document exports.
- Customer data intelligence workspace and billing.
- Constraint: AI never approves or awards procurement; human approval is required.
- Constraint: each workspace has its own SQLite data store.
- Constraint: magic-link email is the preferred low-friction entry; username/password login also exists.

## Brand Commitments

- Name: ProcureAI. Existing mark: green "P" tile with the wordmark `procureai`.
- Voice: industrial, editorial, plain-spoken, accountable.
- Principle: "AI reads. The math calculates. People approve."
- Existing dark navy + green palette and the industrial-editorial app identity must stay recognizable.

## Evidence on Hand

- Working application in this repository; public demo credentials have been removed and workspace access requires authentication.
- Real product screenshots can be captured from the running app.
- No publishable customer logos or testimonials.
- No verified savings or performance metrics.

## Product Principles

1. AI assists; calculations are traceable; people approve.
2. Every purchase request is project-linked, never floating.
3. One connected workflow: request → approval → RFQ → quotation → PO → invoice → delivery.
4. Workspace data is separated per company and reachable only after verified access.
5. Industrial clarity beats hype: no autonomous-AI claims, no invented proof.

## Accessibility & Inclusion

No formal standard established. Practice WCAG 2.2 AA-level care: keyboard access, visible focus states, sufficient contrast, reduced-motion support.
