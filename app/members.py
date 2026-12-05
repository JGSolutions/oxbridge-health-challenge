"""Member API surface: patients looking at their own prior-authorization requests.

A member sees their own requests and whether each procedure was approved. Clinical
notes and reviewer reasoning are internal, so this module never selects them --
what is not in the query cannot leak through the response, and a later change to
reviewer tables cannot quietly widen what a patient sees.
"""

from datetime import date, datetime
from typing import Literal
from uuid import UUID

import psycopg
from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel

from app.auth import DemoIdentity, get_demo_identity, registered_actor_id
from app.config import DATABASE_DSN

router = APIRouter(prefix="/members/me", tags=["member"])


class MemberProcedureStatus(BaseModel):
    code_system: str
    procedure_code: str
    units: int
    outcome: Literal["approved", "denied", "pending"]
    decided_at: datetime | None


class MemberAuthorizationRequest(BaseModel):
    id: UUID
    status: str
    submitted_at: datetime
    service_date: date
    diagnosis_code: str
    procedures: list[MemberProcedureStatus]


# No clinical_note, no denial_reason, no reviewer identity: those are internal.
MEMBER_REQUESTS_QUERY = """
    SELECT
        ar.id,
        ar.status,
        ar.submitted_at,
        ar.service_date,
        ar.diagnosis_code,
        rp.code_system,
        rp.procedure_code,
        rp.units,
        pd.outcome,
        pd.decided_at
    FROM authorization_requests ar
    JOIN patients m ON m.id = ar.member_id
    JOIN request_procedures rp ON rp.authorization_request_id = ar.id
    LEFT JOIN procedure_decisions pd ON pd.request_procedure_id = rp.id
    WHERE m.actor_id = %s
    ORDER BY ar.submitted_at DESC, ar.id, rp.line_number
"""


def _member_id_for_actor(connection: psycopg.Connection, actor_id: UUID) -> UUID:
    row = connection.execute(
        "SELECT id FROM patients WHERE actor_id = %s", (actor_id,)
    ).fetchone()
    if row is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=(
                "No member record is linked to your account; ask support to check "
                "your portal access."
            ),
        )
    return row[0]


def _member_requests(
    connection: psycopg.Connection, actor_id: UUID
) -> list[MemberAuthorizationRequest]:
    """Collapse the request X procedure join into one entry per request."""
    requests: dict[UUID, MemberAuthorizationRequest] = {}
    for (
        request_id,
        request_status,
        submitted_at,
        service_date,
        diagnosis_code,
        code_system,
        procedure_code,
        units,
        outcome,
        decided_at,
    ) in connection.execute(MEMBER_REQUESTS_QUERY, (actor_id,)).fetchall():
        request = requests.get(request_id)
        if request is None:
            request = MemberAuthorizationRequest(
                id=request_id,
                status=request_status,
                submitted_at=submitted_at,
                service_date=service_date,
                diagnosis_code=diagnosis_code,
                procedures=[],
            )
            requests[request_id] = request
        request.procedures.append(
            MemberProcedureStatus(
                code_system=code_system,
                procedure_code=procedure_code,
                units=units,
                outcome=outcome or "pending",
                decided_at=decided_at,
            )
        )

    return list(requests.values())


@router.get("/requests", response_model=list[MemberAuthorizationRequest])
def list_my_requests(
    identity: DemoIdentity = Depends(get_demo_identity),
) -> list[MemberAuthorizationRequest]:
    """List your own prior-authorization requests and each procedure's outcome."""
    if identity.role != "member":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only member callers may list their own requests",
        )

    try:
        with psycopg.connect(DATABASE_DSN, connect_timeout=2) as connection:
            actor_id = registered_actor_id(connection, identity)
            _member_id_for_actor(connection, actor_id)
            return _member_requests(connection, actor_id)
    except psycopg.OperationalError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database unavailable",
        ) from exc
