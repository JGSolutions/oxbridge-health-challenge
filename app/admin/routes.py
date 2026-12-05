"""Admin surface: seeing every request, and reassigning one to a reviewer."""

from datetime import date, datetime
from typing import Literal

import psycopg
from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import AliasChoices, BaseModel, ConfigDict, Field

from app.auth import Identity, get_identity
from app.db import connect
from app.domain import access, admin, review

router = APIRouter(prefix="/admin", tags=["admin"])

StatusFilter = Literal["PENDING", "IN_REVIEW", "DECIDED"]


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


class AdminRequestSummary(BaseModel):
    """One row of the admin list, with the names behind the ids."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    office_id: int
    office_name: str
    patient_id: int
    patient_name: str
    status: str
    diagnosis_code: str
    service_date: date
    submitted_at: datetime
    assigned_reviewer_id: int | None
    assigned_reviewer_name: str | None


class AdminRequestDetail(AdminRequest):
    """A request with everything the review surfaces see, and the names.

    An admin operates on patient data, so the clinical note and each procedure's
    denial reason are part of the detail rather than withheld.
    """

    office_name: str
    patient_name: str
    assigned_reviewer_name: str | None


class AdminReviewerPatient(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str


class AdminReviewerSummary(BaseModel):
    """A reviewer to assign, plus every patient they treat.

    ``patients`` is the list that makes ``reviewer_treats_patient`` refuse a
    reassignment; an empty list means this reviewer can take any patient.
    """

    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    patients: list[AdminReviewerPatient]


def _admin_caller(
    connection: psycopg.Connection, identity: Identity, denied: str
) -> access.Caller:
    return access.require_caller(
        connection, identity, role="admin", denied=denied
    )


@router.get("/requests", response_model=list[AdminRequestSummary])
def list_requests(
    status_filter: StatusFilter | None = Query(default=None, alias="status"),
    office_id: int | None = Query(default=None, ge=1),
    reviewer_id: int | None = Query(default=None, ge=1),
    identity: Identity = Depends(get_identity),
) -> list[AdminRequestSummary]:
    """Every request, newest first, optionally narrowed by status, office or
    assigned reviewer. Filters combine, so an admin can ask "what is Robin
    still holding?"."""
    try:
        with connect() as connection:
            _admin_caller(
                connection,
                identity,
                "Only admin callers may list requests",
            )
            return [
                AdminRequestSummary.model_validate(entry)
                for entry in admin.list_requests(
                    connection,
                    status_filter=status_filter,
                    office_id=office_id,
                    reviewer_id=reviewer_id,
                )
            ]
    except psycopg.OperationalError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database unavailable",
        ) from exc


@router.get("/requests/{request_id}", response_model=AdminRequestDetail)
def get_request(
    request_id: int,
    identity: Identity = Depends(get_identity),
) -> AdminRequestDetail:
    """One request and its procedures, with office, patient and reviewer names."""
    try:
        with connect() as connection:
            _admin_caller(
                connection,
                identity,
                "Only admin callers may read requests",
            )
            detail = admin.request_detail(
                connection, request_id=request_id
            )
            return AdminRequestDetail.model_validate(detail)
    except psycopg.OperationalError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database unavailable",
        ) from exc


@router.get("/reviewers", response_model=list[AdminReviewerSummary])
def list_reviewers(
    identity: Identity = Depends(get_identity),
) -> list[AdminReviewerSummary]:
    """Every reviewer and the patients they treat, for choosing a reassignment.

    A reviewer whose ``patients`` includes the request's patient will be refused
    with 422, so this is where an admin checks before calling reassign.
    """
    try:
        with connect() as connection:
            _admin_caller(
                connection,
                identity,
                "Only admin callers may list reviewers",
            )
            return [
                AdminReviewerSummary.model_validate(entry)
                for entry in admin.reviewer_directory(connection)
            ]
    except psycopg.OperationalError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database unavailable",
        ) from exc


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
            caller = _admin_caller(
                connection,
                identity,
                "Only admin callers may reassign requests",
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
