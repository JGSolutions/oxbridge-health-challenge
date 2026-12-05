"""Caller identity from the local identity-service stub.

The identity service is faked locally: it issues an unsigned bearer token
``<identity_subject>|<role>``. This module only parses the token. The endpoint
looks the caller up in ``users`` and checks that the role in the token matches
the role stored there, so there is no signup or login endpoint.

An unsigned token proves nothing: anyone who can reach the API can claim any
role. That is fine on a laptop and unacceptable in a deployment, so the app
refuses to start when this stub is paired with ``APP_ENV=production``. Replace
:func:`get_identity` with verification of the identity service's JWTs (Cognito
or any OIDC issuer) before that day; see ``deploy/aws.md``.
"""

from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel

from app.config import APP_ENV, AUTH_MODE

bearer_scheme = HTTPBearer(auto_error=False)

ALLOWED_ROLES = {"provider", "member", "reviewer", "admin"}

if AUTH_MODE != "dev-stub":
    raise RuntimeError(
        f"Unknown AUTH_MODE {AUTH_MODE!r}; 'dev-stub' is the only mode implemented."
    )

if APP_ENV == "production":
    raise RuntimeError(
        "AUTH_MODE=dev-stub accepts unsigned '<subject>|<role>' tokens and must "
        "not serve production traffic. Verify the identity service's JWTs in "
        "app/auth.py first; see deploy/aws.md."
    )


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
