"""Member surface: a patient's own requests and how each procedure was decided.

A member may see their own requests and whether each procedure was approved,
and nothing more. The response models below are that whole list of fields, and
they are built from :mod:`app.domain.member`, which never reads the clinical
note or the denial reason in the first place.
"""

from datetime import date, datetime

import psycopg
from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, ConfigDict

from app.auth import Identity, get_identity
from app.db import connect
from app.domain import access, member

router = APIRouter(prefix="/member", tags=["member"])


class MemberProcedureResponse(BaseModel):
    """A procedure line: the decision, not the reasoning behind it."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    code: str
    units: int
    decision: str | None


class MemberRequestResponse(BaseModel):
    """One of the caller's requests, as a patient may see it."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    status: str
    diagnosis_code: str
    service_date: date
    submitted_at: datetime
    procedures: list[MemberProcedureResponse]


def _member_caller(
    connection: psycopg.Connection, identity: Identity
) -> access.Caller:
    """Resolve the caller and confirm their login is scoped to a patient."""
    caller = access.require_caller(
        connection,
        identity,
        role="member",
        denied="Only member callers may see their own requests",
    )
    member.require_patient_link(connection, user_id=caller.user_id)
    return caller


@router.get("/requests", response_model=list[MemberRequestResponse])
def list_my_requests(
    identity: Identity = Depends(get_identity),
) -> list[MemberRequestResponse]:
    """Return the requests that belong to the member who is calling.

    A member login is linked to exactly one patient in the ``user_patients``
    table. This endpoint looks that patient up from who is calling, so a member
    never sends a patient id and cannot ask for another patient's requests by
    changing one. Requests are returned newest first.
    """
    try:
        with connect() as connection:
            caller = _member_caller(connection, identity)
            return [
                MemberRequestResponse.model_validate(entry)
                for entry in member.requests_for_member(
                    connection, user_id=caller.user_id
                )
            ]
    except psycopg.OperationalError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database unavailable",
        ) from exc


@router.get("/requests/{request_id}", response_model=MemberRequestResponse)
def get_my_request(
    request_id: int,
    identity: Identity = Depends(get_identity),
) -> MemberRequestResponse:
    """Read one of the caller's requests; another patient's answers 404."""
    try:
        with connect() as connection:
            caller = _member_caller(connection, identity)
            detail = member.request_for_member(
                connection,
                user_id=caller.user_id,
                request_id=request_id,
            )
            return MemberRequestResponse.model_validate(detail)
    except psycopg.OperationalError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database unavailable",
        ) from exc
