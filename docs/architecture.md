# Research Agent architecture and decisions

[Agent demo](https://airegresearchagent.vercel.app/) ·
[Source catalogue](https://airegragsystem.vercel.app/) ·
[System walkthrough](https://airegragsystem.vercel.app/how-it-works)

```mermaid
flowchart TD
    User[Scenario and jurisdiction] --> Scope[Authorise and check research scope]
    Scope --> Graph[Bounded LangGraph run]
    Graph --> Clarify[Ask for a missing material fact]
    Clarify -->|Authorised reply| Graph
    Graph -->|Company URL supplied| Website[Read bounded first-party pages]
    Website -->|Attributed business context| Graph
    Graph --> Index[Read official Index evidence]
    Index --> Check[Validate evidence and format cited brief]
    Check --> User
    Graph --> State[(Checkpoint and resume state)]
```

The diagram shows the live research workflow. The demo offers labelled replays and live chat when enabled. The Index independently owns the official-source registry, release lifecycle and evidence retrieval.

The decisions follow [AgenticAF](https://agenticaf.io/framework-overview).
Each one records why the boundary exists, the trade-off and the evidence
needed to change it.

## AGT-ADR-01 · Bound research with LangGraph

**Context and alternatives.** Scenario research needs clarification, controlled
tool use and visible partial results. Options included a single model call,
an open tool-using loop and an explicit state graph.

**Decision and consequences.** Use LangGraph to control authorised retrieval,
clarification, citation and partial-result paths. The graph can checkpoint and
resume an authorised run. Models can assist within a bounded phase. The app
enforces tool permissions and budgets. This increases state-management work and
makes the permitted operations and stopping behavior testable.

**Evidence and revisit.** Fixture workflows test clarification, denied access,
cancellation, recovery and tool limits with no model keys. Revisit the graph
when a new capability needs a distinct permission or recovery path.

## AGT-ADR-02 · The Index owns citations and provenance

**Context and alternatives.** The Agent needs official passages and versioned
locators to support scenario-specific commentary. Options included direct web
browsing, duplicating the corpus, and using a versioned evidence API.

**Decision and consequences.** Consume `index.evidence.v1` through the read
adapter. Preserve the source, edition, locator and direct quote where supplied.
Use the brief to connect evidence to the scenario, explain missing facts and
identify questions for legal review. Partial coverage and a denied lookup stay
visible. The Agent inherits the Index's published coverage.

**Evidence and revisit.** Fixture tests verify evidence shape and citation
behavior. The public Source Index identifies production search coverage. Use
held-out scenarios and reviewed citations when qualifying new live capabilities.

## AGT-ADR-03 · Bound anonymous live research

**Context and alternatives.** Portfolio readers need an easy entry point and
a way to inspect the research flow. Options included a sign-in wall for the whole
site and public access to the live model workflow.

**Decision and consequences.** Offer prepared UK example reports alongside live company research. Example reports open without a model call. Anonymous live research uses a short-lived browser session and server-side admission limits. It uses the website for business context and official Index evidence for regulatory findings. Public model calls share the service quota and a network-based allowance. The executive PDF requires a brief that passes evidence validation. Approved tester access is available as a separate mode. Operational traces and source review require their own authorisation. Live chat goes through the Agent and Index. The Agent defaults to hybrid evidence retrieval and
pins the mode through resume. The Index applies its paid search quota and
can report a lexical fallback when embeddings are unavailable.

**Evidence and revisit.** Exercise session admission and disabled routes in the
test suite. Before opening any live capability, verify server-side scope checks,
rate and spend limits, trace redaction and checkpoint isolation on the target
deployment.

## AGT-ADR-04 · Run research on demand with bounded concurrency

**Context.** This portfolio demo expects occasional interactive traffic. The budget goal is to avoid idle worker costs and bound usage when someone tries the site. A durable job queue and dedicated workers would add another service and operations surface.

**Decision and consequences.** Advance the LangGraph run inside the incoming request. Keep run ownership, checkpoints, admission counters and retry records in PostgreSQL so another application instance can serve the next request. Different caller sessions can progress concurrently within shared execution limits. The database serializes commands for the same owner, and the command ledger lets a retry with the same idempotency key recover or replay the original work. A run paused for clarification keeps its checkpoint and releases its execution slot. When all slots are occupied, new execution receives a retry response.

| AgenticAF pillar | Impact |
| --- | --- |
| Cost Optimization and Sustainability | Work consumes execution resources when a request arrives. Hourly admission limits and bounded model calls constrain usage. Hosting and model usage can still incur charges. |
| Reliability and Security Architecture | Owner-scoped state and durable checkpoints preserve isolation and let a later request resume. A request interrupted mid-run depends on retry and checkpoint recovery. |
| Performance Efficiency and Operational Excellence | Shared execution slots limit contention across instances. Long requests occupy a slot and database connections, while polling adds read traffic. The current setup needs no worker fleet. |

**Evidence and revisit.** [PostgreSQL tests](../tests/test_postgres.py) cover admission, isolation and replay. Execution limits are application settings and do not establish production throughput. Revisit when traces show sustained capacity responses, database connection pressure, or request deadlines causing useful work to stop. First measure latency and connection usage with a small concurrent test. If jobs need to survive the original request or wait through demand spikes, move execution to a durable queue with bounded, on-demand workers. Keep the existing checkpoints, idempotency and spending controls.

## AGT-ADR-05 · Keep hosted research state for one session

**Context and alternatives.** Checkpoints let the Agent resume after clarification or an interrupted request. A durable research history would require a separate storage and access policy.

**Decision and consequences.** Keep questions, clarification answers and results in the Agent database for active research. Cap access at one hour from reservation and at the signed browser expiry when it comes first. Delete expired state with a scheduled sweep that skips in-flight writes. Physical deletion happens on a successful sweep after access expires. Keep operational logs and monitoring metadata under restricted access. PDF downloads stay on the user’s device.

**AgenticAF impact.** Security Architecture limits how long research is accessible. Reliability preserves short-term recovery at the cost of losing access to expired work. Operational Excellence uses scheduled cleanup independent of traffic. Cost Optimization and Sustainability avoid long-term growth of session storage.

**Evidence and revisit.** See [retention details](data-retention.md) and [PostgreSQL tests](../tests/test_postgres.py). Any feature for saving research beyond a session would require a separate store with explicit per-user isolation and deletion controls.
