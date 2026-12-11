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
    Graph --> Index[Read Index evidence]
    Index --> Check[Validate evidence and format cited brief]
    Check --> User
    Graph --> State[(Checkpoint and resume state)]
```

The diagram is the live research workflow. The portfolio demo shows a
labelled replays. The chat sends questions to the live backend for approved testers. The Index independently owns the
official-source registry, release lifecycle and evidence retrieval.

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

## AGT-ADR-03 · Separate anonymous demonstrations from paid research

**Context and alternatives.** Portfolio readers need an easy entry point and
a way to inspect the research flow. Options included a sign-in wall for the whole
site and public access to the live model workflow.

**Decision and consequences.** Offer labelled replays and a link to the
source catalogue. Keep live runs, operational traces, and source review behind
application-side authorisation and service limits. Live chat goes through
the Agent and Index. The Agent defaults to hybrid evidence retrieval and
pins the mode through resume. The Index applies its paid search quota and
can report a lexical fallback when embeddings are unavailable.

**Evidence and revisit.** Exercise session admission and disabled routes in the
test suite. Before opening any live capability, verify server-side scope checks,
rate and spend limits, trace redaction and checkpoint isolation on the target
deployment.
