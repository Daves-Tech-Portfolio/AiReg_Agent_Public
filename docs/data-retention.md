# Agent data retention

This note describes the live browser demo and its Agent-side retention controls. The live deployment configures the scheduler and its secret.

## What the Agent keeps

The Agent stores the submitted scenario, clarification answers, research checkpoints and results in PostgreSQL so a run can resume after clarification or recover after an interrupted request. The server checks run ownership before returning saved research.

The browser uses a signed session cookie that expires after one hour. Closing the browser does not delete saved research. Live runs expire no later than one hour from reservation and expire sooner if the signed browser cookie does.

## What expiry means

An expired run is unavailable through the Agent API. A cleanup job runs every 15 minutes, including when the demo has no visitors. It removes expired checkpoints and model-attempt records and clears saved command responses. Cleanup is batched and retries runs with an active database lock on a later sweep.

The application temporarily keeps command identifiers and request hashes to handle retries. The cleanup routine removes these records when their run is gone and they reach one hour of age. It prunes old hourly rate-limit counters and keeps an aggregate daily counter for the usage limit. These are application cleanup rules. Hosting backups and logs, telemetry storage, and downstream service retention have separate lifecycles. This note assigns no retention period to those systems.

## PDF downloads

The browser builds the PDF from the displayed brief and saves it to your device when you download it. The Agent does not upload or store a copy of the PDF. Closing the browser or expiring the run does not remove a downloaded file. The underlying server-side brief follows the run lifecycle above.

[Portfolio storage snapshot](../aireg_agent/postgres.py) · [Browser session](../aireg_agent/web.py) · [PDF export](../aireg_agent/web/brief-pdf.js)
