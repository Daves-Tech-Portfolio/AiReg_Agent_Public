"""Postgres checkpoints and serialized, idempotent caller operations."""
from contextlib import contextmanager
from hashlib import sha256
import json
import os
from pathlib import Path
from time import monotonic, time
from uuid import uuid4

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from langgraph.checkpoint.postgres import PostgresSaver
from langsmith import tracing_context

from .evidence import MalformedEvidence
from .index_http import IndexDenied, IndexReleaseChanged, IndexUnavailable, REQUEST_TIMEOUT
from .product import inspect_product
from .company import COMPANY_ADVANCE_NODES, company_enabled, company_profile
from .service import ResearchRuns, RunError, RunUnavailable
from .smartrouter import ModelRequestLimit, ModelUnavailable
from .workflow import compatible_graph, compile_workflow, safe_command_replay, visible_events
from .public_access import BROWSER_SESSION_SECONDS, browser_expiry, public_context


COMMAND_LOCK = 731
CAPACITY_LOCK = 732
EXECUTION_SECONDS = 45
MODEL_TIMEOUT_SECONDS = 12
CHECKPOINT_MARGIN_SECONDS = 2
MAX_CONCURRENT_MUTATIONS = 4
MAX_ACTIVE_RUNS = 40
MAX_OWNER_ACTIVE_RUNS = 3
MAX_REQUESTS_PER_HOUR = 600
MAX_OWNER_REQUESTS_PER_HOUR = 60
MAX_STARTS_PER_HOUR = 100
MAX_OWNER_STARTS_PER_HOUR = 12
MAX_MODEL_CALLS_PER_HOUR = 40
MAX_OWNER_MODEL_CALLS_PER_HOUR = 6
COMPANY_INDEX_FAILURES = {error.__name__: error for error in
                          (IndexDenied, IndexReleaseChanged, IndexUnavailable, MalformedEvidence)}
MAX_PROGRESS_PER_HOUR = 1800
MAX_OWNER_PROGRESS_PER_HOUR = 180


class RunLimited(RunError):
    """A durable workload or concurrency limit prevented the requested action."""

    def __init__(self, message, retry_after, kind="request_hour"):
        super().__init__(message)
        self.retry_after = retry_after
        self.kind = kind

    def response_headers(self):
        return {"Retry-After": str(self.retry_after), "X-Agent-Limit": self.kind}


def migrate(connection_string):
    with psycopg.connect(connection_string, autocommit=True, row_factory=dict_row) as connection:
        PostgresSaver(connection).setup()
        for path in sorted((Path(__file__).resolve().parent.parent / "migrations").glob("*.sql")):
            connection.execute(path.read_text())


def admit(connection, owner, operation, global_limit, owner_limit):
    scopes = ((f"{operation}:global", global_limit), (f"{operation}:{owner}", owner_limit))
    # Both counters advance together. The fixed global-first order serializes
    # admission for this workload across instances without locking network work.
    with connection.transaction():
        for scope, limit in scopes:
            row = connection.execute(
                """INSERT INTO agent_admission(scope, hour, used)
                   VALUES (%s, date_trunc('hour', now()), 1)
                   ON CONFLICT (scope, hour) DO UPDATE SET used = agent_admission.used + 1
                   WHERE agent_admission.used < %s
                   RETURNING used""",
                (scope, limit),
            ).fetchone()
            if not row:
                raise RunLimited("Agent workload limit reached. Retry after the current hour.",
                                 3600 - int(time()) % 3600)


def admit_public_start(connection, network):
    # reserve() already has a transaction and the global capacity lock. Cookie
    # rotation changes the owner, but never this coarse network admission key.
    with connection.transaction():
        try:
            admit(connection, network, "public_start", 20, 3)
        except RunLimited as error:
            raise RunLimited("Public research hourly limit reached. Retry after the current hour.", error.retry_after, "research_hour") from None
        row = connection.execute(
            """INSERT INTO agent_admission(scope,hour,used)
               VALUES ('public_day:global', date_trunc('day', now() AT TIME ZONE 'UTC') AT TIME ZONE 'UTC', 1)
               ON CONFLICT (scope,hour) DO UPDATE SET used=agent_admission.used+1
               WHERE agent_admission.used < 80 RETURNING used"""
        ).fetchone()
        if not row:
            raise RunLimited("Public research daily limit reached. Retry tomorrow.", 86400 - int(time()) % 86400, "research_day")


