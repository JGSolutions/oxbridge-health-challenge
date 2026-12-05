"""Who is calling, and may they use this surface.

Every endpoint needs the same two answers: which ``users`` row the token
belongs to, and whether that row's stored role matches the surface being
called. That check used to be copied into each route module; it lives here so a
new surface, or a new role, is one call instead of another copy of the SQL.

The functions take a connection rather than opening one: the caller's lookup
belongs in the same transaction as the work it guards, so a refusal cannot
leave a partially applied write behind.
"""

from dataclasses import dataclass

import psycopg
from fastapi import HTTPException, status

from app.auth import Identity


@dataclass(frozen=True)
class Caller:
    """The registered account behind a token.

    ``subject`` is the identity subject, which is what the audit trail records
    as the actor; ``user_id`` is the ``users`` row a scope table links from.
    """

    user_id: int
    subject: str
    role: str


def require_caller(
    connection: psycopg.Connection,
    identity: Identity,
    *,
    role: str,
    denied: str,
) -> Caller:
    """Resolve the caller and confirm they hold ``role``.

    ``denied`` is the surface's own refusal message, so a caller is told which
    action they were not allowed rather than a generic "forbidden". The token's
    role and the stored role must agree: a token cannot promote an account.
    """
    if identity.role != role:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=denied)

    # The local stub token may carry either the identity subject or the numeric
    # user id, so both are accepted here.
    row = connection.execute(
        """
        SELECT id, identity_subject, role_name
        FROM users
        WHERE identity_subject = %s OR id::text = %s
        """,
        (identity.subject, identity.subject),
    ).fetchone()
    if row is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Caller is not registered",
            headers={"WWW-Authenticate": "Bearer"},
        )

    user_id, subject, stored_role = row
    if stored_role != identity.role:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Caller does not hold this role",
        )

    return Caller(user_id=user_id, subject=subject, role=stored_role)
