# Agent data retention

This note describes the application’s handling of live research in the browser demo.

## What the Agent keeps

The Agent stores the submitted scenario, clarification answers, research checkpoints and results in PostgreSQL so a run can resume after clarification or recover after an interrupted request. The server checks run ownership before returning saved research.

The browser uses a signed session cookie that expires after one hour. Closing the browser does not delete saved research. The cookie lifetime controls browser access. The database separately expires an activated run after 24 hours, including access to cached responses for that run.

## What expiry means

An expired run is unavailable through the Agent API. Later Agent requests clean up eligible runs in batches, removing their checkpoints and model-attempt records and clearing saved command responses. Quiet periods or active locks can delay physical deletion past the 24-hour run expiry.

The application temporarily keeps command identifiers and request hashes to handle retries. The cleanup routine removes these records once they are older than 48 hours and their run is gone. It also prunes old rate-limit counters. These are application cleanup rules. Hosting backups and logs, telemetry storage, and downstream service retention have separate lifecycles. This note assigns no retention period to those systems.

## PDF downloads

The browser builds the PDF from the displayed brief and saves it to your device when you download it. The Agent does not upload or store a copy of the PDF. Closing the browser or expiring the run does not remove a downloaded file. The underlying server-side brief follows the run lifecycle above.

[Run storage and cleanup](../aireg_agent/postgres.py) · [Browser session](../aireg_agent/web.py) · [PDF export](../aireg_agent/web/brief-pdf.js)
