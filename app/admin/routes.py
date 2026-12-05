"""Admin surface: reassigning requests to a reviewer."""

from datetime import date, datetime

import psycopg
from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import AliasChoices, BaseModel, ConfigDict, Field

from app.auth import Identity, get_identity
from app.db import connect
from app.domain import review

router = APIRouter(prefix="/admin", tags=["admin"])


class ReassignmentInput(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    reviewer_id: int = Field(
        validation_alias=AliasChoices("reviewer_id", "to_reviewer_id")
    )


class AdminProcedure(BaseModel):
    id: int
    code: str
    units: int
    decision: str | None
    denial_reason: str | None
    decided_at: datetime | None


class AdminRequest(BaseModel):
    id: int
    office_id: int
    patient_id: int
    status: str
    diagnosis_code: str
    service_date: date
    clinical_note: str | None
    submitted_at: datetime
    assigned_reviewer_id: int | None
    procedures: list[AdminProcedure]


def _admin_context(
    connection: psycopg.Connection, identity: Identity
) -> str:
    """Resolve the caller's user row; admins have no scope row."""
    user_row = connection.execute(
        """
        SELECT id, identity_subject, role_name
        FROM users
        WHERE identity_subject = %s OR id::text = %s
        """,
        (identity.subject, identity.subject),
    ).fetchone()
    if user_row is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Caller is not registered",
            headers={"WWW-Authenticate": "Bearer"},
        )

    _, user_subject, role_name = user_row
    if role_name != identity.role:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Caller does not hold this role",
        )
    return user_subject


@router.post(
    "/requests/{request_id}/reassign", response_model=AdminRequest
)
def reassign_request(
    request_id: int,
    reassignment: ReassignmentInput,
    identity: Identity = Depends(get_identity),
) -> AdminRequest:
    """Hand a pending or in-review request to another reviewer."""
    if identity.role != "admin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only admin callers may reassign requests",
        )

    try:
        with connect() as connection:
            actor = _admin_context(connection, identity)
            request_row, procedure_rows = review.reassign_request(
                connection,
                actor=actor,
                request_id=request_id,
                reviewer_id=reassignment.reviewer_id,
            )
            return AdminRequest(
                id=request_row[0],
                office_id=request_row[1],
                patient_id=request_row[2],
                status=request_row[3],
                diagnosis_code=request_row[4],
                service_date=request_row[5],
                clinical_note=request_row[6],
                submitted_at=request_row[7],
                assigned_reviewer_id=request_row[8],
                procedures=[
                    AdminProcedure(
                        id=p[0],
                        code=p[1],
                        units=p[2],
                        decision=p[3],
                        denial_reason=p[4],
                        decided_at=p[5],
                    )
                    for p in procedure_rows
                ],
            )
    except psycopg.OperationalError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database unavailable",
        ) from exc
