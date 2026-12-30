"""Minimal PII-free admin/status HTML page and JSON endpoint."""

from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.core.security import verify_admin_status_access
from app.database import get_db
from app.services.queries import get_admin_status_service

router = APIRouter(prefix="/api/v1/admin", tags=["admin"])

_templates = Jinja2Templates(directory=str(Path(__file__).resolve().parent.parent / "templates"))


@router.get("/status", response_model=None, summary="Ingestion and system status view (HTML or JSON)")
def admin_status(
    request: Request,
    tenant_id: str | None = Query(default=None),
    format: str | None = Query(default=None, pattern="^(html|json)$"),
    _auth: None = Depends(verify_admin_status_access),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
):
    resolved_tenant = tenant_id or settings.default_tenant_id
    status_data = get_admin_status_service(session=db, tenant_id=resolved_tenant)

    accept_header = request.headers.get("accept", "")
    wants_json = format == "json" or (format is None and "application/json" in accept_header and "text/html" not in accept_header)
    if wants_json:
        return JSONResponse(content=status_data.model_dump(mode="json"))

    return _templates.TemplateResponse(
        request=request,
        name="admin_status.html",
        context={
            "status": status_data,
            "app_name": settings.app_name,
            "environment": settings.app_env,
        },
    )
