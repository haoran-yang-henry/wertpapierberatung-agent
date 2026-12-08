import time
from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy.exc import OperationalError


def upgrade_schema(database_url: str) -> None:
    config = Config()
    config.set_main_option("script_location", str(Path(__file__).with_name("migrations")))
    config.attributes["database_url"] = database_url
    deadline = time.monotonic() + 10
    while True:
        try:
            command.upgrade(config, "head")
            return
        except OperationalError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(0.5)
