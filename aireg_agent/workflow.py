"""Bounded LangGraph state and research nodes."""

import re
from typing import Literal, NotRequired, TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt

from .expanded import (
    READING_CHECKS,
    EVIDENCE_GAPS, OFFICIAL_LINK_NOTICE, OFFICIAL_LINK_ONLY, READING, expanded_scenario, goal_label, names_official_instrument,
    official_link_citation, official_link_only,
    ResearchPart, research_part, research_parts, resolve_jurisdictions, scope_issue, scope_view, unserved_markets,
)
from .index_http import IndexDenied, IndexNotCurrent, IndexReleaseChanged, IndexUnavailable
from .navigation import COLLABORATIVE_MODES, FRESHNESS_STOPS, expanded_navigation_view, model_context, navigation_view
from .product import product_selection
from .planning import (
    FOLLOW_UP_ACTIONS, MAX_MODEL_PLANNING_CALLS, MAX_TOOL_CALLS, ResearchGoal, ScenarioFacts,
    research_date, research_questions, scenario_enhanced, scenario_follow_up, scenario_scope,
    supported_rows, unsupported_article_113, UNSUPPORTED_TIMING_NOTICE, validate_plan, validate_scenario_details,
)
from .telemetry import current_trace_id, operation
from .smartrouter import MODEL, ModelOutputInvalid, ModelUnavailable
from .evidence import (
    FIXTURE_VERSION,
    QUESTIONS,
    READ_TOOL,
    Evidence,
    FixtureDenied,
    FixtureIndex,
    MalformedEvidence,
    validated_evidence,
)

GRAPH_VERSION = "agent.graph.v4"
LEGACY_EXPANDED_GRAPH_VERSION = "agent.graph.expanded.v1"
EXPANDED_GRAPH_VERSION = "agent.graph.expanded.v2"
QUESTION = {
    "field": "organisation_role",
    "prompt": "Is the organisation a provider, a deployer, or is its role unknown?",
    "choices": ["provider", "deployer", "unknown"],
}
Role = Literal["provider", "deployer", "unknown"]
MAX_EVIDENCE_BYTES = 8_000
MAX_ANSWER_LEAD_CHARS = 500
SAFE_EVENTS = frozenset({
    "run_started", "scope_checked", "questions_planned", "clarification_requested",
    "clarification_received", "role_resolved", "planning_unavailable", "planning_verified",
    "planning_output_rejected", "coverage_reviewed", "budget_exhausted", "tool_denied",
    "tool_unavailable", "source_freshness_blocked", "evidence_rejected", "no_evidence", "tool_allowed",
    "fixture_synthesis_verified", "synthesis_verified", "model_unavailable",
    "model_monthly_limit", "model_budget_limit", "model_request_limit",
    "model_output_rejected", "question_outside_supported_goals", "run_finished", "run_cancelled",
    "product_read", "product_unavailable", "product_reviewed",
})


class Scenario(TypedDict):
    organisation_role: Role | None
    jurisdiction: str
    include_timing: bool
    facts: NotRequired[ScenarioFacts]
    question: NotRequired[str]
    as_of: NotRequired[str]
    index_version: NotRequired[str]
    research_goals: NotRequired[list[ResearchGoal]]
    retrieval_mode: NotRequired[Literal["hybrid", "lexical"]]
    corpus: NotRequired[Literal["expanded"]]
    jurisdictions: NotRequired[list[str]]
    source_id: NotRequired[str]
    authority: NotRequired[str]
    product_url: NotRequired[str]


class Finding(TypedDict):
    question: str
    evidence: list[Evidence]


class State(TypedDict):
    graph_version: str
    owner_digest: str
    run_id: str
    synthesis_mode: Literal["fixtures", "smartrouter_fixture", "smartrouter_index", "collaborative", "collaborative_model"]
    commentary: NotRequired[dict]
    product_context: NotRequired[dict]
    extracts: dict
    expires_at: int
    scenario: Scenario
    role: Role | None
    access: Literal["allowed", "denied"]
    evidence_source: Literal["fixtures", "index"]
    index_origin: str | None
    remaining_calls: int
    questions: list[str]
    findings: list[Finding]
    events: list[str]
    event_trace_ids: NotRequired[list[str | None]]
    stop_reason: str | None
    planning_mode: NotRequired[Literal["deterministic", "smartrouter"]]
    research_plan: NotRequired[list[str]]
    research_parts: NotRequired[dict[str, ResearchPart]]
    planning_calls: NotRequired[int]
    read_attempts: NotRequired[dict[str, int]]
    coverage: NotRequired[dict[str, str]]
    market_gaps: NotRequired[dict[str, str]]
    actual_modes: NotRequired[dict[str, str]]
    locator_scopes: NotRequired[dict[str, dict[str, list[str]]]]
    reviewing: NotRequired[bool]
    index_pin: NotRequired[tuple[str, int] | None]
    status: Literal["running", "completed", "partial", "cancelled"]


