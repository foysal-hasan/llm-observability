"""LLM observability: traces, judgements, replays and alerts, each visible only to its organization."""

from alembic import op

revision = "llm_observability_01"
down_revision = "0001"

TABLES = tuple(f"llm_observability_{name}" for name in ("projects", "traces", "judgements", "replays", "alerts"))


def upgrade() -> None:
    op.execute("""
    CREATE TABLE llm_observability_projects (
        org_id uuid PRIMARY KEY REFERENCES organizations ON DELETE CASCADE,
        traces bigint NOT NULL DEFAULT 0,
        bytes bigint NOT NULL DEFAULT 0,
        upkeep_run int NOT NULL DEFAULT 0,
        scan_status text CHECK (scan_status IN ('working', 'done', 'failed')),
        scan_run int NOT NULL DEFAULT 0,
        scan_error text,
        scan_report jsonb NOT NULL DEFAULT '[]',
        scanned_at timestamptz
    );
    CREATE TABLE llm_observability_traces (
        org_id uuid NOT NULL REFERENCES organizations ON DELETE CASCADE,
        id text NOT NULL,
        ts timestamptz NOT NULL,
        feature text NOT NULL,
        model text NOT NULL,
        prompt_version text NOT NULL,
        session_id text NOT NULL,
        system text NOT NULL,
        input text NOT NULL,
        output text NOT NULL,
        error text NOT NULL,
        stop_reason text NOT NULL,
        expects text NOT NULL CHECK (expects IN ('text', 'json')),
        status text NOT NULL CHECK (status IN ('ok', 'error')),
        input_tokens int NOT NULL,
        output_tokens int NOT NULL,
        cache_read_input_tokens int NOT NULL,
        cache_creation_input_tokens int NOT NULL,
        prompt_tokens bigint NOT NULL GENERATED ALWAYS AS
            (input_tokens::bigint + cache_read_input_tokens + cache_creation_input_tokens) STORED,
        metadata jsonb NOT NULL,
        latency_ms double precision NOT NULL,
        cost_usd numeric(20, 10),
        cost_note text NOT NULL,
        checks jsonb NOT NULL,
        failed boolean NOT NULL GENERATED ALWAYS AS (checks <> '{}') STORED,
        size bigint NOT NULL,
        human_good boolean,
        human_note text NOT NULL DEFAULT '',
        human_by text,
        PRIMARY KEY (org_id, id)
    );
    -- The dashboard and the scan read only these columns, so they never touch the long texts.
    CREATE INDEX ON llm_observability_traces (org_id, ts DESC, id DESC)
        INCLUDE (feature, model, status, failed, latency_ms, cost_usd, prompt_tokens, output_tokens);
    CREATE INDEX ON llm_observability_traces (org_id, feature, ts DESC, id DESC)
        INCLUDE (model, status, failed, latency_ms, cost_usd, prompt_tokens, output_tokens);
    CREATE INDEX ON llm_observability_traces (org_id, ts DESC, id DESC) WHERE failed OR status = 'error';
    CREATE INDEX ON llm_observability_traces (org_id) WHERE human_good IS NOT NULL;
    CREATE TABLE llm_observability_judgements (
        id uuid PRIMARY KEY DEFAULT uuidv7(),
        org_id uuid NOT NULL REFERENCES organizations ON DELETE CASCADE,
        trace_id text NOT NULL,
        sample_id uuid,
        status text NOT NULL DEFAULT 'working' CHECK (status IN ('working', 'done', 'failed')),
        criterion text NOT NULL,
        passed boolean,
        quote text NOT NULL DEFAULT '',
        reason text NOT NULL DEFAULT '',
        problem text NOT NULL DEFAULT '',
        created_by text NOT NULL,
        created_at timestamptz NOT NULL DEFAULT now(),
        FOREIGN KEY (org_id, trace_id) REFERENCES llm_observability_traces ON DELETE CASCADE
    );
    CREATE INDEX ON llm_observability_judgements (org_id, trace_id, id DESC);
    CREATE INDEX ON llm_observability_judgements (org_id, sample_id) WHERE sample_id IS NOT NULL;
    CREATE TABLE llm_observability_replays (
        id uuid PRIMARY KEY DEFAULT uuidv7(),
        org_id uuid NOT NULL REFERENCES organizations ON DELETE CASCADE,
        trace_id text NOT NULL,
        status text NOT NULL DEFAULT 'working' CHECK (status IN ('working', 'done', 'failed')),
        problem text NOT NULL DEFAULT '',
        system text NOT NULL,
        model text NOT NULL,
        output text NOT NULL DEFAULT '',
        latency_ms double precision,
        checks jsonb NOT NULL DEFAULT '{}',
        fixed text[] NOT NULL DEFAULT '{}',
        broken text[] NOT NULL DEFAULT '{}',
        diff jsonb NOT NULL DEFAULT '[]',
        created_by text NOT NULL,
        created_at timestamptz NOT NULL DEFAULT now(),
        FOREIGN KEY (org_id, trace_id) REFERENCES llm_observability_traces ON DELETE CASCADE
    );
    CREATE INDEX ON llm_observability_replays (org_id, trace_id, id DESC);
    CREATE TABLE llm_observability_alerts (
        id uuid PRIMARY KEY DEFAULT uuidv7(),
        org_id uuid NOT NULL REFERENCES organizations ON DELETE CASCADE,
        feature text NOT NULL,
        metric text NOT NULL,
        message text NOT NULL,
        status text NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'acknowledged', 'resolved')),
        first_seen timestamptz NOT NULL DEFAULT now(),
        last_seen timestamptz NOT NULL DEFAULT now(),
        acknowledged_by text
    );
    CREATE INDEX ON llm_observability_alerts (org_id, id DESC);
    CREATE UNIQUE INDEX ON llm_observability_alerts (org_id, feature, metric) WHERE status <> 'resolved';
    """)
    for table in TABLES:
        op.execute(f"""
        ALTER TABLE {table} ENABLE ROW LEVEL SECURITY;
        CREATE POLICY own_organization ON {table} TO app
            USING (org_id = nullif(current_setting('app.org_id', true), '')::uuid)
            WITH CHECK (org_id = nullif(current_setting('app.org_id', true), '')::uuid);
        """)


def downgrade() -> None:
    op.execute(f"DROP TABLE {', '.join(reversed(TABLES))}")
