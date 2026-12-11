# Expanded historical research

The optional expanded route searches the Index release selected by its audited active pointer. The Agent groups results by jurisdiction and keeps named instruments, source authority, captured edition, official URL and provenance visible. Present-day legal status and territorial applicability require separate verification.

## Configure a protected qualification deployment

Keep the legacy scenario path as the default until expanded corpus and Agent qualification pass. In a protected environment, set `AIREG_AGENT_ENABLE_EXPANDED_CORPUS=1` alongside the existing Index flag and scoped service token. The Agent can only access the expanded contract over an authenticated private JSON POST. Keep the normal tester, model, storage and service limits in place.

## Scope and run

1. Send `{"scenario":{"corpus":"expanded","question":"...","as_of":"YYYY-MM-DD","jurisdictions":["EU","US"],"retrieval_mode":"hybrid"}}` to `POST /api/runs/preview`. Choose up to three jurisdictions. When omitted, explicit market or recognised instrument cues can supply the scope. To narrow to one publication or authority, add `source_id` or `authority`. The preview uses no evidence or model calls.
2. Provide a missing market or historical date before starting. A request for the currently binding or latest consolidated law stops with an explicit coverage limitation even if a historical date is also supplied.
3. Confirm the scenario and use the normal `/api/runs/prepare`, start and progress contract. Choose Hybrid for private semantic query embedding or Lexical for keyword-only search. Clearly independent obligations receive separate queries, including when joined by a conjunction. Each query retains the wording of its clause and any clearly shared qualifier. Ambiguous requests keep the original question. Each part makes at most one Index read within the existing run budget, using the same release and generation. Drift or malformed provenance stops the run and clears its findings.
4. Inspect the captured reading leads and their limits. Missing instruments, requested parent provisions and unsearched parts each remain visible in the partial brief. A newly named instrument requires a matching official source title before its passages enter the brief. When requested and admitted, the model produces at most one bounded commentary response. The Agent checks each uniquely identified part against its own accepted evidence and labels any part that uses server-written guidance. An unsafe response envelope or ambiguous part attribution discards all model commentary.
5. Follow official links and any attached reuse notices. The public brief keeps Indian excerpts link-only unless the cited passage has accompanying, accepted research commentary.

The `agent.scope_preview.v1` goals and `agent.run.v1` research questions identify each part and its market. A market with one part keeps its market ID. Multiple parts in one market use IDs such as `EU:1` and `EU:2`. A successful lookup records the actual retrieval mode, and precise source lookups can record `requestedLocators` and `missingLocators`. The Index reports actual parent provisions when only the parent is indexed. Navigation sources carry provenance and exact quotes where reuse terms allow. Existing EU Act scenarios and earlier expanded checkpoints remain readable.