def graph_version(scenario):
    return EXPANDED_GRAPH_VERSION if expanded_scenario(scenario) else GRAPH_VERSION


def compatible_graph(state):
    scenario = state.get("scenario", {})
    version = state.get("graph_version")
    return (version == graph_version(scenario) or
            (version == LEGACY_EXPANDED_GRAPH_VERSION and expanded_scenario(scenario)))


def read_product(state, product):
    context = {"status": "unavailable"}
    if product is not None:
        try:
            context = product(state["run_id"], state["scenario"]["product_url"])
        except (ModelUnavailable, ModelOutputInvalid):
            pass
    event = "product_read" if context["status"] == "review" else "product_unavailable"
    return {"product_context": context, "events": [*state["events"], event]}


def confirm_product(state):
    answer = interrupt({"field": "product_context"})
    return {"product_context": product_selection(state["product_context"], answer),
            "events": [*state["events"], "product_reviewed"]}


def clarify(state: State) -> dict:
    role = state["role"]
    events = state["events"]
    if role is None:
        # The interrupted node performs no writes or tool calls before resumption.
        role = interrupt(QUESTION)
        if "clarification_requested" not in events:
            events = [*events, "clarification_requested"]
        events = [*events, "clarification_received"]
    if role not in QUESTION["choices"]:
        raise ValueError("Invalid clarification")
    return {"role": role, "events": [*events, "role_resolved"]}


def needs_role(scenario, questions):
    if expanded_scenario(scenario):
        return False
    return not scenario_enhanced(scenario) or bool({"literacy", "role_scope"}.intersection(questions))


def plan(state: State) -> dict:
    if expanded_scenario(state["scenario"]):
        scenario = state["scenario"]
        if issue := scope_issue(scenario):
            return {"stop_reason": issue, "events": [*state["events"], "scope_checked"]}
        parts = {} if state["graph_version"] == LEGACY_EXPANDED_GRAPH_VERSION else {
            part["id"]: part for part in research_parts(scenario)
        }
        goals = list(parts) or resolve_jurisdictions(scenario)
        return {"questions": goals, "research_plan": goals,
                **({"research_parts": parts} if parts else {}),
                "remaining_calls": min(state["remaining_calls"], len(goals)),
                "events": [*state["events"], "questions_planned"]}
    if state["scenario"]["jurisdiction"] != "EU":
        return {"stop_reason": "out_of_scope", "events": [*state["events"], "scope_checked"]}
    validate_scenario_details(state["scenario"])
    questions = research_questions(state["scenario"])
    if not questions:
        return {"stop_reason": "unsupported_question", "events": [*state["events"], "question_outside_supported_goals"]}
    events = [*state["events"], "questions_planned"]
    if state["role"] is None and needs_role(state["scenario"], questions):
        events.append("clarification_requested")
    return {
        "questions": questions,
        "research_plan": questions,
        "remaining_calls": min(state["remaining_calls"], MAX_TOOL_CALLS),
        "events": events,
    }


def structured(state: State) -> bool:
    return (scenario_enhanced(state["scenario"]) or "facts" in state["scenario"]
            or "research_goals" in state["scenario"] or state.get("planning_mode") == "smartrouter")


def model_plan(state: State, planner, phase, questions) -> tuple[list[str], int, list[str]]:
    calls = state.get("planning_calls", 0)
    events = state["events"]
    if state.get("planning_mode") != "smartrouter" or calls >= MAX_MODEL_PLANNING_CALLS:
        return questions, calls, events
    if planner is None:
        return questions, calls, [*events, "planning_unavailable"]
    calls += 1
    try:
        proposal = planner(state["run_id"], phase, {
            "questionIds": questions,
            "facts": state["scenario"].get("facts", {}),
            "organisationRole": state["role"],
            "coverage": state.get("coverage", {}),
        })
        return validate_plan(proposal, questions), calls, [*events, "planning_verified"]
    except ModelUnavailable:
        return questions, calls, [*events, "planning_unavailable"]
    except (ModelOutputInvalid, ValueError):
        return questions, calls, [*events, "planning_output_rejected"]


