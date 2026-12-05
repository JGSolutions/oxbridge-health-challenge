"""Queue selection and claim rules for reviewers.

A reviewer may pick up an unassigned request unless they treat the patient.
Once claimed, the request stays with that reviewer until they decide it or an
admin reassigns it; reviewers cannot release it themselves.
"""

from typing import Any

import psycopg
from fastapi import HTTPException, status

from app.domain.audit import record_review_claimed

QUEUE_QUERY = """
    SELECT
        r.id,
        r.office_id,
        r.patient_id,
        r.diagnosis_icd10,
        r.date_of_service,
        r.created_at AS submitted_at
    FROM requests r
    WHERE r.status = 'PENDING'
      AND r.assigned_reviewer_id IS NULL
      AND NOT EXISTS (
          SELECT 1
          FROM reviewer_patients rp
          WHERE rp.reviewer_id = %s
            AND rp.patient_id = r.patient_id
      )
    ORDER BY r.created_at, r.id
"""

DETAIL_QUERY = """
    SELECT
        r.id,
        r.office_id,
        r.patient_id,
        r.status,
        r.diagnosis_icd10,
        r.date_of_service,
        r.clinical_note,
        r.created_at AS submitted_at,
        r.assigned_reviewer_id
    FROM requests r
    WHERE r.id = %s
"""


def reviewer_id_for_user(connection: psycopg.Connection, *, user_id: int) -> int:
    """Map a reviewer login to the reviewer profile it decides as."""
    row = connection.execute(
        "SELECT reviewer_id FROM user_reviewers WHERE user_id = %s", (user_id,)
    ).fetchone()
    if row is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=(
                "No reviewer profile is linked to your account; ask support to "
                "check your access."
            ),
        )
    return row[0]


def queue_for_reviewer(
    connection: psycopg.Connection, *, reviewer_id: int
) -> list[tuple[Any, ...]]:
    """New requests, oldest first, excluding patients this reviewer treats."""
    return connection.execute(QUEUE_QUERY, (reviewer_id,)).fetchall()


def reviewer_treats_patient(
    connection: psycopg.Connection, *, reviewer_id: int, patient_id: int
) -> bool:
    return connection.execute(
        """
        SELECT EXISTS (
            SELECT 1 FROM reviewer_patients
            WHERE reviewer_id = %s AND patient_id = %s
        )
        """,
        (reviewer_id, patient_id),
    ).fetchone()[0]


def claim_request(
    connection: psycopg.Connection,
    *,
    reviewer_id: int,
    actor: str,
    request_id: int,
) -> tuple[tuple[Any, ...], list[tuple[Any, ...]]]:
    """Claim one request for this reviewer; repeat claims are idempotent."""
    row = connection.execute(
        """
        SELECT patient_id, status, assigned_reviewer_id
        FROM requests
        WHERE id = %s
        FOR UPDATE
        """,
        (request_id,),
    ).fetchone()
    if row is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Request not found.",
        )

    patient_id, request_status, assigned_reviewer_id = row

    if assigned_reviewer_id == reviewer_id:
        if request_status == "IN_REVIEW":
            return _detail(connection, request_id)
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="This request is already assigned to you and is no longer open.",
        )

    if assigned_reviewer_id is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                "Another reviewer already picked this request up; it is theirs "
                "until they decide or an admin reassigns it."
            ),
        )

    if request_status != "PENDING":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="This request is not waiting in the queue.",
        )

    if reviewer_treats_patient(
        connection, reviewer_id=reviewer_id, patient_id=patient_id
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=(
                "You treat this patient and must not review their request; "
                "another reviewer must decide it."
            ),
        )

    updated = connection.execute(
        """
        UPDATE requests
        SET assigned_reviewer_id = %s, status = 'IN_REVIEW'
        WHERE id = %s
        RETURNING id
        """,
        (reviewer_id, request_id),
    ).fetchone()
    if updated is None:
        raise RuntimeError("claim update returned no row")

    record_review_claimed(
        connection, actor=actor, request_id=request_id, reviewer_id=reviewer_id
    )
    return _detail(connection, request_id)


def _detail(
    connection: psycopg.Connection, request_id: int
) -> tuple[tuple[Any, ...], list[tuple[Any, ...]]]:
    request_row = connection.execute(DETAIL_QUERY, (request_id,)).fetchone()
    if request_row is None:
        raise RuntimeError("request detail query returned no row")
    procedure_rows = connection.execute(
        """
        SELECT id, code, units
        FROM request_procedures
        WHERE request_id = %s
        ORDER BY id
        """,
        (request_id,),
    ).fetchall()
    return request_row, procedure_rows
