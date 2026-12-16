"""Bearer token authentication helpers for Hub HTTP and WebSocket endpoints."""

from __future__ import annotations

import hmac
from typing import Optional

from fastapi import Header, HTTPException, Query, status


def verify_token(provided: Optional[str], expected: str) -> bool:
    if not expected:
        return True
    if not provided:
        return False
    return hmac.compare_digest(provided.strip(), expected.strip())


def extract_bearer(authorization: Optional[str]) -> Optional[str]:
    if not authorization:
        return None
    parts = authorization.split(" ", 1)
    if len(parts) == 2 and parts[0].lower() == "bearer":
        return parts[1].strip()
    return authorization.strip()


def make_auth_dependency(expected_token: str):
    async def _require_auth(
        authorization: Optional[str] = Header(default=None),
        token: Optional[str] = Query(default=None),
    ) -> str:
        candidate = extract_bearer(authorization) or token
        if not verify_token(candidate, expected_token):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid or missing JARVIS auth token",
            )
        return candidate or ""

    return _require_auth
