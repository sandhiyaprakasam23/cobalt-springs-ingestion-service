"""Pytest fixtures using isolated temporary file-backed SQLite databases (or TEST_DATABASE_URL)."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.database import Base, init_db
from app.main import create_app

TENANT_A = "cobalt-springs"
TENANT_B = "other-health-plan"
TOKEN_A = "test-token-cobalt-springs-only"
TOKEN_B = "test-token-other-plan-only"


@pytest.fixture()
def db_url(tmp_path: Path) -> str:
    env_url = os.getenv("TEST_DATABASE_URL")
    if env_url:
        return env_url
    return f"sqlite:///{(tmp_path / 'test_cobalt.db').as_posix()}"


@pytest.fixture()
def test_settings(db_url: str) -> Settings:
    return Settings(
        app_env="test",
        database_url=db_url,
        default_tenant_id=TENANT_A,
        data_dir="data",
        auth_required=True,
        tenant_api_tokens=json.dumps({TENANT_A: TOKEN_A, TENANT_B: TOKEN_B}),
        admin_status_token=None,
        auto_ingest_on_startup=False,
        allow_ingest_data_dir_override=True,
    )


@pytest.fixture()
def client(test_settings: Settings) -> TestClient:
    engine = init_db(test_settings)
    if engine.dialect.name == "postgresql":
        db_name = (engine.url.database or "").lower()
        if "test" not in db_name:
            raise RuntimeError(
                f"Refusing to drop tables on non-test PostgreSQL database '{db_name}'. "
                "Use a dedicated database whose name contains 'test'."
            )
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    app = create_app(settings=test_settings)
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture()
def auth_headers_a() -> dict[str, str]:
    return {"Authorization": f"Bearer {TOKEN_A}"}


@pytest.fixture()
def auth_headers_b() -> dict[str, str]:
    return {"Authorization": f"Bearer {TOKEN_B}"}
