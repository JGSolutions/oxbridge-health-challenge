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
from app.domain import access, notifications, review

router = APIRouter(prefix="/reviewer", tags=["reviewer"])


class QueueItem(BaseModel):
    """Response models read ``review.RequestDetail`` and its siblings directly,
    so a field added to the domain record arrives here without a re-mapping."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    office_id: int
    patient_id: int
    diagnosis_code: str
    service_date: date
    submitted_at: datetime


class ClaimedProcedure(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    code: str
    units: int


class ClaimedRequest(BaseModel):
    model_config = ConfigDict(from_attributes=True)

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
    model_config = ConfigDict(from_attributes=True)

    id: int
    code: str
    units: int
    decision: str
    denial_reason: str | None
    decided_at: datetime


class DecidedRequest(BaseModel):
    model_config = ConfigDict(from_attributes=True)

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


def _reviewer_caller(
    connection: psycopg.Connection, identity: Identity, denied: str
) -> tuple[access.Caller, int]:
    """Resolve the caller and the reviewer profile they decide as.

    Every reviewer endpoint needs both, and the pair must come from one lookup
    so a surface cannot act as a reviewer it is not linked to.
    """
    caller = access.require_caller(
        connection, identity, role="reviewer", denied=denied
    )
    reviewer_id = review.reviewer_id_for_user(connection, user_id=caller.user_id)
    return caller, reviewer_id


@router.get("/queue", response_model=list[QueueItem])
def list_queue(identity: Identity = Depends(get_identity)) -> list[QueueItem]:
    """List new requests this reviewer may pick up, oldest first."""
    try:
        with connect() as connection:
            _, reviewer_id = _reviewer_caller(
                connection,
                identity,
                "Only reviewer callers may list the review queue",
            )
            return [
                QueueItem.model_validate(entry)
                for entry in review.queue_for_reviewer(
                    connection, reviewer_id=reviewer_id
                )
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
    try:
        with connect() as connection:
            caller, reviewer_id = _reviewer_caller(
                connection,
                identity,
                "Only reviewer callers may pick up requests",
            )
            detail = review.claim_request(
                connection,
                reviewer_id=reviewer_id,
                actor=caller.subject,
                request_id=request_id,
            )
            return ClaimedRequest.model_validate(detail)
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
    try:
        with connect() as connection:
            caller, reviewer_id = _reviewer_caller(
                connection,
                identity,
                "Only reviewer callers may decide requests",
            )
            detail = review.decide_request(
                connection,
                reviewer_id=reviewer_id,
                actor=caller.subject,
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
            notifications.decision_event(detail),
        )
        return DecidedRequest.model_validate(detail)
    except psycopg.OperationalError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database unavailable",
        ) from exc
