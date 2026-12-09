from __future__ import annotations

from pathlib import Path
from typing import Literal

from dotenv import load_dotenv
from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT_ENV = Path(__file__).resolve().parents[3] / ".env"


class AgentSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=ROOT_ENV, extra="ignore")

    core_url: str = "http://localhost:8000"
    mcp_url: str = "http://localhost:8200/mcp"  # MCP-Server „advisory-core“ (lesende Tools)
    database_url: str = "postgresql://advisor:advisor@localhost:5432/advisor"
    agent_checkpointer: Literal["postgres", "memory"] = "postgres"
    anthropic_api_key: SecretStr | None = None
    llm_offline: bool = False
    advisor_id: str = "B-001"
    langfuse_public_key: str | None = None
    langfuse_secret_key: SecretStr | None = None
    langfuse_base_url: str = "https://cloud.langfuse.com"
    # Öffentliches Deployment (Cloud Run, Oberfläche auf GitHub Pages): erlaubte Ursprünge der Oberfläche als JSON-Liste,
    # z. B. CORS_ORIGINS='["https://<owner>.github.io"]', und ein Zugangscode für /agent/* (leer = offen, lokal)
    cors_origins: list[str] = []
    access_code: SecretStr | None = None

    @property
    def access_required(self) -> bool:
        return bool(self.access_code and self.access_code.get_secret_value())

    @property
    def llm_online(self) -> bool:
        return bool(self.anthropic_api_key and self.anthropic_api_key.get_secret_value()) and not self.llm_offline

    @property
    def langfuse_enabled(self) -> bool:
        return bool(self.langfuse_public_key and self.langfuse_secret_key and self.langfuse_secret_key.get_secret_value())


def load_settings() -> AgentSettings:
    # Langfuse- und Anthropic-SDK lesen os.environ – daher .env zusätzlich in die Umgebung laden
    load_dotenv(ROOT_ENV, override=False)
    return AgentSettings()
