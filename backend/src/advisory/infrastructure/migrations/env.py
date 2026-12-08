from alembic import context
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.pool import NullPool

from advisory.config import Settings

if context.is_offline_mode():
    raise RuntimeError("The baseline migration checks the target PostgreSQL schema. Use an online connection.")

database_url = context.config.attributes.get("database_url") or Settings().database_url
url = make_url(database_url).set(drivername="postgresql+psycopg")
engine = create_engine(url, poolclass=NullPool, connect_args={"connect_timeout": 5})
try:
    with engine.begin() as connection:
        connection.execute(text("SELECT pg_advisory_xact_lock(730200)"))
        context.configure(connection=connection, version_table="advisory_core_alembic_version")
        with context.begin_transaction():
            context.run_migrations()
finally:
    engine.dispose()
