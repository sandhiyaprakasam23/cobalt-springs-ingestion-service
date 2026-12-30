"""Health and database readiness probes."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Response, status
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.database import check_database_connectivity, get_db
from app.schemas import HealthResponse, ReadinessResponse

router = APIRouter(tags=["health"])


@router.get("/health", response_model=HealthResponse, summary="Application liveness check")
def health(settings: Settings = Depends(get_settings)) -> HealthResponse:
    return HealthResponse(
        status="ok",
        service=settings.app_name,
        environment=settings.app_env,
    )


@router.get("/ready", response_model=ReadinessResponse, summary="Database readiness check")
def ready(response: Response, db: Session = Depends(get_db)) -> ReadinessResponse:
    try:
        check_database_connectivity(db)
        return ReadinessResponse(status="ready", database="connected")
    except Exception as exc:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
        return ReadinessResponse(
            status="not_ready",
            database="disconnected",
            detail=f"Database connectivity check failed ({type(exc).__name__}).",
        )
