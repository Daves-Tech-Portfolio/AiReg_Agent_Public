CREATE TABLE IF NOT EXISTS agent_run_registry (
    run_id text PRIMARY KEY,
    owner_digest text NOT NULL,
    revision integer NOT NULL DEFAULT 0,
    expires_at timestamptz NOT NULL DEFAULT now() + interval '24 hours'
);
CREATE TABLE IF NOT EXISTS agent_commands (
    owner_digest text NOT NULL,
    idempotency_key text NOT NULL,
    request_digest text NOT NULL,
    response jsonb,
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (owner_digest, idempotency_key)
);
CREATE TABLE IF NOT EXISTS agent_model_attempts (
    run_id text NOT NULL,
    phase text NOT NULL,
    result jsonb,
    PRIMARY KEY (run_id, phase)
);

ALTER TABLE agent_commands ALTER COLUMN response DROP NOT NULL;