def refine(state: State, planner) -> dict:
    questions, calls, events = model_plan(state, planner, "plan", state["questions"])
    finished = [key for key in state["research_plan"] if key not in state["questions"]]
    return {"questions": questions, "research_plan": [*finished, *questions],
            "planning_calls": calls, "events": events}


def review(state: State, planner) -> dict:
    retryable = [
        key for key in state["research_plan"] if state.get("coverage", {}).get(key) == "missing"
        and state.get("read_attempts", {}).get(key, 0) < 2
    ]
    if retryable and state["remaining_calls"] > 0:
        retryable, calls, events = model_plan(state, planner, "review", retryable)
    else:
        retryable, calls, events = [], state.get("planning_calls", 0), state["events"]
    return {
        "questions": retryable, "planning_calls": calls, "reviewing": True,
        "events": [*events, "coverage_reviewed"],
    }


def retrieve(state: State, index) -> dict:
    if state["remaining_calls"] <= 0:
        return {"stop_reason": "tool_budget_exhausted", "events": [*state["events"], "budget_exhausted"]}
    if expanded_scenario(state["scenario"]):
        return retrieve_expanded(state, index)
    question, *remaining = state["questions"]
    if question == "application" and unsupported_article_113(state["scenario"].get("question", "")):
        # A paused run may have been planned before explicit clause validation.
        return {"questions": remaining, "stop_reason": "unsupported_article_113_scope",
                "events": [*state["events"], "question_outside_supported_goals"]}
    updated = {"questions": remaining, "remaining_calls": state["remaining_calls"] - 1}
    rich_run = structured(state)
    attempts = dict(state.get("read_attempts", {}))
    attempts[question] = attempts.get(question, 0) + 1
    updated["read_attempts"] = attempts
    pin = state.get("index_pin")
    requested_version = state["scenario"].get("index_version")
    try:
        if state["evidence_source"] == "index":
            if index is None or index.origin != state["index_origin"]:
                raise IndexUnavailable
            options = {"version": pin[0] if pin else requested_version}
            if getattr(index, "retrieval_mode", None) in ("hybrid", "lexical"):
                # Checkpoints created before mode selection always used lexical retrieval.
                options["retrieval_mode"] = state["scenario"].get("retrieval_mode", "lexical")
                if options["retrieval_mode"] == "hybrid" and state["scenario"].get("question"):
                    options["semantic_query"] = state["scenario"]["question"]
            if rich_run:
                options.update({
                    "query_variant": "targeted" if attempts[question] == 2 else "primary",
                    "as_of": research_date(state["scenario"]),
                })
            evidence = index.search(READ_TOOL, question, state["scenario"]["jurisdiction"], **options)
        else:
            evidence = validated_evidence(FixtureIndex(state["access"]).invoke(
                READ_TOOL, question, state["scenario"]["jurisdiction"],
            ))
    except (FixtureDenied, IndexDenied):
        return {**updated, "stop_reason": "policy_denied", "events": [*state["events"], "tool_denied"]}
    except IndexNotCurrent as error:
        return {**updated, "stop_reason": error.reason, "findings": [], "coverage": {},
                "events": [*state["events"], "source_freshness_blocked"]}
    except (MalformedEvidence, TimeoutError, IndexUnavailable):
        return {**updated, "stop_reason": "evidence_unavailable", "events": [*state["events"], "tool_unavailable"]}
    versions = {(row["indexVersion"], row["indexGeneration"]) for row in evidence}
    if (len(versions) > 1 or (pin and versions and tuple(pin) not in versions)
            or (requested_version and versions and {version for version, _ in versions} != {requested_version})):
        return {**updated, "stop_reason": "inconsistent_evidence", "events": [*state["events"], "evidence_rejected"]}
    if versions:
        updated["index_pin"] = versions.pop()
    if rich_run or state["evidence_source"] == "index":
        evidence = supported_rows(question, evidence)
    if not evidence:
        result = {
            **updated, "coverage": {**state.get("coverage", {}), question: "missing"},
            "events": [*state["events"], "no_evidence"],
        }
        if not rich_run:
            result["stop_reason"] = "insufficient_evidence"
        return result
    previous = [row for finding in state["findings"] for row in finding["evidence"]]
    if sum(len(row["text"].encode()) for row in (*previous, *evidence)) > MAX_EVIDENCE_BYTES:
        return {**updated, "stop_reason": "evidence_budget_exhausted", "events": [*state["events"], "budget_exhausted"]}
    return {
        **updated,
        "findings": [*state["findings"], {"question": question, "evidence": evidence}],
        "coverage": {**state.get("coverage", {}), question: "supported"},
        "events": [*state["events"], "tool_allowed"],
    }


