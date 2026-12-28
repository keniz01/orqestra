# Commercial Roadmap v2

**Status:** Proposed commercial execution plan
**Date:** 2026-12-24
**Goal:** Convert Orqestra from a broad AI-native platform foundation into a
focused, paid, governed agent-data gateway.

This roadmap complements the architecture roadmap in
[`ai-native-roadmap.md`](ai-native-roadmap.md). The architecture roadmap
describes implementation evolution; this document controls commercial
sequencing and product scope.

## Commercial thesis

Orqestra will win, if it wins, by reducing the time and risk required to give
enterprise AI agents controlled access to existing data.

The first product is not a new lakehouse, catalog, orchestration engine, or
general AI assistant. It is a deployable execution boundary that provides:

```text
identity → policy → approval → bounded execution → evidence
```

Every phase below must produce customer evidence. New platform features are
not a substitute for a completed customer workflow.

## Phase 0 — Reposition and select the beachhead

**Objective:** Define one buyer, one workflow, and one deployment promise.

### Work

- Adopt the product vision in
  [`commercial-product-vision.md`](commercial-product-vision.md).
- Use “governed execution gateway for enterprise AI agents” as the primary
  description.
- Select one initial vertical, preferably financial services or insurance.
- Interview platform, security, and governance stakeholders.
- Select one reference workflow, such as a governed internal support or risk
  analysis agent.
- Define the security and business baseline against which Orqestra will be
  measured.
- Stop positioning the product as a broad autonomous data platform.

### Exit criteria

- one named buyer and economic problem;
- one complete reference workflow;
- three qualified design-partner candidates;
- written non-goals for the first commercial release;
- agreed success metrics and pilot pricing hypothesis.

## Phase 1 — Package the governed gateway

**Objective:** Make the existing technology usable as a product.

### Work

- Stabilize typed contracts for principals, agents, delegations, capabilities,
  policy decisions, approvals, results, and evidence.
- Make the MCP and HTTP APIs versioned and documented.
- Make PostgreSQL the production reference connector.
- Keep MySQL as the second connector only where a design partner requires it.
- Add a simple connector and policy onboarding flow.
- Provide one supported Docker-based deployment path.
- Reduce the React application to the operator console:
  agents, connectors, policies, approvals, executions, and evidence.
- Provide a reference agent client and a sample end-to-end integration.
- Make common low-risk reads synchronous; reserve Temporal for workflows that
  need approval, retries, scheduling, or recovery.

### Exit criteria

- a new operator can deploy the gateway and connect one database;
- an agent can complete the reference workflow through MCP;
- no agent receives connector credentials;
- denied, approved, masked, over-budget, and expired requests are visible;
- the workflow can be demonstrated using customer-like data without source
  code changes.

## Phase 2 — Prove the security product

**Objective:** Turn security architecture into purchaseable evidence.

### Work

- Complete a formal threat model for the gateway and deployment topology.
- Run independent penetration testing.
- Expand tenant-isolation and policy-bypass tests across every connector.
- Verify secret handling, model-provider boundaries, audit integrity, and
  failure behavior.
- Produce a customer security package:
  architecture, data flows, trust boundaries, controls, test evidence,
  incident process, backup/recovery, and deployment requirements.
- Add Entra ID and Okta integration if required by the design partners.
- Document the supported autonomy levels: L2 low-risk reads and L3
  approval-bound reads.

### Exit criteria

- at least one design partner's security team accepts a controlled pilot;
- all critical findings have owners and remediation dates;
- security claims are backed by evidence rather than repository assertions;
- production operator responsibilities are explicit.

## Phase 3 — Deliver the design-partner workflow

**Objective:** Prove measurable customer value on real data.

### Work

- Deploy the reference workflow with the first design partner.
- Integrate the customer's identity provider, database, monitoring, and audit
  destination.
- Capture policy decisions, approvals, query hashes, masking, evidence, and
  outcomes.
- Measure deployment effort, security approval time, answer quality, denial
  correctness, latency, and operating cost.
- Add only the connector, policy, or operator feature that blocks the pilot.
- Keep catalog and memory work limited to what improves the reference
  workflow.

### Exit criteria

- one customer completes the workflow in its own environment;
- the customer can explain the value in operational or risk terms;
- the gateway produces complete evidence for every execution;
- the deployment can be repeated from documented configuration;
- at least one customer agrees to a paid continuation or production pilot.

## Phase 4 — Build repeatable enterprise packaging

**Objective:** Reduce bespoke implementation work and establish a sustainable
delivery model.

### Work

- Add installation, upgrade, migration, backup, and recovery procedures.
- Define supported deployment modes and minimum infrastructure.
- Add usage, cost, capacity, and connector-health metrics.
- Add audit export and integration with customer SIEM or evidence storage.
- Harden policy configuration, versioning, rollback, and change review.
- Create administrator, operator, security, and agent-developer documentation.
- Define support boundaries and response expectations.
- Package optional OpenMetadata, Presidio, WORM, and warehouse integrations.

### Exit criteria

- two independent customer environments deploy successfully;
- deployment and upgrade are repeatable without core-code changes;
- support cost and infrastructure cost are measured;
- a production subscription and services package can be quoted;
- customers can operate the product without the original developer present.

## Phase 5 — Validate the commercial model

**Objective:** Establish evidence of willingness to pay and repeatability.

### Work

- Run three design partners across similar regulated use cases.
- Test a free evaluation, paid pilot, and annual production subscription.
- Measure:
  - time to deployment;
  - time to security approval;
  - time to first useful result;
  - policy denial and approval accuracy;
  - evidence completeness;
  - monthly operating cost;
  - support hours per customer;
  - renewal intent and willingness to pay.
- Identify which features are productizable and which belong in services.
- Decide whether to remain independent, pursue OEM distribution, or adopt an
  open-core strategy.

### Exit criteria

- at least two customers pay for continued production use;
- the same core workflow works across at least two connector families;
- gross-margin and support assumptions are understood;
- the buyer, sales motion, and product package are repeatable;
- a clear 12-month commercial plan is approved.

## Phase 6 — Expand only after proof

Expansion is permitted only after Phase 5 succeeds.

Priorities should be selected from paid demand:

1. Snowflake and Databricks governed connectors;
2. additional identity and governance integrations;
3. scheduled read workflows;
4. operational health and evidence automation;
5. broader data classifications and retention controls;
6. carefully bounded write or transformation capabilities.

Writes must remain separate capabilities with separate policies, approvals,
transaction boundaries, compensating controls, and audit requirements. They
must never be enabled by weakening the read-only SQL validator.

## Scope guardrails

Do not prioritize the following before paid validation:

- replacing the customer's lakehouse or warehouse;
- building a full catalog or ontology product;
- supporting many connectors without design-partner demand;
- general-purpose workflow automation;
- broad autonomous multi-agent behavior;
- consumer-facing natural-language analytics;
- feature expansion that does not reduce deployment risk or increase paid
  workflow value.

## Commercial release gates

No phase is complete based on code or unit tests alone. Each gate requires
customer and operational evidence:

- **Problem gate:** a named buyer confirms the problem and urgency.
- **Workflow gate:** one complete business workflow works on customer data.
- **Security gate:** the customer's security team accepts the controls.
- **Repeatability gate:** deployment works in a second environment.
- **Economics gate:** support and infrastructure costs are measured.
- **Payment gate:** customers pay for continued production use.

If a gate fails, pause feature expansion and revisit the buyer, workflow,
deployment model, or product boundary.
