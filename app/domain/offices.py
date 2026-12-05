"""An office's own requests, and why each procedure was decided.

Submission is POST-only, so without this projection an office could send a
request and then never learn whether it was claimed, approved or denied. This
is the read side of the same surface, and unlike the member projection it keeps
``denial_reason``: the reason is what tells the office exactly what to fix.

The scope is ``user_offices``. A login may be linked to more than one office,
so the list covers every linked office unless the caller narrows it with
``office_id``; either way the filter is checked against the same links, never
against an id the caller supplies on its own.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime

import psycopg
from fastapi import HTTPException, status
from psycopg.rows import dict_row


@dataclass(frozen=True)
class OfficeProcedure:
    """One procedure line as the submitting office sees it."""

    id: int
    code: str
    units: int
    decision: str | None
    denial_reason: str | None
    decided_at: datetime | None


@dataclass(frozen=True)
class OfficeRequest:
    """A request as the office that submitted it sees it."""

    id: int
    office_id: int
    patient_id: int
    status: str
    diagnosis_code: str
    service_date: date
    clinical_note: str | None
    submitted_at: datetime
    procedures: tuple[OfficeProcedure, ...]


# The join is what scopes the answer: a request belongs to the caller only when
# one of their user_offices rows names its office. A NULL office_id means "all
# my offices", so the same query serves the filtered and unfiltered list.
REQUESTS_QUERY = """
    SELECT
        r.id,
        r.office_id,
        r.patient_id,
        r.status,
        r.diagnosis_icd10,
        r.date_of_service,
        r.clinical_note,
        r.created_at AS submitted_at
    FROM requests r
    JOIN user_offices uo ON uo.office_id = r.office_id
    WHERE uo.user_id = %s
      AND (%s::bigint IS NULL OR r.office_id = %s)
    ORDER BY r.created_at DESC, r.id DESC
"""

REQUEST_QUERY = """
    SELECT
        r.id,
        r.office_id,
        r.patient_id,
        r.status,
        r.diagnosis_icd10,
        r.date_of_service,
        r.clinical_note,
        r.created_at AS submitted_at
    FROM requests r
    JOIN user_offices uo ON uo.office_id = r.office_id
    WHERE uo.user_id = %s AND r.id = %s
"""

# Unlike the member projection, the denial reason and decision time are part of
# what the office needs: the reason says what to correct before resubmitting.
PROCEDURES_QUERY = """
    SELECT request_id, id, code, units, decision, denial_reason, decided_at
    FROM request_procedures
    WHERE request_id = ANY(%s::bigint[])
    ORDER BY id
"""


def require_office_link(connection: psycopg.Connection, *, user_id: int) -> None:
    """Refuse a provider login that is linked to no office.

    Without this the list would be silently empty, which reads as "no requests"
    instead of "your account is misconfigured".
    """
    row = connection.execute(
        "SELECT 1 FROM user_offices WHERE user_id = %s", (user_id,)
    ).fetchone()
    if row is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=(
                "No office is linked to your account; ask an administrator to "
                "add the link."
            ),
        )


def requests_for_offices(
    connection: psycopg.Connection,
    *,
    user_id: int,
    office_id: int | None = None,
) -> list[OfficeRequest]:
    """The caller's offices' requests, newest first, optionally one office."""
    if office_id is not None and not _linked_to(
        connection, user_id=user_id, office_id=office_id
    ):
        # A foreign office answers the same 404 as one that does not exist, so
        # the surface cannot be used to probe for other offices' requests.
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Office not found.",
        )

    with connection.cursor(row_factory=dict_row) as cursor:
        cursor.execute(REQUESTS_QUERY, (user_id, office_id, office_id))
        rows = cursor.fetchall()

    procedures = _procedures_for(connection, [row["id"] for row in rows])
    return [
        _office_request(row, procedures.get(row["id"], ()))
        for row in rows
    ]


def request_for_office(
    connection: psycopg.Connection, *, user_id: int, request_id: int
) -> OfficeRequest:
    """One request belonging to one of the caller's offices."""
    with connection.cursor(row_factory=dict_row) as cursor:
        cursor.execute(REQUEST_QUERY, (user_id, request_id))
        row = cursor.fetchone()

    if row is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Request not found.",
        )

    procedures = _procedures_for(connection, [request_id])
    return _office_request(row, procedures.get(request_id, ()))


def _linked_to(
    connection: psycopg.Connection, *, user_id: int, office_id: int
) -> bool:
    return connection.execute(
        """
        SELECT EXISTS (
            SELECT 1 FROM user_offices
            WHERE user_id = %s AND office_id = %s
        )
        """,
        (user_id, office_id),
    ).fetchone()[0]


def _procedures_for(
    connection: psycopg.Connection, request_ids: list[int]
) -> dict[int, tuple[OfficeProcedure, ...]]:
    """Group the procedures of several requests by the request they belong to."""
    if not request_ids:
        return {}

    with connection.cursor(row_factory=dict_row) as cursor:
        cursor.execute(PROCEDURES_QUERY, (request_ids,))
        rows = cursor.fetchall()

    grouped: dict[int, list[OfficeProcedure]] = {}
    for row in rows:
        grouped.setdefault(row["request_id"], []).append(
            OfficeProcedure(
                id=row["id"],
                code=row["code"],
                units=row["units"],
                decision=row["decision"],
                denial_reason=row["denial_reason"],
                decided_at=row["decided_at"],
            )
        )
    return {request_id: tuple(items) for request_id, items in grouped.items()}


def _office_request(
    row: dict, procedures: tuple[OfficeProcedure, ...]
) -> OfficeRequest:
    return OfficeRequest(
        id=row["id"],
        office_id=row["office_id"],
        patient_id=row["patient_id"],
        status=row["status"],
        diagnosis_code=row["diagnosis_icd10"],
        service_date=row["date_of_service"],
        clinical_note=row["clinical_note"],
        submitted_at=row["submitted_at"],
        procedures=procedures,
    )
