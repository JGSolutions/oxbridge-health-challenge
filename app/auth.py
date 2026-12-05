"""Caller identity from the local identity-service stub.

The identity service is faked locally: it issues an unsigned bearer token
``<identity_subject>|<role>``. This module only parses the token. The endpoint
looks the caller up in ``users`` and checks that the role in the token matches
the role stored there, so there is no signup or login endpoint.
"""

from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel

bearer_scheme = HTTPBearer(auto_error=False)

ALLOWED_ROLES = {"provider", "member", "reviewer", "admin"}


class Identity(BaseModel):
    subject: str
    role: str


def get_identity(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
) -> Identity:
    """Parse an unsigned local-only token formatted as '<subject>|<role>'."""
    if credentials is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Bearer token required",
            headers={"WWW-Authenticate": "Bearer"},
        )

    try:
        subject, role = credentials.credentials.rsplit("|", 1)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid demo token; expected '<identity_subject>|<role>'",
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc

    subject = subject.strip()
    role = role.strip().lower()
    if not subject or role not in ALLOWED_ROLES:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid demo token subject or role",
            headers={"WWW-Authenticate": "Bearer"},
        )

    return Identity(subject=subject, role=role)