class TimedIndex:
    def __init__(self, adapter, deadline, connection=None):
        self.adapter = adapter
        self.origin = adapter.origin
        self.retrieval_mode = getattr(adapter, "retrieval_mode", None)
        self.deadline = deadline
        self.connection = connection

    def search(self, *args, **options):
        if self.deadline - monotonic() < REQUEST_TIMEOUT + CHECKPOINT_MARGIN_SECONDS:
            raise IndexUnavailable
        return self.adapter.search(*args, **options)

    def search_expanded(self, *args, **options):
        if self.deadline - monotonic() < REQUEST_TIMEOUT + CHECKPOINT_MARGIN_SECONDS:
            raise IndexUnavailable
        return self.adapter.search_expanded(*args, **options)

    def company_search(self, run_id, goal, *args, **options):
        if self.connection is None:
            return self.search_expanded(*args, **options)
        phase = "company-index:" + goal
        row = self.connection.execute(
            "INSERT INTO agent_model_attempts(run_id,phase) VALUES (%s,%s) ON CONFLICT DO NOTHING RETURNING run_id",
            (run_id, phase),
        ).fetchone()
        if row is None:
            saved = self.connection.execute(
                "SELECT result FROM agent_model_attempts WHERE run_id=%s AND phase=%s", (run_id, phase),
            ).fetchone()
            if saved and saved["result"] is not None:
                result = saved["result"]
                if failure := COMPANY_INDEX_FAILURES.get(result.get("failure")):
                    raise failure
                return result["evidence"]
            raise IndexUnavailable
        try:
            result = self.search_expanded(*args, **options)
        except tuple(COMPANY_INDEX_FAILURES.values()) as error:
            self._save_company_search(run_id, phase, {"failure": type(error).__name__})
            raise
        self._save_company_search(run_id, phase, {"evidence": result})
        return result

    def _save_company_search(self, run_id, phase, value):
        self.connection.execute("UPDATE agent_model_attempts SET result=%s WHERE run_id=%s AND phase=%s",
                                (Jsonb(value), run_id, phase))


def admitted_model(connection, owner, deadline, phase, operation):
    def call(run_id, *args):
        with connection.transaction():
            row = connection.execute(
                "INSERT INTO agent_model_attempts(run_id,phase) VALUES (%s,%s) ON CONFLICT DO NOTHING RETURNING run_id",
                (run_id, phase),
            ).fetchone()
            if row:
                if deadline - monotonic() < MODEL_TIMEOUT_SECONDS + CHECKPOINT_MARGIN_SECONDS:
                    raise ModelUnavailable
                try:
                    owner_limit = MAX_OWNER_MODEL_CALLS_PER_HOUR
                    configured = os.getenv("AIREG_AGENT_TESTER_MODEL_CALLS_PER_HOUR", "")
                    public = public_context.get()
                    if public is None and configured.isascii() and configured.isdecimal() and len(configured) <= 2:
                        owner_limit = min(MAX_MODEL_CALLS_PER_HOUR, max(owner_limit, int(configured)))
                    admission_owner = f"public-network:{public.network_digest}" if public else owner
                    admit(connection, admission_owner, "model", MAX_MODEL_CALLS_PER_HOUR, owner_limit)
                except RunLimited:
                    raise ModelRequestLimit from None
        if not row:
            saved = connection.execute(
                "SELECT result FROM agent_model_attempts WHERE run_id=%s AND phase=%s", (run_id, phase),
            ).fetchone()
            if saved and saved["result"] is not None:
                return saved["result"]
            raise ModelUnavailable
        result = operation(*args)
        connection.execute("UPDATE agent_model_attempts SET result=%s WHERE run_id=%s AND phase=%s",
                           (Jsonb(result), run_id, phase))
        return result
    return call


