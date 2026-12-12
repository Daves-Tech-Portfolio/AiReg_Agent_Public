"""Protected headless Agent operations."""
from contextlib import asynccontextmanager
from hashlib import sha256
from hmac import compare_digest
import logging
import os
import re
from time import monotonic
from typing import Literal

from fastapi import FastAPI, Header, HTTPException, Query, Response
from pydantic import BaseModel, ConfigDict, Field, model_validator
from psycopg import Error as DatabaseError

from .freshness import compare_published
from .expanded import (
    READING, expanded_enabled, expanded_scenario, research_parts,
    scope_issue, scope_view, unserved_markets, validate_scope,
)
from .index_http import IndexHttp
from .pending_review import CELEX_PATTERN, investigate_pending
from .planning import (
    INDEX_VERSION_PATTERN, MAX_QUESTION_BYTES, QUESTION_TEXT, ResearchGoal, RetrievalMode, UNSUPPORTED_TIMING_NOTICE,
    research_questions, scenario_scope, unsupported_article_113, validate_scenario_details,
)
from .workflow import needs_role
from .postgres import (
    EXECUTION_SECONDS, MAX_OWNER_REQUESTS_PER_HOUR, MAX_REQUESTS_PER_HOUR,
    RunLimited, TimedIndex, admit, execute, mutation_slot, postgres_runs, read_progress, request_cancel, scheduled_cleanup,
)
from .product import product_url
from .service import RunError, RunUnavailable
from .storage_config import database_url
from .smartrouter import SmartRouter
from .telemetry import configure, flush
from .web import install_web
from .public_access import public_context
from .company import company_enabled, public_company_enabled


@asynccontextmanager
async def lifespan(app):
    configure(os.environ)
    yield
    flush()


_logger = logging.getLogger(__name__)
app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)


class ScenarioRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    organisation_role: Literal["provider", "deployer", "unknown"] | None = None
    jurisdiction: str | None = Field(default=None, pattern=r"^(?:[A-Z]{2}|INTL)$")
    include_timing: bool = False
    facts: dict[str, str] | None = Field(default=None, max_length=5)
    question: str | None = Field(default=None, min_length=1, max_length=MAX_QUESTION_BYTES)
    as_of: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    index_version: str | None = Field(default=None, pattern=INDEX_VERSION_PATTERN)
    research_goals: list[ResearchGoal] | None = Field(default=None, max_length=3)
    retrieval_mode: RetrievalMode | None = None
    corpus: Literal["expanded"] | None = None
    jurisdictions: list[str] | None = Field(default=None, max_length=3)
    source_id: str | None = Field(default=None, max_length=100)
    authority: str | None = Field(default=None, max_length=40)
    product_url: str | None = Field(default=None, max_length=1000)
    company_assessment: Literal[True] | None = None
    company_url: str | None = Field(default=None, max_length=1000)

    @model_validator(mode="after")
    def validate_corpus_shape(self):
        if self.company_assessment:
            if (self.corpus != "expanded" or self.product_url is not None or self.source_id is not None
                    or self.authority is not None or self.question is None or self.as_of is None):
                raise ValueError("Company assessment requires a dated expanded scenario and a question.")
            if self.company_url is not None:
                product_url(self.company_url)
        elif self.company_url is not None:
            raise ValueError("Use company assessment mode for a company website.")
        if self.product_url is not None:
            product_url(self.product_url)
            if self.corpus != "expanded":
                raise ValueError("Product pages require expanded research.")
        if self.corpus is None and (
            self.jurisdiction is None or len(self.jurisdiction) != 2
            or any(value is not None for value in (self.jurisdictions, self.source_id, self.authority))
        ):
            raise ValueError("Legacy scenarios require a single jurisdiction.")
        return self


class ScenarioPreviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    scenario: ScenarioRequest


class StartRequest(ScenarioPreviewRequest):
    max_tool_calls: int = Field(default=2, ge=0, le=6)
    use_model: bool = False
    brief_mode: Literal["collaborative"] | None = None


class MutationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    revision: int = Field(ge=0)
    role: Literal["provider", "deployer", "unknown"] | None = None
    product_decision: Literal["confirm", "skip", "describe"] | None = None
    product_description: str | None = Field(default=None, max_length=240)
    company_review: dict | None = None


