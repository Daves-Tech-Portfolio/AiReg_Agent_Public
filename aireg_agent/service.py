"""Caller-authorized local checkpoint commands."""

from contextlib import contextmanager
import fcntl
from hashlib import sha256
from hmac import compare_digest
import os
from pathlib import Path
import re
import sqlite3
from time import time
from uuid import uuid4

from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.types import Command
from langsmith import tracing_context

from .navigation import COLLABORATIVE_MODES
from .expanded import expanded_scenario, validate_scope
from .product import product_selection, product_url
from .company import browser_company_advance, COMPANY_ADVANCE_NODES, company_review
from .smartrouter import ModelUnavailable
from .planning import MAX_TOOL_CALLS, validate_scenario_details
from .telemetry import current_trace_id, operation
from .workflow import (
    QUESTION, Role, Scenario, State, compatible_graph, compile_workflow, event_trace_ids, graph_version, public_view,
)

CHECKPOINT_TTL = 24 * 60 * 60


class RunError(Exception):
    """Expected command failure safe to show to the caller."""


class RunUnavailable(RunError):
    """The run cannot be accessed with this session."""


@contextmanager
def local_runs(path: Path, owner_token: str, *, smartrouter=None, synthesis_enabled=False, index=None):
    if len(owner_token.encode()) < 32 or len(owner_token.encode()) > 512:
        raise RunError("Use an authenticated owner token of 32–512 bytes.")
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    lock_fd = os.open(str(path) + ".lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RunError("Checkpoint store is busy; retry the command.") from None
        db_fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        try:
            if os.fstat(db_fd).st_mode & 0o077:
                raise RunError("Checkpoint file must be private to the operator.")
            connection = sqlite3.connect(path, check_same_thread=False)
            try:
                synthesis = None
                if synthesis_enabled and smartrouter is not None:
                    synthesis = model_synthesis(path, smartrouter)
                with tracing_context(enabled=False):
                    yield ResearchRuns(compile_workflow(SqliteSaver(connection), synthesis, index), owner_token,
                                       synthesis_enabled=synthesis is not None, index_origin=index.origin if index else None,
                                       index_retrieval_mode=getattr(index, "retrieval_mode", None))
            finally:
                connection.close()
        finally:
            os.close(db_fd)
    finally:
        os.close(lock_fd)


def model_synthesis(path, smartrouter):
    def synthesize(run_id, findings):
        # Commit admission before the only external call. On crash or ambiguity,
        # recovery preserves fixture evidence without a possible duplicate charge.
        connection = sqlite3.connect(path)
        try:
            with connection:
                connection.execute("CREATE TABLE IF NOT EXISTS model_attempts (run_id TEXT PRIMARY KEY)")
                reservation = connection.execute(
                    "INSERT OR IGNORE INTO model_attempts(run_id) VALUES (?)", (run_id,),
                )
                if reservation.rowcount != 1:
                    raise ModelUnavailable
        finally:
            connection.close()
        return smartrouter.synthesize(findings)

    return synthesize


class ResearchRuns:
    def __init__(self, graph, owner_token: str, clock=time, *, synthesis_enabled=False, index_origin=None,
                 index_retrieval_mode=None):
        self.graph = graph
        self.owner_digest = sha256(owner_token.encode()).hexdigest()
        self.clock = clock
        self.synthesis_enabled = synthesis_enabled
        self.index_origin = index_origin
        self.index_retrieval_mode = index_retrieval_mode if index_retrieval_mode in ("hybrid", "lexical") else None

    def _config(self, run_id: str) -> dict:
        if not re.fullmatch(r"[a-f0-9]{32}", run_id):
            raise RunUnavailable("Run unavailable.")
        return {"configurable": {"thread_id": run_id}, "recursion_limit": 24}

    def _authorized(self, run_id: str):
        config = self._config(run_id)
        snapshot = self.graph.get_state(config)
        state = snapshot.values
        owner = state.get("owner_digest")
        if not owner or not compare_digest(owner, self.owner_digest):
            raise RunUnavailable("Run unavailable.")
        if not compatible_graph(state):
            raise RunError("Run uses an incompatible checkpoint version.")
        if state["expires_at"] <= self.clock():
            raise RunUnavailable("Run has expired.")
        return config, snapshot

    def validate_start(self, scenario: Scenario, max_tool_calls: int, access: str,
                       synthesis_mode="fixtures", evidence_source="fixtures", planning_mode="deterministic") -> None:
        if "retrieval_mode" in scenario and (evidence_source != "index" or not self.index_retrieval_mode):
            raise RunError("Retrieval mode selection requires a live Index connection.")
        if evidence_source not in ("fixtures", "index"):
            raise RunError("Unknown evidence source.")
        if evidence_source == "index" and (not self.index_origin or access != "allowed" or synthesis_mode not in ("fixtures", "smartrouter_index", *COLLABORATIVE_MODES)):
            raise RunError("Index evidence requires an enabled connection and deterministic synthesis.")
        if planning_mode not in ("deterministic", "smartrouter"):
            raise RunError("Unknown planning mode.")
        try:
            validate_scenario_details(scenario)
            if "product_url" in scenario:
                product_url(scenario["product_url"])
                if not expanded_scenario(scenario):
                    raise ValueError
            if expanded_scenario(scenario):
                validate_scope(scenario)
                if (evidence_source != "index" or planning_mode != "deterministic"
                        or synthesis_mode not in ("fixtures", *COLLABORATIVE_MODES)):
                    raise ValueError
        except ValueError:
            raise RunError("Invalid scenario details.") from None
        if synthesis_mode not in ("fixtures", "smartrouter_fixture", "smartrouter_index", *COLLABORATIVE_MODES):
            raise RunError("Unknown synthesis mode.")
        if synthesis_mode in COLLABORATIVE_MODES and planning_mode != "deterministic":
            raise RunError("Collaborative briefs require deterministic planning.")
        if synthesis_mode.startswith("smartrouter") and not self.synthesis_enabled:
            raise RunError("SmartRouter fixture synthesis is disabled.")
        if (
            (not expanded_scenario(scenario) and not re.fullmatch(r"[A-Z]{2}", scenario["jurisdiction"]))
            or scenario["organisation_role"] not in [None, *QUESTION["choices"]]
            or type(scenario["include_timing"]) is not bool
            or type(max_tool_calls) is not int or not 0 <= max_tool_calls <= MAX_TOOL_CALLS
            or access not in {"allowed", "denied"}
        ):
            raise RunError("Invalid fixture scenario or budget.")
    def start(self, scenario: Scenario, max_tool_calls: int, access: str,
              synthesis_mode="fixtures", evidence_source="fixtures", planning_mode="deterministic",
              *, run_id=None, expires_at=None) -> dict:
        self.validate_start(scenario, max_tool_calls, access, synthesis_mode, evidence_source, planning_mode)
        if evidence_source == "index" and self.index_retrieval_mode and "retrieval_mode" not in scenario:
            scenario = {**scenario, "retrieval_mode": self.index_retrieval_mode}
        run_id = run_id or uuid4().hex
        config = self._config(run_id)
        if self.graph.get_state(config).values:
            raise RunError("Run already has a checkpoint.")
        state: State = {
            "graph_version": graph_version(scenario),
            "owner_digest": self.owner_digest,
            "run_id": run_id,
            "synthesis_mode": synthesis_mode,
            "planning_mode": planning_mode,
            "extracts": {},
            "expires_at": expires_at if expires_at is not None else int(self.clock()) + CHECKPOINT_TTL,
            "scenario": scenario,
            "role": scenario["organisation_role"],
            "access": access,
            "evidence_source": evidence_source,
            "index_origin": self.index_origin if evidence_source == "index" else None,
            "remaining_calls": max_tool_calls,
            "questions": [],
            "findings": [],
            "events": ["run_started"],
            "stop_reason": None,
            "status": "running",
        }
        with operation("agent.run.start", run_id):
            state["event_trace_ids"] = [current_trace_id()]
            self.graph.invoke(state, config)
        return self.status(run_id)

    def checkpoint_id(self, run_id: str, *, allow_missing=False):
        config = self._config(run_id)
        snapshot = self.graph.get_state(config) if allow_missing else self._authorized(run_id)[1]
        if not snapshot.values and allow_missing:
            return None
        if allow_missing and not compare_digest(snapshot.values.get("owner_digest", ""), self.owner_digest):
            raise RunUnavailable("Run unavailable.")
        return snapshot.config["configurable"]["checkpoint_id"]

    def recover(self, run_id: str) -> dict:
        config, snapshot = self._authorized(run_id)
        if (snapshot.values["status"] == "running" and not snapshot.interrupts and snapshot.next
                and not COMPANY_ADVANCE_NODES.intersection(snapshot.next)):
            with operation("agent.run.recover", run_id):
                self.graph.invoke(None, config)
        return self.status(run_id)

    def status(self, run_id: str) -> dict:
        _, snapshot = self._authorized(run_id)
        result = public_view(run_id, snapshot.values, bool(snapshot.interrupts))
        if result["status"] == "running" and COMPANY_ADVANCE_NODES.intersection(snapshot.next):
            result["readyToAdvance"] = True
        return result

    def validate_mutation(self, run_id: str, command: str, role=None) -> None:
        _, snapshot = self._authorized(run_id)
        status = snapshot.values["status"]
        if command == "clarify":
            if not snapshot.interrupts or status != "running":
                raise RunError("Run is not awaiting clarification.")
            self._validate_clarification(snapshot, role)
        elif command == "advance":
            browser_checkpoint = COMPANY_ADVANCE_NODES.intersection(snapshot.next)
            if (snapshot.interrupts or status != "running" or not snapshot.next
                    or (browser_company_advance.get() and not browser_checkpoint)):
                raise RunError("Run has no interrupted execution to advance.")
        elif command == "cancel" and status not in ("running", "cancelled"):
            raise RunError("Run has already finished.")

    @staticmethod
    def _validate_clarification(snapshot, answer):
        if "confirm_company" in snapshot.next:
            try:
                company_review(answer)
            except ValueError as error:
                raise RunError(str(error)) from None
        elif "confirm_product" in snapshot.next:
            try:
                product_selection(snapshot.values["product_context"], answer)
            except ValueError as error:
                raise RunError(str(error)) from None
        elif answer not in QUESTION["choices"]:
            raise RunError("Use provider, deployer or unknown.")

    def clarify(self, run_id: str, role: Role | dict) -> dict:
        config, snapshot = self._authorized(run_id)
        if not snapshot.interrupts or snapshot.values["status"] != "running":
            raise RunError("Run is not awaiting clarification.")
        self._validate_clarification(snapshot, role)
        with operation("agent.run.clarify", run_id):
            self.graph.invoke(Command(resume=role), config)
        return self.status(run_id)

    def advance(self, run_id: str) -> dict:
        config, snapshot = self._authorized(run_id)
        if snapshot.interrupts or snapshot.values["status"] != "running" or not snapshot.next:
            raise RunError("Run has no interrupted execution to advance.")
        with operation("agent.run.advance", run_id):
            self.graph.invoke(None, config)
        return self.status(run_id)

    def cancel(self, run_id: str, *, accepted_active=False) -> dict:
        config, snapshot = self._authorized(run_id)
        state = snapshot.values
        if state["status"] == "cancelled":
            return self.status(run_id)
        if state["status"] != "running" and not accepted_active:
            raise RunError("Run has already finished.")
        events = state["events"]
        if snapshot.interrupts and "clarification_requested" not in events:
            events = [*events, "clarification_requested"]
        events = [*events, "run_cancelled"]
        with operation("agent.run.cancel", run_id, {"agent.outcome": "cancelled"}):
            self.graph.update_state(config, {
                "status": "cancelled",
                "stop_reason": "operator_cancelled",
                "events": events,
                "event_trace_ids": event_trace_ids(state, events),
            }, as_node="finish")
        return self.status(run_id)
