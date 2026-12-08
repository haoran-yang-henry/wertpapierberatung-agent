"""baseline for Advisory Core, including adoption of existing prototype data"""
from alembic import op

revision = "20261208_01"
down_revision = None
branch_labels = None
depends_on = None

SCHEMA_SQL = """
CREATE SCHEMA IF NOT EXISTS advisory;
CREATE SCHEMA IF NOT EXISTS knowledge;
CREATE SCHEMA IF NOT EXISTS audit;

CREATE TABLE IF NOT EXISTS advisory.aggregate (
    kind        text        NOT NULL,
    id          text        NOT NULL,
    client_id   text,
    session_id  text,
    doc         jsonb       NOT NULL,
    seq         bigserial,
    created_at  timestamptz NOT NULL DEFAULT now(),
    updated_at  timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (kind, id)
);
CREATE INDEX IF NOT EXISTS aggregate_client_idx  ON advisory.aggregate (kind, client_id, seq);
CREATE INDEX IF NOT EXISTS aggregate_session_idx ON advisory.aggregate (kind, session_id, seq);

CREATE TABLE IF NOT EXISTS knowledge.chunk (
    id          text PRIMARY KEY,
    kind        text NOT NULL,
    product_id  text,
    source      text NOT NULL,
    locator     text,
    title       text,
    text        text NOT NULL,
    tsv         tsvector GENERATED ALWAYS AS
                (to_tsvector('german', coalesce(title, '') || ' ' || coalesce(locator, '') || ' ' || text)) STORED
);
CREATE INDEX IF NOT EXISTS chunk_tsv_idx ON knowledge.chunk USING gin (tsv);
ALTER TABLE knowledge.chunk ADD COLUMN IF NOT EXISTS version text NOT NULL DEFAULT 'demo-1';
ALTER TABLE knowledge.chunk ADD COLUMN IF NOT EXISTS valid_from date;
ALTER TABLE knowledge.chunk ADD COLUMN IF NOT EXISTS valid_until date;
ALTER TABLE knowledge.chunk ADD COLUMN IF NOT EXISTS content_hash text;

CREATE TABLE IF NOT EXISTS audit.audit_event (
    seq         bigserial   PRIMARY KEY,
    occurred_at timestamptz NOT NULL,
    session_id  text,
    actor       text        NOT NULL,
    event_type  text        NOT NULL,
    body        jsonb       NOT NULL,
    prev_hash   char(64)    NOT NULL,
    hash        char(64)    NOT NULL UNIQUE
);
CREATE INDEX IF NOT EXISTS audit_session_idx ON audit.audit_event (session_id, seq);

CREATE OR REPLACE FUNCTION audit.forbid_mutation() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'audit.audit_event ist append-only';
END $$;
DROP TRIGGER IF EXISTS audit_event_append_only ON audit.audit_event;
CREATE TRIGGER audit_event_append_only BEFORE UPDATE OR DELETE ON audit.audit_event
    FOR EACH ROW EXECUTE FUNCTION audit.forbid_mutation();
"""


def upgrade() -> None:
    db = op.get_bind()
    db.exec_driver_sql(SCHEMA_SQL)
    db.exec_driver_sql("""
        DO $migration$
        BEGIN
            IF EXISTS (SELECT 1 FROM pg_available_extensions WHERE name = 'vector') THEN
                CREATE EXTENSION IF NOT EXISTS vector;
                ALTER TABLE knowledge.chunk ADD COLUMN IF NOT EXISTS embedding vector(1024);
                CREATE INDEX IF NOT EXISTS chunk_embedding_idx ON knowledge.chunk USING hnsw (embedding vector_cosine_ops);
            END IF;
        END
        $migration$;
    """)


def downgrade() -> None:
    raise RuntimeError("The baseline adopts existing advisory data and cannot be downgraded in place.")