class PublishedSnapshot(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    version: str = Field(pattern=r"^[a-zA-Z0-9._-]{1,100}$")
    as_of: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")


class FreshnessRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    goal: Literal["literacy", "application", "role_scope"]
    before: PublishedSnapshot
    after: PublishedSnapshot

class PendingReviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    celex: str = Field(pattern=CELEX_PATTERN)


def authorize(authorization, env):
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(401, "Caller token required.")
    owner = authorization.removeprefix("Bearer ")
    if not 32 <= len(owner.encode()) <= 512 or not re.fullmatch(r"[!-~]+", owner):
        raise HTTPException(401, "Invalid caller token.")
    configured = env.get("AIREG_AGENT_AUTHORIZED_CALLERS")
    hosted_or_paid = env.get("VERCEL") == "1" or env.get("AIREG_AGENT_ENABLE_SMARTROUTER") == "1"
    if not configured:
        if hosted_or_paid:
            raise HTTPException(503, "Agent caller admission is not configured.")
        return owner
    digests = [value.strip() for value in configured.split(",")]
    if len(digests) > 100 or any(not re.fullmatch(r"[a-f0-9]{64}", value) for value in digests):
        raise HTTPException(503, "Agent caller admission is not configured.")
    digest = sha256(owner.encode()).hexdigest()
    if not any(compare_digest(digest, allowed) for allowed in digests):
        raise HTTPException(403, "Caller is not authorised.")
    return owner


def browser_authorize(authorization, env):
    identity = public_context.get()
    return identity.owner_token if identity is not None else authorize(authorization, env)


def invoke(command, payload, authorization, key=None, *, prepare=False):
    if os.getenv("AIREG_AGENT_API_ENABLED") != "1":
        raise HTTPException(503, "Agent API is disabled.")
    deadline = monotonic() + EXECUTION_SECONDS
    owner = browser_authorize(authorization, os.environ)
    if public_context.get() is not None and command == "start":
        payload["max_tool_calls"] = min(payload.get("max_tool_calls", 2), 3)
        payload["brief_mode"] = "collaborative"
        payload["planning_mode"] = "deterministic"
        if payload["scenario"].get("company_assessment"):
            payload["use_model"] = True
    try:
        connection = database_url(os.environ)
    except ValueError:
        raise HTTPException(503, "Agent storage configuration invalid.") from None
    if not connection:
        raise HTTPException(503, "Agent storage unavailable.")
    stage = "configure_adapters"
    try:
        index = None
        if os.getenv("AIREG_AGENT_ENABLE_INDEX") == "1":
            index = IndexHttp(os.environ["AIREG_AGENT_INDEX_ORIGIN"],
                              os.getenv("AIREG_AGENT_INDEX_BYPASS_SECRET", ""),
                              retrieval_mode=os.getenv("AIREG_AGENT_INDEX_RETRIEVAL_MODE", "hybrid"),
                              search_token=os.getenv("AIREG_AGENT_INDEX_SEARCH_TOKEN"),
                              allow_expanded=expanded_enabled())
        model = None
        use_model = payload.pop("use_model", False)
        collaborative = payload.pop("brief_mode", None) == "collaborative"
        if collaborative:
            payload["synthesis_mode"] = "collaborative_model" if use_model else "collaborative"
        if use_model and not collaborative:
            if os.getenv("AIREG_AGENT_ENABLE_SMARTROUTER") != "1" or not os.getenv("AIREG_AGENT_SMARTROUTER_API_KEY"):
                raise RunError("Model execution is disabled.")
            model = SmartRouter(os.environ["AIREG_AGENT_SMARTROUTER_API_KEY"])
            payload["planning_mode"] = "smartrouter"
            payload["synthesis_mode"] = "smartrouter_index" if index else "smartrouter_fixture"
        if model is None and os.getenv("AIREG_AGENT_ENABLE_SMARTROUTER") == "1" and os.getenv("AIREG_AGENT_SMARTROUTER_API_KEY"):
            model = SmartRouter(os.environ["AIREG_AGENT_SMARTROUTER_API_KEY"])
        stage = "open_storage"
        with postgres_runs(connection, owner, index=index, model=model, deadline=deadline) as (database, runs):
            stage = "execute_run_command"
            if prepare:
                return execute(database, runs, command, payload, key, prepare=True)
            return execute(database, runs, command, payload, key)
    except RunLimited as error:
        raise HTTPException(429, str(error), headers=error.response_headers()) from None
    except RunUnavailable as error:
        raise HTTPException(409, str(error), headers={"X-Agent-Run-Unavailable": "1"}) from None
    except RunError as error:
        raise HTTPException(409, str(error)) from None
    except (ValueError, KeyError, TypeError):
        raise HTTPException(400, "Invalid Agent request.") from None
    except Exception as error:
        category = "internal_error"
        sqlstate = "unavailable"
        if isinstance(error, DatabaseError):
            category = "database_error"
            if re.fullmatch(r"[A-Z0-9]{5}", error.sqlstate or ""):
                sqlstate = error.sqlstate
        _logger.error("Agent operation failed stage=%s category=%s sqlstate=%s", stage, category, sqlstate)
        raise HTTPException(503, "Agent operation unavailable.") from None
    finally:
        flush()


@app.get("/api/health")
def health():
    return {"status": "ok", "service": "aireg-agent", "release": os.getenv("VERCEL_GIT_COMMIT_SHA") or "local"}


@app.get("/api/session-cleanup", include_in_schema=False)
def session_cleanup(response: Response, authorization: str | None = Header(default=None)):
    response.headers["Cache-Control"] = "no-store"
    secret = os.getenv("CRON_SECRET", "")
    if len(secret) < 32 or authorization is None or not compare_digest(
        authorization.encode(), f"Bearer {secret}".encode()
    ):
        raise HTTPException(401, "Scheduled cleanup requires authentication.")
    try:
        connection = database_url(os.environ)
        if connection:
            return {"expiredRunsDeleted": scheduled_cleanup(connection)}
    except DatabaseError as error:
        state = error.sqlstate or "unavailable"
        _logger.error("Agent session cleanup failed category=%s sqlstate=%s", type(error).__name__, state)
    except ValueError:
        _logger.error("Agent session cleanup storage configuration invalid.")
    raise HTTPException(503, "Agent session cleanup unavailable.")


def scenario_payload(body):
    optional_fields = ("facts", "research_goals", "question", "as_of", "index_version", "retrieval_mode",
                       "jurisdiction", "corpus", "jurisdictions", "source_id", "authority", "product_url",
                       "company_assessment", "company_url")
    payload = body.model_dump(exclude=set(optional_fields))
    for optional in optional_fields:
        if (value := getattr(body, optional)) is not None:
            payload[optional] = value
    return payload


def company_access_allowed():
    return public_company_enabled() if public_context.get() is not None else company_enabled()


def apply_company_access_policy(scenario):
    if not scenario.get("company_assessment"):
        return
    if not company_access_allowed():
        raise HTTPException(403, "Company assessment is available to approved testers.")


def start_payload(body):
    payload = body.model_dump(exclude={"scenario", "brief_mode"})
    if body.brief_mode is not None:
        payload["brief_mode"] = body.brief_mode
    scenario = scenario_payload(body.scenario)
    apply_company_access_policy(scenario)
    if expanded_scenario(scenario):
        if not expanded_enabled():
            raise HTTPException(503, "Expanded research is unavailable.")
        try:
            validate_scenario_details(scenario)
            validate_scope(scenario)
        except ValueError:
            raise HTTPException(422, "Invalid expanded research scope.") from None
        if not scenario.get("company_assessment") and (issue := scope_issue(scenario)):
            raise HTTPException(422, READING[issue])
    payload["scenario"] = scenario
    payload["evidence_source"] = "index" if os.getenv("AIREG_AGENT_ENABLE_INDEX") == "1" else "fixtures"
    return payload


@app.post("/api/runs/preview")
def preview_run(body: ScenarioPreviewRequest, response: Response, authorization: str | None = Header(default=None)):
    response.headers["Cache-Control"] = "private, no-store"
    if os.getenv("AIREG_AGENT_API_ENABLED") != "1":
        raise HTTPException(503, "Agent API is disabled.")
    browser_authorize(authorization, os.environ)
    scenario = scenario_payload(body.scenario)
    apply_company_access_policy(scenario)
    try:
        validate_scenario_details(scenario)
    except ValueError:
        raise HTTPException(422, "Invalid scenario details.") from None
    if expanded_scenario(scenario):
        if not expanded_enabled():
            raise HTTPException(503, "Expanded research is unavailable.")
        try:
            validate_scope(scenario)
        except ValueError:
            raise HTTPException(422, "Invalid expanded research scope.") from None
        scope = scope_view(scenario)
        scope.pop("question")
        if scope["retrievalMode"] is None:
            scope["retrievalMode"] = os.getenv("AIREG_AGENT_INDEX_RETRIEVAL_MODE", "hybrid")
        issue = None if scenario.get("company_assessment") else scope_issue(scenario)
        warnings = [{"code": "historical_evidence_only",
                     "message": "These links show dated versions of the rules. Check which version applies to you."}]
        if unserved := unserved_markets(scenario):
            warnings.append({"code": "unsupported_jurisdiction",
                             "message": "The catalogue does not cover " + ", ".join(unserved) + "."})
        return {
            "contract": "agent.scope_preview.v1",
            "status": ("unsupported" if issue in ("current_law_unverified", "unsupported_jurisdiction") else
                       "clarification_required" if issue else "ready"),
            "scope": scope, "organisationRole": scenario["organisation_role"],
            "roleClarificationNeeded": False,
            "goals": [] if issue or scenario.get("company_assessment") else research_parts(scenario),
            "warnings": [{"code": issue, "message": READING[issue]}] if issue else warnings,
            "evidenceChecked": False,
        }
    out_of_scope = scenario["jurisdiction"] != "EU"
    goals = [] if out_of_scope else research_questions(scenario)
    warnings = []
    if out_of_scope:
        warnings.append({"code": "out_of_scope", "message": "This Agent researches selected EU AI Act provisions."})
    else:
        if unsupported_article_113(scenario.get("question", "")):
            warnings.append({"code": "unsupported_article_113_scope", "message": UNSUPPORTED_TIMING_NOTICE})
        if not goals and not warnings:
            warnings.append({"code": "unsupported_question", "message": "No supported research goal matches this question."})
        if "role_scope" in goals:
            warnings.append({"code": "role_sources_not_checked",
                             "message": "The provider and deployer definitions must both be available in the selected Index edition."})
    scope = scenario_scope(scenario, None)
    scope.pop("question")
    if os.getenv("AIREG_AGENT_ENABLE_INDEX") == "1" and "retrievalMode" not in scope:
        scope["retrievalMode"] = os.getenv("AIREG_AGENT_INDEX_RETRIEVAL_MODE", "hybrid")
    return {
        "contract": "agent.scope_preview.v1",
        "status": "ready" if goals else "unsupported",
        "scope": scope,
        "organisationRole": scenario["organisation_role"],
        "roleClarificationNeeded": bool(goals and scenario["organisation_role"] is None and needs_role(scenario, goals)),
        "goals": [{"id": goal, "question": QUESTION_TEXT[goal]} for goal in goals],
        "warnings": warnings,
        "evidenceChecked": False,
    }


@app.post("/api/runs/prepare", status_code=202)
def prepare_run(body: StartRequest, response: Response, authorization: str | None = Header(default=None),
                idempotency_key: str | None = Header(default=None)):
    response.headers["Cache-Control"] = "private, no-store"
    return invoke("start", start_payload(body), authorization, idempotency_key, prepare=True)


@app.post("/api/runs")
def start(body: StartRequest, authorization: str | None = Header(default=None),
          idempotency_key: str | None = Header(default=None)):
    return invoke("start", start_payload(body), authorization, idempotency_key)


@app.get("/api/runs/{run_id}/progress")
def run_progress(run_id: str, response: Response, after: int = Query(default=0, ge=0, le=200),
                 authorization: str | None = Header(default=None)):
    response.headers["Cache-Control"] = "private, no-store"
    if os.getenv("AIREG_AGENT_API_ENABLED") != "1":
        raise HTTPException(503, "Agent API is disabled.")
    owner = browser_authorize(authorization, os.environ)
    if not re.fullmatch(r"[a-f0-9]{32}", run_id):
        raise HTTPException(404, "Run unavailable.")
    try:
        database = database_url(os.environ)
        if not database:
            raise HTTPException(503, "Agent storage unavailable.")
        return read_progress(database, owner, run_id, after)
    except RunLimited as error:
        raise HTTPException(429, str(error), headers=error.response_headers()) from None
    except RunUnavailable as error:
        raise HTTPException(409, str(error), headers={"X-Agent-Run-Unavailable": "1"}) from None
    except RunError as error:
        raise HTTPException(409, str(error)) from None
    except (DatabaseError, ValueError):
        raise HTTPException(503, "Agent progress unavailable.") from None


@app.get("/api/runs/{run_id}")
def status(run_id: str, response: Response, authorization: str | None = Header(default=None)):
    response.headers["Cache-Control"] = "private, no-store"
    return invoke("status", {"run_id": run_id}, authorization)


@app.get("/api/runs/{run_id}/events")
def events(run_id: str, response: Response, authorization: str | None = Header(default=None)):
    response.headers["Cache-Control"] = "private, no-store"
    result = invoke("events", {"run_id": run_id}, authorization)
    return {"runId": run_id, "revision": result["revision"], "events": result["events"],
            "eventStream": result["eventStream"]}


class CancelRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    revision: int = Field(ge=0)


@app.post("/api/runs/{run_id}/cancel-request", status_code=202)
def cancel_request(run_id: str, body: CancelRequest, authorization: str | None = Header(default=None),
                   idempotency_key: str | None = Header(default=None)):
    if os.getenv("AIREG_AGENT_API_ENABLED") != "1":
        raise HTTPException(503, "Agent API is disabled.")
    owner = browser_authorize(authorization, os.environ)
    if not re.fullmatch(r"[a-f0-9]{32}", run_id):
        raise HTTPException(404, "Run unavailable.")
    try:
        database = database_url(os.environ)
        if not database:
            raise HTTPException(503, "Agent storage unavailable.")
        return request_cancel(database, owner, run_id, body.revision, idempotency_key)
    except RunLimited as error:
        raise HTTPException(429, str(error), headers=error.response_headers()) from None
    except RunUnavailable as error:
        raise HTTPException(409, str(error), headers={"X-Agent-Run-Unavailable": "1"}) from None
    except RunError as error:
        raise HTTPException(409, str(error)) from None
    except (DatabaseError, ValueError):
        raise HTTPException(503, "Agent cancellation unavailable.") from None


@app.post("/api/runs/{run_id}/{action}")
def mutate(run_id: str, action: str, body: MutationRequest,
           authorization: str | None = Header(default=None),
           idempotency_key: str | None = Header(default=None)):
    if action not in ("clarify", "advance", "cancel"):
        raise HTTPException(404, "Unknown operation.")
    payload = {"revision": body.revision, "role": body.role, "run_id": run_id}
    if body.company_review is not None:
        if (action != "clarify" or not company_access_allowed()
                or any(value is not None for value in (body.role, body.product_decision, body.product_description))):
            raise HTTPException(422, "Invalid company scope confirmation.")
        payload["role"] = body.company_review
    elif body.product_decision is not None:
        if action != "clarify" or body.role is not None:
            raise HTTPException(422, "Invalid product confirmation.")
        payload["role"] = {"decision": body.product_decision, "description": body.product_description}
    elif body.product_description is not None:
        raise HTTPException(422, "Choose how to continue with the product details.")
    return invoke(action, payload, authorization, idempotency_key)


def run_freshness(authorization, flag, allowlist, callback):
    if (os.getenv("AIREG_AGENT_API_ENABLED") != "1"
            or os.getenv("AIREG_AGENT_ENABLE_INDEX") != "1"
            or os.getenv(flag) != "1"):
        raise HTTPException(503, "Agent freshness investigations are disabled.")
    owner = authorize(authorization, os.environ)
    reviewers = os.getenv(allowlist)
    if not reviewers:
        raise HTTPException(503, "Freshness caller admission is not configured.")
    authorize(authorization, {"AIREG_AGENT_AUTHORIZED_CALLERS": reviewers})
    deadline = monotonic() + EXECUTION_SECONDS
    try:
        database = database_url(os.environ)
        if not database:
            raise HTTPException(503, "Agent storage unavailable.")
        index = IndexHttp(os.environ["AIREG_AGENT_INDEX_ORIGIN"],
                          os.environ["AIREG_AGENT_INDEX_BYPASS_SECRET"])
        with postgres_runs(database, owner, deadline=deadline) as (connection, runs):
            admit(connection, runs.owner_digest, "request", MAX_REQUESTS_PER_HOUR, MAX_OWNER_REQUESTS_PER_HOUR)
            with mutation_slot(connection):
                return callback(index, deadline)
    except HTTPException:
        raise
    except RunLimited as error:
        raise HTTPException(429, str(error), headers=error.response_headers()) from None
    except Exception:
        raise HTTPException(503, "Agent freshness investigation unavailable.") from None
    finally:
        flush()


@app.post("/api/freshness-investigations")
def freshness_investigation(body: FreshnessRequest, authorization: str | None = Header(default=None)):
    def run(index, deadline):
        try:
            return compare_published(TimedIndex(index, deadline), body.goal,
                                     body.before.model_dump(), body.after.model_dump())
        except ValueError:
            raise HTTPException(400, "Invalid freshness comparison.") from None

    return run_freshness(authorization, "AIREG_AGENT_ENABLE_FRESHNESS", "AIREG_AGENT_FRESHNESS_CALLERS", run)


@app.post("/api/freshness-investigations/pending")
def pending_freshness_investigation(body: PendingReviewRequest, authorization: str | None = Header(default=None)):
    def run(index, deadline):
        return investigate_pending(index, os.environ["AIREG_AGENT_INDEX_REVIEW_READ_SECRET"],
                                   body.celex, deadline)

    return run_freshness(authorization, "AIREG_AGENT_ENABLE_PENDING_REVIEW",
                         "AIREG_AGENT_PENDING_REVIEW_CALLERS", run)


install_web(app)