def retrieve_expanded(state, index):
    goal, *remaining = state["questions"]
    part = research_part(state, goal)
    jurisdiction = part["jurisdiction"]
    scenario = state["scenario"]
    updated = {"questions": remaining, "remaining_calls": state["remaining_calls"] - 1,
               "read_attempts": {**state.get("read_attempts", {}), goal: 1}}
    history = state["events"]
    pin = state.get("index_pin")
    try:
        if index is None or index.origin != state["index_origin"]:
            raise IndexUnavailable
        context = state.get("product_context", {})
        product_facts = [fact["text"] for fact in context["facts"]] if context.get("status") == "confirmed" else []
        evidence, release, expected, mode, reason, locators = index.search_expanded(
            READ_TOOL, part["question"], jurisdiction, as_of=research_date(scenario),
            retrieval_mode=scenario.get("retrieval_mode", "hybrid"), pin=pin,
            source_id=scenario.get("source_id"), authority=scenario.get("authority"),
            **({"confirmed_product": product_facts} if product_facts else {}),
        )
    except IndexDenied:
        return {**updated, "stop_reason": "policy_denied", "findings": [], "coverage": {},
                "events": [*history, "tool_denied"]}
    except (IndexReleaseChanged, MalformedEvidence):
        return {**updated, "stop_reason": "inconsistent_evidence", "findings": [], "coverage": {},
                "events": [*history, "evidence_rejected"]}
    except (TimeoutError, IndexUnavailable):
        return {**updated, "stop_reason": "evidence_unavailable",
                "market_gaps": {**state.get("market_gaps", {}), goal: "evidence_unavailable"},
                "events": [*history, "tool_unavailable"]}
    if pin and tuple(pin) != tuple(release):
        return {**updated, "stop_reason": "inconsistent_evidence", "findings": [], "coverage": {},
                "events": [*history, "evidence_rejected"]}
    updated["index_pin"] = release
    updated["actual_modes"] = {**state.get("actual_modes", {}), goal: mode}
    if title := part.get("namedInstrument"):
        evidence = [row for row in evidence if names_official_instrument(row["sourceTitle"], title)]
        if not evidence:
            reason = reason or "instrument_coverage_missing"
    check = READING_CHECKS.get(part.get("readingCheck"), {})
    if check.get("provision"):
        evidence = [row for row in evidence if row["sourceId"] in check["sources"]
                    and row["provision"].split("/", 1)[0] == check["provision"]]
        if not evidence:
            reason = reason or "locator_not_indexed"
    if not expected and not locators["requestedLocators"]:
        # Give each retrieved instrument room before spending the context on
        # more sections of the same one.
        first_by_source = {}
        for row in evidence:
            first_by_source.setdefault(row["sourceId"], row)
        evidence = [*first_by_source.values(), *(
            row for row in evidence if row is not first_by_source[row["sourceId"]]
        )]
    previous = sum(len(row["text"].encode()) for finding in state["findings"] for row in finding["evidence"]
                   if not official_link_only(row))
    # Leave room for later markets and keep all selected quotations intact.
    budget = (MAX_EVIDENCE_BYTES - previous) // (1 + len(remaining))
    selected = []
    cited = set()
    named_sources = {source for group in expected for source in group}
    for row in evidence:
        if named_sources and row["sourceId"] not in named_sources:
            continue
        size = 0 if official_link_only(row) else len(row["text"].encode())
        if size <= budget and (row["provision"], row["sourceId"]) not in cited:
            selected.append(row)
            cited.add((row["provision"], row["sourceId"]))
            budget -= size
    source_ids = {row["sourceId"] for row in selected}
    if any(not source_ids.intersection(group) for group in expected):
        reason = reason or "instrument_coverage_missing"
    if requested := locators["requestedLocators"]:
        cited_locators = {row["provision"].split("/", 1)[0] for row in selected}
        missing = [locator for locator in requested if locator in locators["missingLocators"] or locator not in cited_locators]
        updated["locator_scopes"] = {**state.get("locator_scopes", {}), goal: {
            "requestedLocators": requested, "missingLocators": missing,
        }}
        if missing:
            reason = reason or "locator_not_indexed"
    if not selected:
        reason = reason or "insufficient_coverage"
    if reason:
        gap = reason if reason in EVIDENCE_GAPS else "insufficient_coverage"
        updated["market_gaps"] = {**state.get("market_gaps", {}), goal: gap}
    return {
        **updated,
        "findings": [*state["findings"], {"question": goal, "evidence": selected}]
                    if selected else state["findings"],
        "coverage": {**state.get("coverage", {}), goal: "partial" if reason else "supported"},
        "events": [*history, "tool_allowed" if selected else "no_evidence"],
    }


