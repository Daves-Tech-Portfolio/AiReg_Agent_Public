# Agent operations reference

[Agent overview and quick start](../README.md) · [Architecture and decisions](architecture.md)

- [Local workflow examples](#local-workflow-examples)
- [Optional SmartRouter synthesis experiment](#optional-smartrouter-synthesis-experiment)
- [Optional direct Index evidence](#optional-direct-index-evidence)
- [Protected HTTP backend](#protected-http-backend)
- [Operator freshness investigations](#operator-freshness-investigations)
- [Cancelling a run](#cancelling-a-run)
- [Live progress and reconnect](#live-progress-and-reconnect)
- [Guided scenario input and briefs](#guided-scenario-input-and-briefs)
- [Collaborative regulatory briefs](#collaborative-regulatory-briefs)
- [Hosted session cleanup](#hosted-session-cleanup)
- [Tester browser access](#tester-browser-access)

## Local workflow examples

Use the `run_id` from the [local quick start](../README.md#run-locally). Reuse the
same owner token and checkpoint path across invocations. Choose the command for
the current run state.

```sh
uv run --locked python -m aireg_agent status "$run_id"
uv run --locked python -m aireg_agent clarify "$run_id" provider
uv run --locked python -m aireg_agent cancel "$run_id"
uv run --locked python -m aireg_agent advance "$run_id"
```

Cancel a paused run instead of clarifying it. If an execution stopped after
checkpointing and is neither paused nor terminal, `advance` reopens the graph
at its next node. Use `--db` before the subcommand to select a different
checkpoint file. The default is `.agent-state/checkpoints.sqlite`. Keep the
directory private and delete old state as part of local environment cleanup.
Run access expires after 24 hours.

A role may be `provider`, `deployer` or `unknown`. Role-sensitive research pauses
before retrieval if the role was omitted. An explicit unknown stays visible in the
brief. The optional timing question adds a second lookup. Try the bounded and denied
paths with these fixture controls.

```sh
uv run --locked python -m aireg_agent start --role provider --timing --max-tool-calls 1
uv run --locked python -m aireg_agent start --role deployer --fixture-access denied
```

## Optional SmartRouter synthesis experiment

The CLI defaults to the credential-free fixture workflow. A local
operator can opt into one paid SmartRouter request over synthetic evidence by
setting `AIREG_AGENT_ENABLE_SMARTROUTER=1` and supplying a scoped
`AIREG_AGENT_SMARTROUTER_API_KEY` in the shell environment, then selecting
`start --role provider --synthesis smartrouter_fixture`. A paused run retains
its synthesis setting across clarification and resume.

This path uses the pinned `gpt-4.1-mini` model with fallback disabled, a
12-second request timeout, and at most 400 output tokens. Admission is
persisted before the request, so restarting a run after an ambiguous failure
cannot trigger another charge. The adapter accepts only verbatim statements
from the versioned fixture evidence for the corresponding question. A rejected
response returns an explicit partial brief with the available fixture evidence.
No API key or raw model response is included in the run state or output.

## Optional direct Index evidence

The owned Index search is a direct, read-only HTTP integration. Set
`AIREG_AGENT_ENABLE_INDEX=1` and `AIREG_AGENT_INDEX_ORIGIN` to the trusted
Index deployment origin. Supply `AIREG_AGENT_INDEX_BYPASS_SECRET` for
deployment-protected Index origins and legacy GET retrieval. Select
`start --role provider --timing --evidence-source index`. Keep those settings
available when reopening a pending run. The adapter defaults to hybrid
retrieval. Set `AIREG_AGENT_INDEX_RETRIEVAL_MODE=lexical` to default new
runs to keyword search. The tester UI also offers a per-run Search mode
selection. A hybrid request can receive a labelled lexical fallback when
its embedding or compatible vectors are unavailable. Admission failures
stay failures. The selected mode is saved across clarification and resume.
Configure `AIREG_AGENT_INDEX_SEARCH_TOKEN` with the dedicated server-side
Index search credential to use authenticated JSON POST retrieval. Hybrid
requests then embed the submitted question and use the reviewed research
query for lexical ranking. The prompt stays in the request body. The
browser also requires configured SmartRouter access. Agent commentary
receives the prompt and accepted source passages as data, and the app
builds citation links from Index metadata.

The adapter pins later reads to the first retrieved release. It accepts
citations only on recognised official publisher origins, rejects redirects,
and stops on denial or release drift. This path assembles original citations
deterministically and does not send the live evidence to a model.

Identity MCP governs external systems. The Agent does not call unrelated tools
from the staging catalog, and a direct owned Index read is never a fallback
for an external tool denial. For private traces, optionally configure
`AIREG_AGENT_OTEL_ENDPOINT` and `AIREG_AGENT_OTEL_INGEST_TOKEN` for the
allowlisted WrangleAI collector.

## Protected HTTP backend

Run migrations explicitly with `aireg_agent.postgres.migrate(connection_string)`
against a separate Agent PostgreSQL database. Set `AIREG_AGENT_DATABASE_URL`
and `AIREG_AGENT_API_ENABLED=1` for a protected deployment. For local HTTP
tests, use a disposable database and run `uv run --locked uvicorn app:app`.

Call `POST /api/runs/preview` with the same `scenario` object used for a
start to inspect the interpreted research goals, role, requested edition and
coverage warnings before confirming a run. Use the existing caller bearer
token. Preview returns `agent.scope_preview.v1` and makes no run reservation,
Index read or model call. A ready preview only means the task can be routed.
Evidence is checked during the run. Confirm by submitting the same scenario
and its selected goal IDs to the existing start API. An explicitly unsupported
Article 113 clause stays outside the timing task even when timing is enabled.
A role comparison requires both Article 3(3) and Article 3(4).

A protected bearer caller token must have 32–512 bytes. Every run mutation requires
an `Idempotency-Key`. Start with `POST /api/runs` and a scenario object.
Read with `GET /api/runs/{runId}` or its `/events` child. Send the returned
revision with `POST /api/runs/{runId}/clarify`, `/advance` or `/cancel`.
A different caller cannot read or change the checkpoint. Duplicate requests
return their recorded response while the run is current. To recover an
interrupted command, replay the original operation with the original
idempotency key. A start reservation fixes its run ID before execution.
Recovery resumes from the existing checkpoint. Expired briefs are excluded
from replay, and request-time cleanup prunes their checkpoints and results. See [data retention](data-retention.md) for the browser session lifetime and the distinction between expiry and physical deletion.

Set `AIREG_AGENT_AUTHORIZED_CALLERS` to a comma-separated list of lowercase
SHA-256 digests of secure caller Bearer tokens. Hosted and paid API modes
require this server-side list. Hand tokens to approved operators through the
usual credential channel. The local fixture API can run without the list.

Postgres enforces hourly caps across all instances. The defaults are 600
requests, 100 starts, and 40 paid model calls globally, and 60 requests, 12
starts, and 6 paid model calls per caller. Up to 40 nonterminal runs may be
reserved globally and 3 per caller. At most 4 mutations can execute
concurrently. Exact replays use the request quota, and replaying a model
attempt does not charge again. Limit responses are HTTP 429 with
`Retry-After`. Operators can review the constants in `aireg_agent/postgres.py`
and deploy an explicit budget revision when needed. External calls are
admitted only when enough of the 45-second command window remains for their
timeouts and checkpointing.

The Vercel project is `airegresearchagent`. Its protected Preview keeps the
bearer contract. Production browser research uses a separate tester gate and
per-caller sessions. Requalify hosted recovery, isolation and budgets before
enabling new live capabilities.

Use the direct database endpoint for session advisory locks. Production
requires `AIREG_AGENT_RUNTIME_ENDPOINT`, a credential-free PostgreSQL URL
of the form `postgresql://direct-host/database`, and
`AIREG_AGENT_RUNTIME_PASSWORD` for the scoped
`aireg_agent_production_runtime` account. Provision the account and migrate
through the direct operator connection before enabling runs. Keep the owner
binding out of the production Agent project.

Preview accepts the Neon integration binding
`AGENT_STORAGE_DATABASE_URL_UNPOOLED` when `AIREG_AGENT_DATABASE_URL` is absent
and uses a separate scoped `aireg_agent_runtime` account.
Provision the role and apply the migrations before enabling protected runs.
Requests do not create tables.

### Operator freshness investigations

The protected `POST /api/freshness-investigations/pending` endpoint accepts one
CELEX ID, for example `{"celex":"32026R1744"}`. It reads the corresponding
pending Index review packet and reports its official provenance, available
before-and-after excerpts, unresolved uncertainty and a suggested review action.
A discovery lead without staged evidence returns a partial result.

Enable the endpoint with `AIREG_AGENT_ENABLE_PENDING_REVIEW=1` alongside the
Agent API and Index flags. Set `AIREG_AGENT_PENDING_REVIEW_CALLERS` to a
comma-separated list of SHA-256 caller token digests. Those callers also need
normal Agent API admission. Bind `AIREG_AGENT_INDEX_REVIEW_READ_SECRET` to the
Index's dedicated review-read credential. The request uses the configured
protected Index origin and is subject to the Agent's durable request and
concurrency limits. Review and publication remain operator actions in the Index.

### Source freshness in research runs

Index-backed runs use the Index's freshness verdict for the requested date. A
pending update, stale or unavailable freshness metadata, or a reviewed scope
withdrawal produces a partial result. A historical scenario can set
`facts.deployment_date`; the upstream response must confirm that exact date.
The brief identifies its limited coverage and links each finding to its source
edition. Live model planning starts only after a usable Index response.

### Cancelling a run

Cancel a paused run with `POST /api/runs/{runId}/cancel`. For an active command
on a known run, send `POST /api/runs/{runId}/cancel-request` with the current
revision and an idempotency key. A `202` response records the request. The active
command reaches a cancelled terminal state at the next safe graph boundary.
An already-started upstream call may finish. Read the command result or run
status to confirm the terminal state. The synchronous start response supplies
the initial run ID.

Preview provisioning applies migration `003_agent_cancel_requests.sql` before
serving requests. Hosted functions require the scoped runtime database binding.

### Live progress and reconnect

1. Send the start body and an idempotency key to `POST /api/runs/prepare`.
   The response contains the stable run ID and its progress path. A reservation
   that has not started expires after two minutes and never calls tools or models.
2. Send the same body and key to the existing `POST /api/runs` endpoint to
   drive execution. While it runs, poll the returned progress path with the same
   caller token. Start with `after=0`, then pass the last returned `cursor`.
   Events are caller-safe and ordered by their stable IDs.
3. Reconnect by polling with the saved cursor. If the driving request has lost
   its response, retry the same body and key. The server replays a completed
   result or resumes its durable checkpoints. It will reject a concurrent
   driver as busy. An interrupted read-only tool call can be repeated before
   its checkpoint. Durably admitted model phases are never reissued.
4. Retrieve the full brief from the completed start response or run status.
   Use the active cancellation request for a known run after execution starts.

Progress responses are private and uncached. Poll around once per second and
honour the server's `Retry-After` header. Preview provisioning applies
`004_agent_run_preparation.sql`.

### Guided scenario input and briefs

The run start and prepare APIs accept optional `scenario.question`,
`scenario.as_of`, `scenario.index_version`, and the optional fact names
`affected_people` and `operation_location`. For example:

```json
{
  "scenario": {
    "jurisdiction": "EU",
    "question": "What does Article 4 require for AI literacy?",
    "as_of": "2025-02-02",
    "facts": {
      "system_purpose": "Assist customer support staff",
      "affected_people": "Support staff and customers",
      "operation_location": "Ireland"
    }
  }
}
```

The Agent maps the question to a bounded set of supported research goals. It
passes the requested date and release to the Index and sends canonical goal
queries. The question and free-form fact values remain with the owner's run.
Explicit research goals take priority when supplied. An explicit as-of date
takes priority over the reported deployment date for edition selection. Other
questions return a partial result if they do not match a supported goal.

Guided runs include scope, role uncertainty, each finding's provision, edition
and source link, and user-specific follow-up checks. The reported operating
location remains a fact to verify. It does not establish territorial scope.

A completed guided run may include `brief.answerLead` when one Index finding
fits intact. Its wording and source references come from that finding, with
the same date and qualifications. Longer or partial findings stay in the brief.

### Collaborative regulatory briefs

Send `"brief_mode": "collaborative"` on both prepare and start to opt in.
The run adds `brief.navigation` (`agent.navigation.v1`) to completed
and partial results. Findings include source quotations, an explanation
of relevance, and a next check. Gaps identify what to verify, with official
reading leads kept separate from the evidence used in the brief.

With `"use_model": true`, the collaborative path uses at most one
admitted SmartRouter call for scenario commentary. Planning is deterministic.
The server validates references and attaches the existing Index quotations and
citations. Disabled or failed model execution uses server-written commentary
and preserves the research outcome. `promptVersion` identifies a successful
model commentary version. Omitting `brief_mode` keeps the existing response behavior.

## Hosted session cleanup

See [data retention](data-retention.md) for the one-hour hosted session policy and cleanup lifecycle. The portfolio code includes the authenticated cleanup endpoint. The live deployment schedules it every 15 minutes. Scheduling a separate deployment requires a server-only cron secret and a schedule.

## Tester browser access

The production UI serves labelled replays without database or model configuration.
Interactive questions use the Agent API after tester sign-in. Public replays are projections of the historical and
mixed-coverage qualification fixtures. They contain official EUR-Lex links. Operational
run identifiers, traces and credentials stay private.

Production run routes are closed when the live browser flag is off. When enabled,
they require a tester session tied to an individual caller. The browser stays on
same-origin routes. Freshness investigation is an operator feature of protected Preview.

After protected qualification passes, set these server-side Vercel values to enable the
browser flow. Use environment-specific values and give each tester their demo pass via a
private credential channel.

| Binding | Value |
| --- | --- |
| `AIREG_AGENT_WEB_LIVE_ENABLED` | Set to `1` to enable tester sessions. Remove it to pause live browser research. |
| `AIREG_AGENT_WEB_ORIGIN` | Exact HTTPS application origin, with no path or trailing slash. |
| `AIREG_AGENT_WEB_SESSION_SECRET` | At least 32 bytes of random secret material for signing one-hour sessions. |
| `AIREG_AGENT_WEB_TESTERS` | Secret JSON mapping tester aliases to objects containing `pass_sha256` (SHA-256 of a random, at least 32-character demo pass) and a separate random `caller_token`. |
| `AIREG_AGENT_AUTHORIZED_CALLERS` | Existing allowlist also includes the SHA-256 of each tester's caller token. Each tester has a unique underlying caller. |

The existing API, isolated Agent database, Index and model bindings govern live
execution. Keep these qualified independently before enabling tester work. An invalid or
incomplete demo configuration fails closed.
