ALTER TABLE agent_run_registry ADD COLUMN IF NOT EXISTS cancel_request_key text;
ALTER TABLE agent_run_registry ADD COLUMN IF NOT EXISTS cancel_request_revision integer;
