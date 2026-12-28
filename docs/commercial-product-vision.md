# Orqestra Commercial Product Vision

**Status:** Proposed commercial direction
**Date:** 2026-12-24
**Decision horizon:** First paid design partners and production pilot

## Vision

Orqestra is the governed execution gateway for enterprise AI agents.

It allows an organization to expose approved data capabilities to AI agents
without giving those agents database credentials, unrestricted SQL access, or
an untraceable execution path.

Orqestra does not replace the customer's warehouse, lakehouse, catalog, IAM
provider, or workflow engine. It makes agent access to those systems
policy-controlled, bounded, approvable, and auditable.

## Market

Orqestra targets organizations that are deploying internal AI agents but
cannot approve production access to sensitive data because the current
controls are designed for human users, static applications, or direct service
accounts.

The initial market is regulated and data-intensive organizations:

- financial services and insurance;
- healthcare and life sciences;
- government and public-sector bodies;
- large enterprises with multiple data systems and strict audit obligations.

The initial buyer is the Head of AI Platform or Head of Data Platform.
Security, data governance, compliance, and enterprise architecture are
required stakeholders and approvers.

## Customer problem

Customers need to answer five questions before allowing an agent to operate
against enterprise data:

1. Who is the human, service, and agent requesting access?
2. Which tenant, systems, tables, and fields may the agent use?
3. What policy, purpose, approval, and budget authorize this operation?
4. What data was actually accessed, transformed, masked, or denied?
5. Can the organization reproduce and explain the decision later?

Existing data platforms and governance products address parts of this problem.
Orqestra focuses on the runtime boundary where an agent request becomes an
actual data operation.

## Initial product

The first commercial product is an **auditable read-only agent data gateway**.

```text
agent request
→ trusted identity and tenant binding
→ typed capability request
→ policy and budget decision
→ approval when required
→ deterministic read planning and execution
→ masking and result limits
→ evidence-backed response and immutable audit record
```

The initial product must provide:

- agent registration and scoped delegation;
- MCP and HTTP interfaces;
- PostgreSQL as the reference connector;
- MySQL as the second connector where required by design partners;
- OPA-backed policy decisions;
- read-only SQL validation and database enforcement;
- row, column, time, byte, and concurrency budgets;
- human approval and separation of duties;
- evidence, provenance, and audit export;
- operator visibility into policies, agents, approvals, and executions.

The product is successful when a customer can connect one data source, govern
one real agent workflow, and pass security review without reading or modifying
the implementation.

## Product boundaries

### In scope for the first commercial release

- governed read access to existing data systems;
- low-risk autonomous reads and conditional reads with approval;
- policy enforcement across the complete request-to-result path;
- durable execution for approvals, retries, cancellation, and recovery;
- deployment into the customer's environment;
- integration with existing identity, monitoring, and audit systems.

### Deliberately out of scope

- a lakehouse, warehouse, or data movement platform;
- a replacement for Atlan, Collibra, OpenMetadata, or DataHub;
- a general-purpose workflow automation product;
- unrestricted natural-language SQL;
- write actions, transformations, or external side effects;
- a broad catalog or ontology product;
- a generic consumer-facing data chatbot.

Semantic catalog, memory, report generation, and model routing remain
supporting capabilities. They improve governed execution but are not separate
products in the first commercial phase.

## Competitive position

Orqestra should complement, not replace:

- Databricks, Snowflake, and Microsoft Fabric as data platforms;
- Atlan, Collibra, OpenMetadata, and DataHub as context and governance systems;
- Temporal, Dagster, and Airflow as execution infrastructure;
- Entra ID, Okta, and Keycloak as identity providers.

The differentiator is a portable runtime boundary across these systems:

> The agent may reason freely, but it can execute only a typed, policy-
> authorized capability through Orqestra.

The claim must be demonstrated through measurable outcomes:

- shorter security approval time for agent deployments;
- fewer unauthorized or over-broad data accesses;
- complete, exportable evidence for every governed operation;
- lower operational effort than building equivalent controls in each agent;
- consistent policy behavior across more than one data system.

## Product principles

1. **Control the execution boundary.** Models are not trusted execution
   authorities.
2. **Make policy observable.** Every allow, deny, constraint, and approval must
   be explainable.
3. **Fail closed.** Outages, malformed requests, missing tenant context, and
   ambiguous authority must not produce success-shaped results.
4. **Start read-only.** Expand authority only after evidence supports it.
5. **Integrate instead of replace.** Customers keep their data and identity
   systems.
6. **Package the hard parts.** A customer should not need to assemble OPA,
   Temporal, connector controls, audit storage, and approval workflows.
7. **Prove value before breadth.** A complete paid workflow is more valuable
   than a larger feature inventory.

## Technology direction

The existing technology is suitable for the focused product:

- Python packages provide typed domain and connector contracts.
- FastAPI is the control and integration boundary.
- PostgreSQL stores durable control-plane state.
- OPA evaluates policy and fails closed.
- `sqlglot` provides deterministic read-plan validation.
- Temporal handles long-running, approval-bound, retryable workflows.
- Keycloak/OIDC and SCIM provide the initial identity boundary.
- MCP provides the agent-facing distribution surface.
- React provides the operator console for approvals, policies, evidence, and
  execution history.

Temporal should not be required for every synchronous low-risk read. It should
be used when a workflow needs approval, retries, scheduling, recovery, or
human intervention.

OpenMetadata, Presidio, WORM storage, embeddings, and additional connector
families should be implemented as integration points driven by customer
requirements, not as prerequisites for the first sale.

## Business model hypothesis

The initial model is enterprise software with deployment and integration
services:

- free developer evaluation or local test deployment;
- paid production platform subscription;
- enterprise support and security package;
- connector and identity integration packages;
- optional managed operations.

Pricing must be validated through design partners. It should be based on the
value and risk of governed agent access, not on the number of chat seats.

## Success definition

The commercial direction is validated when:

- three design partners complete the same reference workflow on their own
  data;
- at least two approve continued paid production use;
- a customer security team approves the deployment;
- deployment is repeatable without bespoke changes to core code;
- policy, evidence, and audit behavior are consistent across two connector
  families;
- support and infrastructure effort are compatible with sustainable margins.

Until these conditions are met, Orqestra is a promising infrastructure
product, not a commercially validated platform.
