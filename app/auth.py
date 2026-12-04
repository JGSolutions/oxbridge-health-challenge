"""Caller identity for the local demo API.

The demo token is an unsigned ``'<subject>|<role>'`` bearer string. It is a local
testing stub only: it proves which actor is calling and which group they belong
to, and nothing else. Replace it with signature-verified identity tokens before
this service handles real member data.
"""

from uuid import UUID

import psycopg
from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel

bearer_scheme = HTTPBearer(auto_error=False)

# One role per actor group. Auditors become a new role here when their roadmap starts.
ALLOWED_DEMO_ROLES = {"provider_office", "member", "reviewer", "admin"}


class DemoIdentity(BaseModel):
    subject: str
    role: str


def get_demo_identity(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
) -> DemoIdentity:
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
            detail="Invalid demo token; expected '<subject>|<role>'",
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc

    if not subject or role not in ALLOWED_DEMO_ROLES:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid demo token subject or role",
            headers={"WWW-Authenticate": "Bearer"},
        )

    return DemoIdentity(subject=subject, role=role)


def registered_actor_id(connection: psycopg.Connection, identity: DemoIdentity) -> UUID:
    """Map the caller's identity subject to its actor record."""
    row = connection.execute(
        "SELECT id FROM actors WHERE identity_subject = %s",
        (identity.subject,),
    ).fetchone()
    if row is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Caller is not registered",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return row[0]