def cancellation(state: State) -> dict:
    return {"status": "cancelled", "stop_reason": "operator_cancelled",
            "events": [*state["events"], "run_cancelled"]}


def after_plan(state: State) -> Literal["__end__", "finish", "clarify", "refine", "retrieve"]:
    if state["status"] == "cancelled":
        return END
    if state["stop_reason"]:
        return "finish"
    if needs_role(state["scenario"], state["questions"]):
        return "clarify"
    return after_clarify(state)


def after_clarify(state: State) -> Literal["__end__", "refine", "retrieve"]:
    if state["status"] == "cancelled":
        return END
    if state["evidence_source"] == "fixtures" and state.get("planning_mode") == "smartrouter":
        return "refine"
    return "retrieve"


def next_step(state: State) -> Literal["__end__", "retrieve", "refine", "review", "finish"]:
    if state["status"] == "cancelled":
        return END
    if state["stop_reason"]:
        return "finish"
    if expanded_scenario(state["scenario"]):
        return "retrieve" if state["questions"] else "finish"
    if state["questions"]:
        if (state["evidence_source"] == "index" and state.get("index_pin") and state["remaining_calls"] > 0
                and len(state["questions"]) > 1 and state.get("planning_mode") == "smartrouter"
                and not state.get("planning_calls") and not state.get("reviewing")):
            return "refine"
        return "retrieve"
    if structured(state) and not state.get("reviewing"):
        return "review"
    return "finish"


def after_review(state: State) -> Literal["__end__", "retrieve", "finish"]:
    if state["status"] == "cancelled":
        return END
    return "retrieve" if state["questions"] else "finish"


def finish_run(state: State, synthesize, comment=None) -> dict:
    reason = state["stop_reason"]
    if expanded_scenario(state["scenario"]):
        if not reason and (state.get("market_gaps") or unserved_markets(state["scenario"])):
            reason = "insufficient_coverage"
    else:
        if not reason and state["role"] == "unknown":
            reason = "role_unconfirmed"
        if not reason and unsupported_article_113(state["scenario"].get("question", "")):
            reason = "unsupported_article_113_scope"
        missing = set(state.get("research_plan", ())) - {row["question"] for row in state["findings"]}
        if structured(state) and not reason and missing:
            reason = "insufficient_coverage"
    events = state["events"]
    extracts = {}
    if state["synthesis_mode"] in ("smartrouter_fixture", "smartrouter_index") and not reason and state["findings"]:
        try:
            if synthesize is None:
                raise ModelUnavailable
            extracts = synthesize(state["run_id"], state["findings"])
            name = "fixture_synthesis_verified" if state["evidence_source"] == "fixtures" else "synthesis_verified"
            events = [*events, name]
        except ModelUnavailable as error:
            reason = "model_unavailable"
            events = [*events, error.event]
        except ModelOutputInvalid:
            reason = "model_output_invalid"
            events = [*events, "model_output_rejected"]
    commentary = {}
    if state["synthesis_mode"] == "collaborative_model" and state["findings"] and reason not in (
        FRESHNESS_STOPS | {"policy_denied", "inconsistent_evidence"}
    ):
        context = model_context(state, partial=reason is not None)
        if context["goals"]:
            try:
                if comment is None:
                    raise ModelUnavailable
                commentary = comment(state["run_id"], context)
                events = [*events, "synthesis_verified"]
                if expanded_scenario(state["scenario"]) and any(
                    goal["goalId"] not in commentary for goal in context["goals"]
                ):
                    events = [*events, "model_output_rejected"]
            except ModelUnavailable as error:
                events = [*events, error.event]
            except ModelOutputInvalid:
                events = [*events, "model_output_rejected"]
    return {
        "status": "partial" if reason else "completed",
        "stop_reason": reason,
        "extracts": extracts,
        **({"commentary": commentary} if state["synthesis_mode"] in COLLABORATIVE_MODES else {}),
        "events": [*events, "run_finished"],
    }


