"""A member's own requests, and how each procedure was decided.

A member may see their own requests and whether each procedure was approved.
That is the whole surface, so it has its own projection instead of reusing
:class:`app.domain.review.RequestDetail`: those records carry ``clinical_note``
and ``denial_reason``, and the reviewer's reasoning is internal. Keeping the
withheld fields out of the query and the record, rather than out of a response
model, means a later field added to the reviewer detail cannot arrive here by
accident.

The scope is ``user_patients``: the caller's login names one patient, so "my
requests" is answered from the account, never from an id in the query string.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime

import psycopg
from fastapi import HTTPException, status
from psycopg.rows import dict_row


@dataclass(frozen=True)
class MemberProcedure:
    """One procedure line as a member sees it: what was decided, not why."""

    id: int
    code: str
    units: int
    decision: str | None


@dataclass(frozen=True)
class MemberRequest:
    """A request as its patient sees it.

    No clinical note, no denial reason, no reviewer and no assignment: none of
    those are the member's to read.
    """

    id: int
    status: str
    diagnosis_code: str
    service_date: date
    submitted_at: datetime
    procedures: tuple[MemberProcedure, ...]


# The join is what scopes the answer: a request is the member's only when the
# caller's user_patients row names its patient.
REQUESTS_QUERY = """
    SELECT
        r.id,
        r.status,
        r.diagnosis_icd10,
        r.date_of_service,
        r.created_at AS submitted_at
    FROM requests r
    JOIN user_patients up ON up.patient_id = r.patient_id
    WHERE up.user_id = %s
    ORDER BY r.created_at DESC, r.id DESC
"""

REQUEST_QUERY = """
    SELECT
        r.id,
        r.status,
        r.diagnosis_icd10,
        r.date_of_service,
        r.created_at AS submitted_at
    FROM requests r
    JOIN user_patients up ON up.patient_id = r.patient_id
    WHERE up.user_id = %s AND r.id = %s
"""

# decision is selected and nothing else from the decision: the reason stays
# behind.
PROCEDURES_QUERY = """
    SELECT request_id, id, code, units, decision
    FROM request_procedures
    WHERE request_id = ANY(%s::bigint[])
    ORDER BY id
"""


def require_patient_link(connection: psycopg.Connection, *, user_id: int) -> None:
    """Refuse a member login that is not linked to a patient record.

    Without this the list would be silently empty, which reads as "no
    requests" instead of "your account is misconfigured".
    """
    row = connection.execute(
        "SELECT 1 FROM user_patients WHERE user_id = %s", (user_id,)
    ).fetchone()
    if row is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=(
                "No patient record is linked to your account; ask support to "
                "check your access."
            ),
        )


def requests_for_member(
    connection: psycopg.Connection, *, user_id: int
) -> list[MemberRequest]:
    """The caller's own requests, newest first."""
    with connection.cursor(row_factory=dict_row) as cursor:
        cursor.execute(REQUESTS_QUERY, (user_id,))
        rows = cursor.fetchall()

    procedures = _procedures_for(connection, [row["id"] for row in rows])
    return [
        _member_request(row, procedures.get(row["id"], ()))
        for row in rows
    ]


def request_for_member(
    connection: psycopg.Connection, *, user_id: int, request_id: int
) -> MemberRequest:
    """One of the caller's own requests.

    A request belonging to another patient answers the same 404 as one that
    does not exist, so the surface cannot be used to probe for ids.
    """
    with connection.cursor(row_factory=dict_row) as cursor:
        cursor.execute(REQUEST_QUERY, (user_id, request_id))
        row = cursor.fetchone()

    if row is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Request not found.",
        )

    procedures = _procedures_for(connection, [request_id])
    return _member_request(row, procedures.get(request_id, ()))


def _procedures_for(
    connection: psycopg.Connection, request_ids: list[int]
) -> dict[int, tuple[MemberProcedure, ...]]:
    """Group the procedures of several requests by the request they belong to."""
    if not request_ids:
        return {}

    with connection.cursor(row_factory=dict_row) as cursor:
        cursor.execute(PROCEDURES_QUERY, (request_ids,))
        rows = cursor.fetchall()

    grouped: dict[int, list[MemberProcedure]] = {}
    for row in rows:
        grouped.setdefault(row["request_id"], []).append(
            MemberProcedure(
                id=row["id"],
                code=row["code"],
                units=row["units"],
                decision=row["decision"],
            )
        )
    return {request_id: tuple(items) for request_id, items in grouped.items()}


def _member_request(
    row: dict, procedures: tuple[MemberProcedure, ...]
) -> MemberRequest:
    return MemberRequest(
        id=row["id"],
        status=row["status"],
        diagnosis_code=row["diagnosis_icd10"],
        service_date=row["date_of_service"],
        submitted_at=row["submitted_at"],
        procedures=procedures,
    )
