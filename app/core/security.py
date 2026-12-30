"""Tenant-scoped bearer token authentication and authorization dependencies."""

from __future__ import annotations

import secrets
from dataclasses import dataclass

from fastapi import Depends, HTTPException, Path, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.config import Settings, get_settings

_bearer_scheme = HTTPBearer(auto_error=False)


@dataclass(frozen=True)
class AuthenticatedPrincipal:
    tenant_id: str | None
    auth_mode: str  # "bearer" | "dev_bypass"


def _match_token_to_tenant(token: str, token_map: dict[str, str]) -> str | None:
    matched_tenant: str | None = None
    for tenant_id, expected_token in token_map.items():
        if secrets.compare_digest(token, expected_token):
            matched_tenant = tenant_id
    return matched_tenant


def require_tenant_access(
    request: Request,
    tenant_id: str = Path(..., min_length=1, max_length=64),
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer_scheme),
    settings: Settings = Depends(get_settings),
) -> AuthenticatedPrincipal:
    """Validate bearer token and enforce strict tenant isolation on every tenant route."""
    if not settings.auth_required:
        request.state.tenant_id = tenant_id
        return AuthenticatedPrincipal(tenant_id=tenant_id, auth_mode="dev_bypass")

    token_map = settings.get_tenant_token_map()
    if not token_map:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Authentication is enabled, but no tenant API token is configured.",
        )

    if credentials is None or credentials.scheme.lower() != "bearer" or not credentials.credentials:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing or invalid Bearer authentication token.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    authenticated_tenant = _match_token_to_tenant(credentials.credentials, token_map)
    if authenticated_tenant is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid authentication token.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    if not secrets.compare_digest(authenticated_tenant, tenant_id):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access denied for the requested tenant.",
        )

    request.state.tenant_id = tenant_id
    return AuthenticatedPrincipal(tenant_id=tenant_id, auth_mode="bearer")


def verify_admin_status_access(
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer_scheme),
    settings: Settings = Depends(get_settings),
) -> None:
    """Protect /api/v1/admin/status only when ADMIN_STATUS_TOKEN is configured."""
    expected = settings.admin_status_token
    if not expected or not expected.strip():
        return
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Admin status token required.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    if not secrets.compare_digest(credentials.credentials, expected.strip()):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid admin status token.",
        )
