from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT_ENV = Path(__file__).resolve().parents[3] / ".env"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=ROOT_ENV, extra="ignore")

    app_env: Literal["dev", "test", "prod"] = "dev"
    core_storage: Literal["postgres", "memory"] = "postgres"
    database_url: str = "postgresql://advisor:advisor@localhost:5432/advisor"
    as_of_date: date | None = None  # fachlicher Stichtag; leer = heute
    embeddings_url: str | None = None  # optionale lokale BGE-M3 /embed-URL
    cors_origins: list[str] = ["http://localhost:8100", "http://127.0.0.1:8100"]