@contextmanager
def postgres_runs(connection_string, owner_token, *, index=None, synthesize=None, planner=None,
                  model=None, deadline=None):
    if not 32 <= len(owner_token.encode()) <= 512:
        raise RunError("Use an authenticated owner token of 32–512 bytes.")
    if deadline is None:
        deadline = monotonic() + EXECUTION_SECONDS
    owner = sha256(owner_token.encode()).hexdigest()
    options = {"autocommit": True, "row_factory": dict_row, "connect_timeout": 5,
               "options": "-c statement_timeout=5000"}
    # LangGraph writes checkpoints on a background thread using pipeline mode.
    # Only its saver may use this session. Admission and advisory locks have
    # their own session, including queries executed inside graph nodes.
    with (psycopg.connect(connection_string, **options) as connection,
          psycopg.connect(connection_string, **options) as checkpoint_connection):
        if index is not None:
            index = TimedIndex(index, deadline, connection)
        comment = None
        product = None
        company_extract = None
        company_discover = None
        if model is not None:
            if (comment_method := getattr(model, "comment", None)) is not None:
                comment = admitted_model(connection, owner, deadline, "commentary", comment_method)
            if (extract := getattr(model, "extract_product", None)) is not None:
                product = admitted_model(connection, owner, deadline, "product",
                                         lambda url: inspect_product(url, extract, deadline=deadline))
            if (discover_business := getattr(model, "discover_company", None)) is not None:
                company_discover = admitted_model(connection, owner, deadline, "company-discovery", discover_business)
            if (extract_business := getattr(model, "extract_company", None)) is not None:
                company_extract = admitted_model(connection, owner, deadline, "company-profile", extract_business)
            synthesize = admitted_model(connection, owner, deadline, "synthesis", model.synthesize)

            def planner(run_id, phase, context):
                return admitted_model(connection, owner, deadline, phase, lambda data: model.plan(phase, data))(
                    run_id, context,
                )

        def cancelled(run_id):
            row = connection.execute(
                "SELECT cancel_request_key IS NOT NULL AS requested FROM agent_run_registry WHERE run_id=%s",
                (run_id,),
            ).fetchone()
            return bool(row and row["requested"])

        def profile(run_id, url, question):
            extract = (lambda pages: company_extract(run_id, pages, question)) if company_extract else None
            discover = (lambda *args: company_discover(run_id, *args)) if company_discover else None
            return company_profile(url, question, extract, deadline=deadline, discover=discover)

        with tracing_context(enabled=False):
            graph = compile_workflow(PostgresSaver(checkpoint_connection), synthesize, index, planner, cancelled,
                                     comment=comment, product=product, company=profile if company_enabled() else None)
            runs = ResearchRuns(graph,
                                owner_token, synthesis_enabled=synthesize is not None,
                                index_origin=index.origin if index else None,
                                index_retrieval_mode=getattr(index, "retrieval_mode", None))
            yield connection, runs


# The command timestamp also bounds runs created by earlier releases that set a 24-hour expiry.
EXPIRED_RUN = """(
    expires_at <= now() OR (prepared_until IS NOT NULL AND prepared_until <= now()) OR EXISTS (
        SELECT 1 FROM agent_commands c WHERE c.run_id = agent_run_registry.run_id
        AND c.created_at <= now() - interval '1 second' * %s
    )
)"""


def prune_expired(connection, *, limit=8):
    # Take the same owner lock as execution, without waiting, before pruning.
    candidates = connection.execute(
        f"SELECT run_id, owner_digest FROM agent_run_registry WHERE {EXPIRED_RUN} ORDER BY expires_at LIMIT %s",
        (BROWSER_SESSION_SECONDS, limit),
    ).fetchall()
    deleted = 0
    for row in candidates:
        with connection.transaction():
            locked = connection.execute(
                "SELECT pg_try_advisory_xact_lock(hashtextextended(%s, %s)) AS acquired",
                (row["owner_digest"], COMMAND_LOCK),
            ).fetchone()["acquired"]
            if not locked:
                continue
            run_id = row["run_id"]
            removed = connection.execute(
                f"DELETE FROM agent_run_registry WHERE run_id=%s AND {EXPIRED_RUN} RETURNING run_id",
                (run_id, BROWSER_SESSION_SECONDS),
            ).fetchone()
            if removed:
                PostgresSaver(connection).delete_thread(run_id)
                connection.execute("DELETE FROM agent_model_attempts WHERE run_id=%s", (run_id,))
                connection.execute("UPDATE agent_commands SET response=NULL, checkpoint_before=NULL WHERE run_id=%s", (run_id,))
                deleted += 1
    connection.execute(
        """DELETE FROM agent_commands WHERE (owner_digest, idempotency_key) IN (
            SELECT owner_digest, idempotency_key FROM agent_commands c
            WHERE created_at <= now() - interval '1 second' * %s
              AND NOT EXISTS (SELECT 1 FROM agent_run_registry r WHERE r.run_id=c.run_id)
            LIMIT %s
        )""", (BROWSER_SESSION_SECONDS, max(64, limit)),
    )
    connection.execute(
        """DELETE FROM agent_admission WHERE (scope, hour) IN (
            SELECT scope, hour FROM agent_admission
            WHERE hour < now() - interval '2 days'
               OR (scope <> 'public_day:global' AND hour <= now() - interval '1 second' * %s) LIMIT %s
        )""", (BROWSER_SESSION_SECONDS, max(64, limit)),
    )
    return deleted


