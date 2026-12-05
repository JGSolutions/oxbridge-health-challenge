"""Reviewer surface: picking up new requests from the queue."""

from datetime import date, datetime

import psycopg
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, status
from pydantic import (
    AliasChoices,
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
)

from app.auth import Identity, get_identity
from app.db import connect
from app.domain import notifications, review

router = APIRouter(prefix="/reviewer", tags=["reviewer"])


class QueueItem(BaseModel):
    id: int
    office_id: int
    patient_id: int
    diagnosis_code: str
    service_date: date
    submitted_at: datetime


class ClaimedProcedure(BaseModel):
    id: int
    code: str
    units: int


class ClaimedRequest(BaseModel):
    id: int
    office_id: int
    patient_id: int
    status: str
    diagnosis_code: str
    service_date: date
    clinical_note: str | None
    submitted_at: datetime
    assigned_reviewer_id: int
    procedures: list[ClaimedProcedure]


class DecisionItem(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    procedure_id: int = Field(
        validation_alias=AliasChoices("procedure_id", "id")
    )
    decision: str
    reason: str | None = Field(
        default=None,
        validation_alias=AliasChoices("reason", "denial_reason"),
    )

    @field_validator("decision")
    @classmethod
    def decision_must_be_approve_or_deny(cls, value: str) -> str:
        value = value.strip().upper()
        if value in {"APPROVE", "APPROVED"}:
            return "APPROVED"
        if value in {"DENY", "DENIED"}:
            return "DENIED"
        raise ValueError("Use APPROVED or DENIED for each procedure.")

    @field_validator("reason")
    @classmethod
    def reason_must_not_be_blank(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return value.strip() or None


class DecisionInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    procedures: list[DecisionItem] = Field(min_length=1)


class DecidedProcedure(BaseModel):
    id: int
    code: str
    units: int
    decision: str
    denial_reason: str | None
    decided_at: datetime


class DecidedRequest(BaseModel):
    id: int
    office_id: int
    patient_id: int
    status: str
    diagnosis_code: str
    service_date: date
    clinical_note: str | None
    submitted_at: datetime
    assigned_reviewer_id: int
    procedures: list[DecidedProcedure]


def _reviewer_context(
    connection: psycopg.Connection, identity: Identity
) -> tuple[int, str]:
    """Resolve the caller's user row and reviewer profile in one place."""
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

    user_id, user_subject, role_name = user_row
    if role_name != identity.role:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Caller does not hold this role",
        )

    reviewer_id = review.reviewer_id_for_user(connection, user_id=user_id)
    return reviewer_id, user_subject


@router.get("/queue", response_model=list[QueueItem])
def list_queue(identity: Identity = Depends(get_identity)) -> list[QueueItem]:
    """List new requests this reviewer may pick up, oldest first."""
    if identity.role != "reviewer":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only reviewer callers may list the review queue",
        )

    try:
        with connect() as connection:
            reviewer_id, _ = _reviewer_context(connection, identity)
            rows = review.queue_for_reviewer(connection, reviewer_id=reviewer_id)
            return [
                QueueItem(
                    id=row[0],
                    office_id=row[1],
                    patient_id=row[2],
                    diagnosis_code=row[3],
                    service_date=row[4],
                    submitted_at=row[5],
                )
                for row in rows
            ]
    except psycopg.OperationalError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database unavailable",
        ) from exc


@router.post("/requests/{request_id}/claim", response_model=ClaimedRequest)
def claim_request(
    request_id: int,
    identity: Identity = Depends(get_identity),
) -> ClaimedRequest:
    """Pick up one request for this reviewer; it stays assigned until decided."""
    if identity.role != "reviewer":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only reviewer callers may pick up requests",
        )

    try:
        with connect() as connection:
            reviewer_id, actor = _reviewer_context(connection, identity)
            request_row, procedure_rows = review.claim_request(
                connection,
                reviewer_id=reviewer_id,
                actor=actor,
                request_id=request_id,
            )
            return ClaimedRequest(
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
                    ClaimedProcedure(id=p[0], code=p[1], units=p[2])
                    for p in procedure_rows
                ],
            )
    except psycopg.OperationalError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database unavailable",
        ) from exc


@router.post("/requests/{request_id}/decision", response_model=DecidedRequest)
def decide_request(
    request_id: int,
    decision: DecisionInput,
    background_tasks: BackgroundTasks,
    identity: Identity = Depends(get_identity),
) -> DecidedRequest:
    """Approve or deny every procedure in one final decision.

    The submitting office is told through its webhook after the response; the
    decision itself is already committed by then and never depends on it.
    """
    if identity.role != "reviewer":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only reviewer callers may decide requests",
        )

    try:
        with connect() as connection:
            reviewer_id, actor = _reviewer_context(connection, identity)
            request_row, procedure_rows = review.decide_request(
                connection,
                reviewer_id=reviewer_id,
                actor=actor,
                request_id=request_id,
                decisions=[
                    (item.procedure_id, item.decision, item.reason)
                    for item in decision.procedures
                ],
            )
        # The transaction is committed, so the decision is final: tell the
        # submitting office even if its webhook is slow or down.
        background_tasks.add_task(
            notifications.notify_office,
            notifications.decision_event(request_row, procedure_rows),
        )
        return DecidedRequest(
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
                DecidedProcedure(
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
