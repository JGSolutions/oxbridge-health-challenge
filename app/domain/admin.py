"""Admin read surface: every request, and the reviewer directory.

Reassignment was the only admin endpoint, and it takes a request id and a
reviewer id that nothing else revealed: an admin needed database access to
find either one. This module answers both questions — which requests exist and
who could take one — so an admin can act from the API alone.

The list and detail carry the names behind the ids (office, patient, assigned
reviewer) because an operations admin picks from them by name, not by number.
The directory carries each reviewer's treating relationships, which is exactly
the set that makes ``reviewer_treats_patient`` refuse a reassignment.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime

import psycopg
from fastapi import HTTPException, status
from psycopg.rows import dict_row

from app.domain.review import PROCEDURE_DETAIL_QUERY, ProcedureDetail

REQUEST_STATUSES = ("PENDING", "IN_REVIEW", "DECIDED")


@dataclass(frozen=True)
class AdminRequestSummary:
    """One row of the admin list: enough to choose a request to open."""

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


@dataclass(frozen=True)
class AdminRequestDetail:
    """One request with everything the review surfaces see, and the names."""

    id: int
    office_id: int
    office_name: str
    patient_id: int
    patient_name: str
    status: str
    diagnosis_code: str
    service_date: date
    clinical_note: str | None
    submitted_at: datetime
    assigned_reviewer_id: int | None
    assigned_reviewer_name: str | None
    procedures: tuple[ProcedureDetail, ...]


@dataclass(frozen=True)
class ReviewerPatient:
    """A patient a reviewer treats, so they cannot review that patient."""

    id: int
    name: str


@dataclass(frozen=True)
class ReviewerDirectoryEntry:
    """A reviewer an admin may assign, with the patients they treat."""

    id: int
    name: str
    patients: tuple[ReviewerPatient, ...] = field(default_factory=tuple)


REQUEST_SELECT = """
    SELECT
        r.id,
        r.office_id,
        o.name AS office_name,
        r.patient_id,
        p.name AS patient_name,
        r.status,
        r.diagnosis_icd10,
        r.date_of_service,
        r.clinical_note,
        r.created_at AS submitted_at,
        r.assigned_reviewer_id,
        rv.name AS assigned_reviewer_name
    FROM requests r
    JOIN offices o ON o.id = r.office_id
    JOIN patients p ON p.id = r.patient_id
    LEFT JOIN reviewers rv ON rv.id = r.assigned_reviewer_id
"""

# A NULL filter means "do not narrow by this column", so the same query serves
# every combination of the three filters instead of six near-copies.
REQUESTS_QUERY = REQUEST_SELECT + """
    WHERE (%s::text IS NULL OR r.status = %s)
      AND (%s::bigint IS NULL OR r.office_id = %s)
      AND (%s::bigint IS NULL OR r.assigned_reviewer_id = %s)
    ORDER BY r.created_at DESC, r.id DESC
"""

REQUEST_QUERY = REQUEST_SELECT + """
    WHERE r.id = %s
"""

# LEFT JOIN keeps a reviewer with no treating relationships in the directory:
# they can take any request, which is exactly who the admin is looking for.
REVIEWERS_QUERY = """
    SELECT
        rv.id,
        rv.name,
        p.id AS patient_id,
        p.name AS patient_name
    FROM reviewers rv
    LEFT JOIN reviewer_patients rp ON rp.reviewer_id = rv.id
    LEFT JOIN patients p ON p.id = rp.patient_id
    ORDER BY rv.name, p.name
"""


def list_requests(
    connection: psycopg.Connection,
    *,
    status_filter: str | None = None,
    office_id: int | None = None,
    reviewer_id: int | None = None,
) -> list[AdminRequestSummary]:
    """Every request, newest first, optionally narrowed by any of the filters."""
    with connection.cursor(row_factory=dict_row) as cursor:
        cursor.execute(
            REQUESTS_QUERY,
            (
                status_filter,
                status_filter,
                office_id,
                office_id,
                reviewer_id,
                reviewer_id,
            ),
        )
        rows = cursor.fetchall()

    return [_summary(row) for row in rows]


def request_detail(
    connection: psycopg.Connection, *, request_id: int
) -> AdminRequestDetail:
    """One request and its procedures; 404 when it does not exist."""
    with connection.cursor(row_factory=dict_row) as cursor:
        cursor.execute(REQUEST_QUERY, (request_id,))
        row = cursor.fetchone()
        if row is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Request not found.",
            )

        cursor.execute(PROCEDURE_DETAIL_QUERY, (request_id,))
        procedure_rows = cursor.fetchall()

    return AdminRequestDetail(
        id=row["id"],
        office_id=row["office_id"],
        office_name=row["office_name"],
        patient_id=row["patient_id"],
        patient_name=row["patient_name"],
        status=row["status"],
        diagnosis_code=row["diagnosis_icd10"],
        service_date=row["date_of_service"],
        clinical_note=row["clinical_note"],
        submitted_at=row["submitted_at"],
        assigned_reviewer_id=row["assigned_reviewer_id"],
        assigned_reviewer_name=row["assigned_reviewer_name"],
        procedures=tuple(ProcedureDetail(**procedure) for procedure in procedure_rows),
    )


def reviewer_directory(
    connection: psycopg.Connection,
) -> list[ReviewerDirectoryEntry]:
    """Every reviewer, with the patients they treat (usually none)."""
    with connection.cursor(row_factory=dict_row) as cursor:
        cursor.execute(REVIEWERS_QUERY)
        rows = cursor.fetchall()

    reviewers: dict[int, list[ReviewerPatient]] = {}
    names: dict[int, str] = {}
    for row in rows:
        names[row["id"]] = row["name"]
        patients = reviewers.setdefault(row["id"], [])
        if row["patient_id"] is not None:
            patients.append(
                ReviewerPatient(id=row["patient_id"], name=row["patient_name"])
            )

    return tuple(
        ReviewerDirectoryEntry(
            id=reviewer_id,
            name=name,
            patients=tuple(reviewers[reviewer_id]),
        )
        for reviewer_id, name in names.items()
    )


def _summary(row: dict) -> AdminRequestSummary:
    return AdminRequestSummary(
        id=row["id"],
        office_id=row["office_id"],
        office_name=row["office_name"],
        patient_id=row["patient_id"],
        patient_name=row["patient_name"],
        status=row["status"],
        diagnosis_code=row["diagnosis_icd10"],
        service_date=row["date_of_service"],
        submitted_at=row["submitted_at"],
        assigned_reviewer_id=row["assigned_reviewer_id"],
        assigned_reviewer_name=row["assigned_reviewer_name"],
    )