def scheduled_cleanup(connection_string):
    with psycopg.connect(connection_string, autocommit=True, row_factory=dict_row,
                         connect_timeout=5, options="-c statement_timeout=5000") as connection:
        return prune_expired(connection, limit=16)


def registry_record(connection, run_id, owner):
    record = connection.execute(
        f"SELECT * FROM agent_run_registry WHERE run_id=%s AND owner_digest=%s AND NOT {EXPIRED_RUN}",
        (run_id, owner, BROWSER_SESSION_SECONDS),
    ).fetchone()
    if not record:
        raise RunUnavailable("Run unavailable or expired.")
    return record


@contextmanager
def mutation_slot(connection):
    for slot in range(MAX_CONCURRENT_MUTATIONS):
        acquired = connection.execute(
            "SELECT pg_try_advisory_lock(%s,%s) AS acquired", (CAPACITY_LOCK, slot),
        ).fetchone()["acquired"]
        if acquired:
            break
    else:
        raise RunLimited("Agent execution capacity reached. Retry shortly.", 5, "busy")
    try:
        yield
    finally:
        connection.execute("SELECT pg_advisory_unlock(%s,%s)", (CAPACITY_LOCK, slot))


def start_args(payload):
    return (payload["scenario"], payload.get("max_tool_calls", 2), "allowed",
            payload.get("synthesis_mode", "fixtures"), payload.get("evidence_source", "fixtures"),
            payload.get("planning_mode", "deterministic"))


def admit_start(connection, owner):
    connection.execute("SELECT pg_advisory_xact_lock(%s,%s)", (CAPACITY_LOCK, -1))
    active = connection.execute(
        """SELECT count(*) AS total, count(*) FILTER (WHERE owner_digest=%s) AS owner_total
           FROM agent_run_registry WHERE terminal_at IS NULL AND expires_at > now()
           AND (prepared_until IS NULL OR prepared_until > now())""",
        (owner,),
    ).fetchone()
    if active["total"] >= MAX_ACTIVE_RUNS or active["owner_total"] >= MAX_OWNER_ACTIVE_RUNS:
        raise RunLimited("Agent active-run limit reached. Complete or cancel an existing run.", 60, "active_run")
    admit(connection, owner, "start", MAX_STARTS_PER_HOUR, MAX_OWNER_STARTS_PER_HOUR)


def reserve(connection, runs, command, payload, key, digest, *, prepare=False):
    owner = runs.owner_digest
    with connection.transaction():
        if command == "start":
            runs.validate_start(*start_args(payload))
            admit_start(connection, owner)
            if (identity := public_context.get()) is not None:
                admit_public_start(connection, identity.network_digest)
            run_id, before = uuid4().hex, None
            record = connection.execute(
                """INSERT INTO agent_run_registry(run_id, owner_digest, expires_at, prepared_until)
                   VALUES (%s, %s, LEAST(now() + interval '1 second' * %s, to_timestamp(%s)),
                           CASE WHEN %s THEN now() + interval '2 minutes' END) RETURNING *""",
                (run_id, owner, BROWSER_SESSION_SECONDS, browser_expiry.get(), prepare),
            ).fetchone()
        else:
            run_id = payload["run_id"]
            record = registry_record(connection, run_id, owner)
            before = runs.checkpoint_id(run_id)
            if payload.get("revision") != record["revision"]:
                raise RunError("Run revision changed.")
            if connection.execute(
                "SELECT 1 FROM agent_commands WHERE run_id=%s AND response IS NULL LIMIT 1", (run_id,),
            ).fetchone():
                raise RunError("A command was interrupted. Replay that command with its original idempotency key.")
            runs.validate_mutation(run_id, command, payload.get("role"))
        connection.execute(
            """INSERT INTO agent_commands(owner_digest,idempotency_key,request_digest,run_id,checkpoint_before)
               VALUES (%s,%s,%s,%s,%s)""",
            (owner, key, digest, run_id, before),
        )
    return record, before