def compile_workflow(checkpointer, synthesize=None, index=None, planner=None, cancelled=None, *, comment=None, product=None):
    graph = StateGraph(State)

    def monitored(name, node):
        def invoke(state: State) -> dict:
            with operation(f"agent.node.{name}", state["run_id"], {
                "agent.graph_version": state.get("graph_version", GRAPH_VERSION),
                "agent.remaining_calls": state["remaining_calls"],
                "agent.evidence_count": sum(len(row["evidence"]) for row in state["findings"]),
            }) as span:
                if cancelled is not None and cancelled(state["run_id"]):
                    result = cancellation(state)
                else:
                    result = node(state)
                    # A cancellation during an external call takes effect before the next node.
                    if name == "finish" and cancelled is not None and cancelled(state["run_id"]):
                        result = cancellation(state)
                if "events" in result:
                    result["event_trace_ids"] = event_trace_ids(state, result["events"])
                if reason := result.get("stop_reason"):
                    span.set_attribute("agent.stop_reason", reason)
                return result
        return invoke

    graph.add_node("clarify", monitored("clarify", clarify))
    graph.add_node("plan", monitored("plan", plan))
    graph.add_node("refine", monitored("refine", lambda state: refine(state, planner)))
    graph.add_node("review", monitored("review", lambda state: review(state, planner)))
    graph.add_node("retrieve", monitored("retrieve", lambda state: retrieve(state, index)))
    graph.add_node("finish", monitored("finish", lambda state: finish_run(state, synthesize, comment)))
    graph.add_node("read_product", monitored("read_product", lambda state: read_product(state, product)))
    graph.add_node("confirm_product", monitored("confirm_product", confirm_product))
    graph.add_conditional_edges(START,
                                lambda state: "read_product" if state["scenario"].get("product_url") else "plan")
    graph.add_conditional_edges("read_product",
                                lambda state: END if state["status"] == "cancelled" else "confirm_product")
    graph.add_conditional_edges("confirm_product",
                                lambda state: END if state["status"] == "cancelled" else "plan")
    graph.add_conditional_edges("plan", after_plan)
    graph.add_conditional_edges("clarify", after_clarify)
    graph.add_conditional_edges("refine", lambda state: END if state["status"] == "cancelled" else "retrieve")
    graph.add_conditional_edges("retrieve", next_step)
    graph.add_conditional_edges("review", after_review)
    graph.add_edge("finish", END)
    return graph.compile(checkpointer=checkpointer)


def event_trace_ids(state: State, events: list[str]) -> list[str | None]:
    prior = state.get("event_trace_ids", [])
    count = len(state["events"])
    history = [prior[i] if i < len(prior) else None for i in range(count)]
    return [*history, *([current_trace_id()] * (len(events) - count))]


def visible_events(run_id: str, state: State, paused: bool) -> list[dict]:
    events = state["events"]
    if paused and "clarification_requested" not in events:
        events = [*events, "clarification_requested"]
    trace_ids = state.get("event_trace_ids", [])
    stream = []
    for offset, name in enumerate(events):
        if name not in SAFE_EVENTS:
            continue
        trace_id = trace_ids[offset] if offset < len(trace_ids) else None
        trace_id = trace_id if isinstance(trace_id, str) and re.fullmatch(r"[a-f0-9]{32}", trace_id) else None
        stream.append({"eventId": f"{run_id}:{offset + 1}", "type": name, "traceId": trace_id})
    return stream


