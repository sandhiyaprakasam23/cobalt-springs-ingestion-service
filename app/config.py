"""Application configuration loaded from environment variables."""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    app_name: str = "Cobalt Springs Ingestion Service"
    app_env: str = "development"
    debug: bool = False
    log_level: str = "INFO"

    # Database (PostgreSQL required for production / Docker Compose)
    database_url: str = Field(
        default="postgresql+psycopg2://cobalt:cobalt@localhost:5432/cobalt_springs",
        description="SQLAlchemy database URL. Use postgresql+psycopg2://... in production.",
    )

    # Tenant & data source defaults
    default_tenant_id: str = "cobalt-springs"
    data_dir: str = "data"
    snapshot_date_fallback: str = "2026-12-23"

    # Security / Authentication (NEVER hardcode real assessment tokens)
    auth_required: bool = True
    api_bearer_token: str | None = Field(
        default=None,
        description="Single bearer token scoped to default_tenant_id.",
    )
    tenant_api_tokens: str | None = Field(
        default=None,
        description='JSON object mapping tenant_id -> bearer token, e.g. {"cobalt-springs":"..."}',
    )
    admin_status_token: str | None = Field(
        default=None,
        description="Optional bearer token protecting /api/v1/admin/status.",
    )

    # CORS
    cors_allowed_origins: str = ""

    # Pagination
    default_page_size: int = 25
    max_page_size: int = 100

    # Auto-ingest option for hosted deployment startup (controlled via env var)
    auto_ingest_on_startup: bool = False

    # Security hardening: disallow arbitrary filesystem data_dir overrides in API requests by default
    allow_ingest_data_dir_override: bool = False

    @field_validator("database_url")
    @classmethod
    def normalize_postgres_scheme(cls, value: str) -> str:
        # Render/Heroku often supply postgres:// URLs; SQLAlchemy 2 requires postgresql+psycopg2://
        if value.startswith("postgres://"):
            return value.replace("postgres://", "postgresql+psycopg2://", 1)
        if value.startswith("postgresql://") and "+psycopg2" not in value and "+asyncpg" not in value:
            return value.replace("postgresql://", "postgresql+psycopg2://", 1)
        return value

    def get_tenant_token_map(self) -> dict[str, str]:
        tokens: dict[str, str] = {}
        if self.tenant_api_tokens:
            parsed = json.loads(self.tenant_api_tokens)
            if not isinstance(parsed, dict):
                raise ValueError("TENANT_API_TOKENS must be a JSON object mapping tenant_id to token")
            for tenant_id, token in parsed.items():
                if isinstance(tenant_id, str) and isinstance(token, str) and token.strip():
                    tokens[tenant_id.strip()] = token.strip()
        if self.api_bearer_token and self.api_bearer_token.strip():
            tokens.setdefault(self.default_tenant_id, self.api_bearer_token.strip())
        return tokens

    def get_cors_origins(self) -> list[str]:
        if not self.cors_allowed_origins.strip():
            return []
        return [origin.strip() for origin in self.cors_allowed_origins.split(",") if origin.strip()]

    def resolve_data_dir(self) -> Path:
        return Path(self.data_dir)


@lru_cache
def get_settings() -> Settings:
    return Settings()