def request_cancel(connection_string, owner_token, run_id, revision, key):
    if not isinstance(key, str) or not 8 <= len(key) <= 80:
        raise RunError("A mutation requires an idempotency key of 8–80 characters.")
    owner = sha256(owner_token.encode()).hexdigest()
    with psycopg.connect(connection_string, autocommit=True, row_factory=dict_row,
                         connect_timeout=5, options="-c statement_timeout=5000") as connection:
        admit(connection, owner, "request", MAX_REQUESTS_PER_HOUR, MAX_OWNER_REQUESTS_PER_HOUR)
        with connection.transaction():
            record = connection.execute(
                f"""SELECT revision, terminal_at, prepared_until, cancel_request_key, cancel_request_revision
                   FROM agent_run_registry WHERE run_id=%s AND owner_digest=%s AND NOT {EXPIRED_RUN}
                   FOR UPDATE""", (run_id, owner, BROWSER_SESSION_SECONDS),
            ).fetchone()
            if not record:
                raise RunUnavailable("Run unavailable or expired.")
            base = {"contract": "agent.cancel.v1", "runId": run_id, "revision": revision}
            if record["cancel_request_key"] == key:
                if record["cancel_request_revision"] != revision:
                    raise RunError("Idempotency key was used for a different request.")
                return {**base, "status": "cancellation_requested"}
            if record["revision"] != revision:
                raise RunError("Run revision changed.")
            if record["terminal_at"] is not None:
                return {**base, "status": "already_finished"}
            if record["cancel_request_key"]:
                raise RunError("Cancellation has already been requested.")
            if record["prepared_until"] is not None:
                raise RunError("Run is prepared and has not started.")
            active = connection.execute(
                "SELECT 1 FROM agent_commands WHERE run_id=%s AND response IS NULL LIMIT 1", (run_id,),
            ).fetchone()
            if not active:
                raise RunError("Run is paused. Use the cancel operation.")
            connection.execute(
                """UPDATE agent_run_registry SET cancel_request_key=%s, cancel_request_revision=%s
                   WHERE run_id=%s""", (key, revision, run_id),
            )
            return {**base, "status": "cancellation_requested"}


def complete_command(connection, runs, command, payload, key, record, before):
    run_id = record["run_id"]
    revision = record["revision"] + int(command != "start")
    with mutation_slot(connection):
        if record["prepared_until"] is not None:
            activated = connection.execute(
                """UPDATE agent_run_registry SET prepared_until=NULL
                   WHERE run_id=%s AND expires_at > now() AND prepared_until > now() RETURNING expires_at""", (run_id,),
            ).fetchone()
            if not activated:
                raise RunUnavailable("Run reservation expired.")
            record["expires_at"] = activated["expires_at"]
        actual = runs.checkpoint_id(run_id, allow_missing=command == "start")
        if before != actual:
            result = runs.recover(run_id)
        elif command == "start":
            result = runs.start(*start_args(payload), run_id=run_id, expires_at=int(record["expires_at"].timestamp()))
        elif command == "clarify":
            result = runs.clarify(run_id, payload["role"])
        else:
            result = getattr(runs, command)(run_id)
        with connection.transaction():
            # Serialize final publication against a cancellation claimed after the last checkpoint.
            flag = connection.execute(
                "SELECT cancel_request_key FROM agent_run_registry WHERE run_id=%s FOR UPDATE", (run_id,),
            ).fetchone()
            if flag["cancel_request_key"] and result["status"] != "cancelled":
                result = runs.cancel(run_id, accepted_active=True)
            result["revision"] = revision
            terminal = result["status"] in ("completed", "partial", "cancelled")
            connection.execute(
                """UPDATE agent_run_registry SET revision=%s,
                   terminal_at=CASE WHEN %s THEN COALESCE(terminal_at, now()) ELSE terminal_at END
                   WHERE run_id=%s""",
                (revision, terminal, run_id),
            )
            connection.execute(
                "UPDATE agent_commands SET response=%s WHERE owner_digest=%s AND idempotency_key=%s",
                (Jsonb(result), runs.owner_digest, key),
            )
        return result


