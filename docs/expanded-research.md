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

## Company website research

The live demo supports company research without sign-in. On a self-hosted deployment, enable the expanded corpus, the configured Index and model integrations, and `AIREG_AGENT_ENABLE_COMPANY_ASSESSMENT=1`. Anonymous company research also requires public browser access and `AIREG_AGENT_ENABLE_PUBLIC_COMPANY_ASSESSMENT=1`.

Ask the Agent to assess a company and include its public HTTPS website. The reader follows the site’s robots policy and stays on the submitted host and its www variant. The model can prioritise links from a bounded list. The Agent validates link selections, reads up to eight HTML pages, and checks each selected excerpt against the pages it read. A reported location describes the company’s footprint. Confirm how AI is used in each market before drawing conclusions about its exposure.

Use the chat to confirm priority markets, AI activities, affected people and any decisions or human review. You can also ask for a conditional screen of named markets. The Agent searches one pinned Index release in the selected mode, with up to three Index reads for public runs and six for approved testers. Public model admission is network-scoped and shares the service quota. Official Index passages support the regulatory findings. The company website provides business context.

The chat shows the executive brief and the browser-generated PDF contains the dated citations, available quotations and coverage gaps. If the model budget is exhausted or the Agent cannot prepare a validated brief, the chat explains the stop and withholds the executive PDF. Run state can resume within the original browser session.

Open **See example research reports** on the [live Agent](https://airegresearchagent.vercel.app/) to read and download the prepared, hypothetical UK reports for Google and Tesco. The examples run locally without model or Index calls. Use `python -m unittest discover -s tests -p test_company_assessment.py -v` to exercise the website and graph contract with fixtures.
