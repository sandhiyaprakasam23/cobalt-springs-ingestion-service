"""FastAPI application entrypoint."""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import RedirectResponse

from app.api.admin import router as admin_router
from app.api.health import router as health_router
from app.api.tenants import router as tenants_router
from app.config import Settings, get_settings
from app.core.logging import configure_logging
from app.database import init_db, session_scope
from app.services.ingestion import run_ingestion

logger = logging.getLogger(__name__)


def create_app(settings: Settings | None = None) -> FastAPI:
    cfg = settings or get_settings()
    configure_logging(cfg.log_level)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        init_db(cfg)
        if cfg.auto_ingest_on_startup:
            try:
                with session_scope() as session:
                    run_ingestion(
                        session=session,
                        tenant_id=cfg.default_tenant_id,
                        data_dir=cfg.resolve_data_dir(),
                        actor="startup_auto_ingest",
                    )
            except Exception as exc:
                logger.error(
                    "Startup auto-ingestion failed",
                    extra={"safe_fields": {"tenant_id": cfg.default_tenant_id, "error_type": type(exc).__name__}},
                )
        yield

    application = FastAPI(
        title=cfg.app_name,
        version="1.0.0",
        description="Tenant-scoped, idempotent health data ingestion and outreach prioritization service.",
        lifespan=lifespan,
    )

    # Override dependency with explicit settings when passed (useful in tests)
    if settings is not None:
        application.dependency_overrides[get_settings] = lambda: cfg

    cors_origins = cfg.get_cors_origins()
    if cors_origins:
        application.add_middleware(
            CORSMiddleware,
            allow_origins=cors_origins,
            allow_credentials=False,
            allow_methods=["GET", "POST", "OPTIONS"],
            allow_headers=["Authorization", "Content-Type"],
        )

    application.include_router(health_router)
    application.include_router(tenants_router)
    application.include_router(admin_router)

    @application.get("/", include_in_schema=False)
    def root() -> RedirectResponse:
        return RedirectResponse(url="/api/v1/admin/status")

    return application


app = create_app()
