ALTER TABLE agent_run_registry ADD COLUMN IF NOT EXISTS prepared_until timestamptz;
