"""Admin surface: reassigning requests to a reviewer."""

from datetime import date, datetime

import psycopg
from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import AliasChoices, BaseModel, ConfigDict, Field

from app.auth import Identity, get_identity
from app.db import connect
from app.domain import access, review

router = APIRouter(prefix="/admin", tags=["admin"])


class ReassignmentInput(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    reviewer_id: int = Field(
        validation_alias=AliasChoices("reviewer_id", "to_reviewer_id")
    )


class AdminProcedure(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    code: str
    units: int
    decision: str | None
    denial_reason: str | None
    decided_at: datetime | None


class AdminRequest(BaseModel):
    """Read straight from ``review.RequestDetail``; admins see pending requests
    too, so the assigned reviewer may still be empty."""

    model_config = ConfigDict(from_attributes=True)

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


@router.post(
    "/requests/{request_id}/reassign", response_model=AdminRequest
)
def reassign_request(
    request_id: int,
    reassignment: ReassignmentInput,
    identity: Identity = Depends(get_identity),
) -> AdminRequest:
    """Hand a pending or in-review request to another reviewer."""
    try:
        with connect() as connection:
            caller = access.require_caller(
                connection,
                identity,
                role="admin",
                denied="Only admin callers may reassign requests",
            )
            detail = review.reassign_request(
                connection,
                actor=caller.subject,
                request_id=request_id,
                reviewer_id=reassignment.reviewer_id,
            )
            return AdminRequest.model_validate(detail)
    except psycopg.OperationalError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database unavailable",
        ) from exc