def execute(connection, runs, command, payload, key=None, *, prepare=False):
    if command not in ("start", "status", "events", "clarify", "advance", "cancel"):
        raise RunError("Unknown run operation.")
    owner = runs.owner_digest
    mutation = command not in ("status", "events")
    if mutation and (not isinstance(key, str) or not 8 <= len(key) <= 80):
        raise RunError("A mutation requires an idempotency key of 8–80 characters.")
    admit(connection, owner, "request", MAX_REQUESTS_PER_HOUR, MAX_OWNER_REQUESTS_PER_HOUR)
    digest = sha256(json.dumps([command, payload], sort_keys=True).encode()).hexdigest()
    # The ledger is owner-scoped. The same lock orders operations and retries
    # across all of this owner's runs, including first-start reservations.
    locked = connection.execute(
        "SELECT pg_try_advisory_lock(hashtextextended(%s, %s)) AS acquired", (owner, COMMAND_LOCK),
    ).fetchone()["acquired"]
    if not locked:
        raise RunError("Run is busy; retry the command.")
    try:
        prune_expired(connection)
        if not mutation:
            record = registry_record(connection, payload["run_id"], owner)
            result = {**runs.status(payload["run_id"]), "revision": record["revision"]}
            if connection.execute(
                "SELECT 1 FROM agent_commands WHERE run_id=%s AND response IS NULL LIMIT 1", (record["run_id"],),
            ).fetchone():
                result["recovery"] = "replay_pending_command"
            return result

        old = connection.execute(
            """SELECT request_digest, response, run_id, checkpoint_before FROM agent_commands
               WHERE owner_digest=%s AND idempotency_key=%s""",
            (owner, key),
        ).fetchone()
        if old:
            if old["request_digest"] != digest:
                raise RunError("Idempotency key was used for a different request.")
            record = registry_record(connection, old["run_id"], owner)
            if old["response"] is not None and not prepare:
                runs.status(record["run_id"])
                return safe_command_replay(old["response"])
            before = old["checkpoint_before"]
        else:
            record, before = reserve(connection, runs, command, payload, key, digest, prepare=prepare)
        if prepare:
            return {"contract": "agent.prepare.v1", "runId": record["run_id"],
                    "progressPath": f"/api/runs/{record['run_id']}/progress"}
        return complete_command(connection, runs, command, payload, key, record, before)
    finally:
        connection.execute("SELECT pg_advisory_unlock(hashtextextended(%s, %s))", (owner, COMMAND_LOCK))


def read_progress(connection_string, owner_token, run_id, after):
    owner = sha256(owner_token.encode()).hexdigest()
    with psycopg.connect(connection_string, autocommit=True, row_factory=dict_row,
                         connect_timeout=5, options="-c statement_timeout=5000") as connection:
        admit(connection, owner, "progress", MAX_PROGRESS_PER_HOUR, MAX_OWNER_PROGRESS_PER_HOUR)
        with connection.transaction():
            connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            record = registry_record(connection, run_id, owner)
            graph = compile_workflow(PostgresSaver(connection))
            checkpoint = graph.get_state({"configurable": {"thread_id": run_id}})
            state = checkpoint.values
            events = []
            ready = False
            status = "prepared" if record["prepared_until"] else "running"
            if state:
                if state.get("owner_digest") != owner or not compatible_graph(state):
                    raise RunUnavailable("Run unavailable or expired.")
                if record["terminal_at"]:
                    status = state["status"]
                elif checkpoint.interrupts or COMPANY_ADVANCE_NODES.intersection(checkpoint.next):
                    pending = connection.execute(
                        "SELECT 1 FROM agent_commands WHERE run_id=%s AND response IS NULL LIMIT 1", (run_id,),
                    ).fetchone()
                    if not pending:
                        if checkpoint.interrupts:
                            status = "awaiting_clarification"
                        else:
                            ready = True
                events = visible_events(run_id, state, status == "awaiting_clarification")
                if not record["terminal_at"]:
                    events = [event for event in events if event["type"] not in {"run_finished", "run_cancelled"}]
            cursor = int(events[-1]["eventId"].rsplit(":", 1)[-1]) if events else 0
            return {
                "contract": "agent.progress.v1",
                "runId": run_id,
                "revision": record["revision"],
                "status": status,
                **({"readyToAdvance": True} if ready else {}),
                "events": [event for event in events if int(event["eventId"].rsplit(":", 1)[-1]) > after],
                "cursor": cursor,
            }