def public_view(run_id: str, state: State, paused: bool) -> dict:
    stream = visible_events(run_id, state, paused)
    scenario = state["scenario"]
    if expanded_scenario(scenario):
        return expanded_public_view(run_id, state, stream, paused)
    facts = scenario.get("facts", {})
    enhanced = scenario_enhanced(scenario)
    scope = scenario_scope(scenario, state.get("index_pin")) if enhanced else None
    findings = []
    for finding in state["findings"]:
        # A single selected extract cannot stand in for both role definitions.
        extract = state["extracts"].get(finding["question"]) if finding["question"] != "role_scope" else None
        citations = [finding["evidence"][extract["evidenceId"]]] if extract else finding["evidence"]
        findings.append({
            "question": QUESTIONS[finding["question"]],
            "organisationRole": state["role"],
            "finding": " ".join(row["text"] for row in citations),
            "citations": citations,
            **({"goalId": finding["question"], "sourceRefs": [{
                "url": citation["url"], "provision": citation["provision"], "edition": citation["version"],
            } for citation in citations]} if enhanced else {}),
        })
    issues = ["Organisation role is unconfirmed."] if state["role"] == "unknown" else []
    if unsupported_article_113(scenario.get("question", "")):
        issues.append(UNSUPPORTED_TIMING_NOTICE)
    assumptions = []
    if state["evidence_source"] == "fixtures":
        assumptions.append("Synthetic evidence; demonstration only.")
    else:
        assumptions.append("The brief covers selected official provisions and the editions identified by its citations.")
        if as_of := research_date(scenario):
            assumptions.append(f"The research used the requested date {as_of}.")
        if state["stop_reason"] in {"source_update_pending_review", "source_freshness_stale", "source_freshness_unverified",
                                    "source_withdrawn"}:
            issues.append("The Index could not establish that its source coverage is usable for the requested date.")
    if state["role"] == "unknown":
        assumptions.append("The brief does not assign organisation-specific obligations while the role is unconfirmed.")
    if enhanced:
        assumptions.append("The brief addresses the listed research questions within the selected evidence coverage.")
        if "operation_location" in facts:
            issues.append("The reported operating or output-use location does not establish territorial applicability.")
        if state["stop_reason"] == "unsupported_question":
            issues.append("The question does not map to a supported research goal in this Index.")
    if structured(state) and state["status"] != "running":
        covered = {finding["question"] for finding in state["findings"]}
        issues.extend(f"Coverage not established: {QUESTIONS[key]}" for key in state.get("research_plan", ()) if key not in covered)
    lead = None
    if (enhanced and state["evidence_source"] == "index" and state["status"] == "completed"
            and len(findings) == 1 and len(findings[0]["finding"]) <= MAX_ANSWER_LEAD_CHARS):
        finding = findings[0]
        lead = {
            "text": finding["finding"],
            "goalId": finding["goalId"],
            "asOf": scope["requestedAsOf"],
            "sourceRefs": finding["sourceRefs"],
            "qualifications": [*assumptions, *issues],
        }
    return {
        "contract": "agent.run.v1",
        "runId": run_id,
        "graphVersion": GRAPH_VERSION,
        "evidenceSource": state["evidence_source"],
        "fixtureVersion": FIXTURE_VERSION if state["evidence_source"] == "fixtures" else None,
        **({"scenarioContext": scope} if enhanced else {}),
        "synthesis": {"mode": state["synthesis_mode"], "model": MODEL if state["extracts"] or state.get("commentary") else None},
        "research": {
            "planningMode": state.get("planning_mode", "deterministic"),
            "planningCalls": state.get("planning_calls", 0),
            "questions": [{
                "id": key, "question": QUESTIONS[key],
                "coverage": state.get("coverage", {}).get(key, "not_checked"),
                "readAttempts": state.get("read_attempts", {}).get(key, 0),
            } for key in state.get("research_plan", ())],
        },
        "status": "awaiting_clarification" if paused else state["status"],
        "events": [event["type"] for event in stream],
        "eventStream": stream,
        "clarification": QUESTION if paused else None,
        "brief": {
            "findings": findings,
            **({"navigation": navigation_view(state)} if (
                state["synthesis_mode"] in COLLABORATIVE_MODES and state["status"] in {"completed", "partial"}
            ) else {}),
            **({"answerLead": lead} if lead else {}),
            "assumptions": assumptions,
            "openIssues": issues,
            "checklist": [{
                "questionId": row["question"],
                "action": (scenario_follow_up(row["question"], facts, state["role"]) if enhanced else
                           FOLLOW_UP_ACTIONS[row["question"]]),
                "citationRefs": [{
                    "provision": item["provision"], "version": item["version"],
                } for item in finding["citations"]],
            } for row, finding in zip(state["findings"], findings, strict=True)],
            "scenarioFacts": facts,
            **({"scope": scope, "applicability": {
                "organisationRole": state["role"],
                "roleStatus": "unconfirmed" if state["role"] in {None, "unknown"} else "caller_reported",
                "geographicScope": "index_research_scope_only",
            }} if enhanced else {}),
            "stopReason": state["stop_reason"],
        } if findings or state["status"] != "running" else None,
    }


