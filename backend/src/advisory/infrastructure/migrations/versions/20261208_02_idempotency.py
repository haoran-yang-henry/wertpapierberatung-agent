"""Idempotency-Keys: schreibende Core-Aufrufe wirken genau einmal (Agent-Wiederholungen nach Abbruch/Resume)"""
from alembic import op

revision = "20261208_02"
down_revision = "20261208_01"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.get_bind().exec_driver_sql("""
        CREATE TABLE IF NOT EXISTS advisory.idempotency_key (
            key          text        PRIMARY KEY,
            fingerprint  char(64)    NOT NULL,
            status_code  integer     NOT NULL,
            body         bytea       NOT NULL,
            media_type   text        NOT NULL,
            created_at   timestamptz NOT NULL DEFAULT now()
        );
        COMMENT ON TABLE advisory.idempotency_key IS
            'Gespeicherte Antwort je Idempotency-Key; wird in derselben Transaktion wie die Fachänderung geschrieben.';
    """)


def downgrade() -> None:
    op.get_bind().exec_driver_sql("DROP TABLE IF EXISTS advisory.idempotency_key")
