ALTER TABLE agent_commands ADD COLUMN IF NOT EXISTS run_id text;
ALTER TABLE agent_commands ADD COLUMN IF NOT EXISTS checkpoint_before text;
CREATE INDEX IF NOT EXISTS agent_commands_run_idx ON agent_commands (run_id);
CREATE INDEX IF NOT EXISTS agent_commands_created_idx ON agent_commands (created_at);
CREATE INDEX IF NOT EXISTS agent_run_registry_expiry_idx ON agent_run_registry (expires_at);

CREATE TABLE IF NOT EXISTS agent_admission (
    scope text NOT NULL,
    hour timestamptz NOT NULL,
    used integer NOT NULL CHECK (used > 0),
    PRIMARY KEY (scope, hour)
);
CREATE INDEX IF NOT EXISTS agent_admission_expiry_idx ON agent_admission (hour);

ALTER TABLE agent_run_registry ADD COLUMN IF NOT EXISTS terminal_at timestamptz;
CREATE INDEX IF NOT EXISTS agent_run_registry_active_idx ON agent_run_registry (owner_digest, expires_at)
    WHERE terminal_at IS NULL;

UPDATE agent_commands
SET run_id = response->>'runId'
WHERE run_id IS NULL AND response ? 'runId';

UPDATE agent_run_registry AS registry
SET terminal_at = latest.created_at
FROM (
    SELECT DISTINCT ON (run_id) run_id, response->>'status' AS status, created_at
    FROM agent_commands WHERE run_id IS NOT NULL AND response IS NOT NULL
    ORDER BY run_id, created_at DESC
) AS latest
WHERE registry.run_id = latest.run_id AND registry.terminal_at IS NULL
  AND latest.status IN ('completed', 'partial', 'cancelled');