def expanded_public_view(run_id, state, stream, paused=False):
    scenario = state["scenario"]
    scope = scope_view(scenario, state.get("index_pin"))
    questions = []
    for goal in state.get("research_plan", ()):
        part = research_part(state, goal)
        questions.append({
            **part, "question": part["question"] if state.get("research_parts") else goal_label(part["jurisdiction"]),
            "coverage": state.get("coverage", {}).get(goal, "not_checked"),
            "readAttempts": state.get("read_attempts", {}).get(goal, 0),
            "actualRetrievalMode": state.get("actual_modes", {}).get(goal),
            **state.get("locator_scopes", {}).get(goal, {}),
        })
    findings = []
    for finding in state["findings"]:
        goal = finding["question"]
        part = research_part(state, goal)
        market = part["jurisdiction"]
        citations = [official_link_citation(row) if official_link_only(row) else row for row in finding["evidence"]]
        text = " ".join(row["text"] for row in citations if "text" in row)
        findings.append({
            "goalId": goal, "jurisdiction": market,
            "question": part["question"] if state.get("research_parts") else goal_label(market),
            "organisationRole": state["role"], "finding": text or OFFICIAL_LINK_NOTICE, "citations": citations,
            "sourceRefs": [{key: row[key] for key in ("sourceId", "edition", "url", "provision", "authority", "jurisdiction")}
                           for row in citations],
        })
    reason = state["stop_reason"]
    navigation = expanded_navigation_view(state)
    context = state.get("product_context")
    if context and context["status"] != "review":
        navigation["productContext"] = context
    return {
        "contract": "agent.run.v1", "runId": run_id, "graphVersion": state["graph_version"],
        "evidenceSource": state["evidence_source"], "fixtureVersion": None,
        "scenarioContext": scope, "historicalEvidenceOnly": True,
        "synthesis": {"mode": state["synthesis_mode"], "model": MODEL if navigation["promptVersion"] else None},
        "research": {"planningMode": "deterministic", "planningCalls": 0, "questions": questions},
        "status": "awaiting_clarification" if paused else state["status"], "events": [event["type"] for event in stream], "eventStream": stream,
        "clarification": ({"field": "product_context", "productContext": context}
                          if paused and context else None),
        "brief": {
            "findings": findings, "navigation": navigation,
            "assumptions": ["The links point to dated versions of the rules."],
            "openIssues": [READING[reason]] if reason in READING else [],
            "checklist": [], "scenarioFacts": scenario.get("facts", {}), "scope": scope,
            "stopReason": reason,
        } if findings or state["status"] != "running" else None,
    }


def safe_command_replay(result):
    """Apply current delivery policy to responses stored by older Agent code."""
    if result.get("historicalEvidenceOnly") is not True or not result.get("brief"):
        return result
    brief = result["brief"]
    navigation = brief["navigation"]
    if not any(official_link_only(row) and (row.get("delivery") != OFFICIAL_LINK_ONLY
                                           or "text" in row or "quote" in row)
               for findings, field in ((brief["findings"], "citations"), (navigation["findings"], "sources"))
               for finding in findings for row in finding[field]):
        return result
    findings = []
    for finding in brief["findings"]:
        citations = finding["citations"]
        if any(official_link_only(row) for row in citations):
            citations = [official_link_citation(row) if official_link_only(row) else row for row in citations]
            finding = {**finding, "citations": citations,
                       "finding": " ".join(row["text"] for row in citations if "text" in row) or OFFICIAL_LINK_NOTICE}
        findings.append(finding)
    guidance = []
    for finding in navigation["findings"]:
        sources = finding["sources"]
        if any(official_link_only(row) for row in sources):
            finding = {**finding,
                       "sources": [official_link_citation(row) if official_link_only(row) else row for row in sources],
                       "commentaryMode": "template", "commentary": OFFICIAL_LINK_NOTICE,
                       "factRefs": [], "evidenceRefs": list(range(len(sources)))}
        guidance.append(finding)
    models = sum(finding["commentaryMode"] == "model" for finding in guidance)
    return {**result, "synthesis": {**result["synthesis"], "model": MODEL if models else None},
            "brief": {**brief, "findings": findings, "navigation": {
                **{key: value for key, value in navigation.items()
                   if key not in ("researchSummary", "scenarioUnderstanding")}, "findings": guidance,
                "overview": "The links below show which parts of the rules are worth checking.",
                "mode": ("mixed" if models < len(guidance) else "model") if models else "template",
                "promptVersion": navigation["promptVersion"] if models else None,
            }}}
