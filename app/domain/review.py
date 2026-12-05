"""Queue, claim, and final decision rules for reviewers.

A reviewer may pick up an unassigned request unless they treat the patient.
Once claimed, the request stays with that reviewer until they decide it or an
admin reassigns it; reviewers cannot release it themselves. A decision covers
every procedure at once and is final.

These functions return :class:`RequestDetail` rather than raw rows. A field
added to the detail query is then one dataclass field away, instead of a
positional index that three route modules and the webhook builder each have to
re-count.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime

import psycopg
from fastapi import HTTPException, status
from psycopg.rows import dict_row

from app.domain.audit import set_audit_context


@dataclass(frozen=True)
class ProcedureDetail:
    """One procedure line, as every detail response returns it."""

    id: int
    code: str
    units: int
    decision: str | None
    denial_reason: str | None
    decided_at: datetime | None


@dataclass(frozen=True)
class RequestDetail:
    """A request, as every surface returns it.

    Field names match the response models in ``app/requests``,
    ``app/reviewer`` and ``app/admin``, so one mapping serves all three.
    """

    id: int
    office_id: int
    patient_id: int
    status: str
    diagnosis_code: str
    service_date: date
    clinical_note: str | None
    submitted_at: datetime
    assigned_reviewer_id: int | None
    procedures: tuple[ProcedureDetail, ...]


@dataclass(frozen=True)
class QueueEntry:
    """The part of a pending request the queue lists."""

    id: int
    office_id: int
    patient_id: int
    diagnosis_code: str
    service_date: date
    submitted_at: datetime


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

# The column names here are ProcedureDetail's field names, so a row converts
# with ProcedureDetail(**row) and a rename fails loudly instead of shifting.
PROCEDURE_DETAIL_QUERY = """
    SELECT id, code, units, decision, denial_reason, decided_at
    FROM request_procedures
    WHERE request_id = %s
    ORDER BY id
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
) -> list[QueueEntry]:
    """New requests, oldest first, excluding patients this reviewer treats."""
    with connection.cursor(row_factory=dict_row) as cursor:
        cursor.execute(QUEUE_QUERY, (reviewer_id,))
        rows = cursor.fetchall()

    return [
        QueueEntry(
            id=row["id"],
            office_id=row["office_id"],
            patient_id=row["patient_id"],
            diagnosis_code=row["diagnosis_icd10"],
            service_date=row["date_of_service"],
            submitted_at=row["submitted_at"],
        )
        for row in rows
    ]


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
) -> RequestDetail:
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

    if assigned_reviewer_id is not None and assigned_reviewer_id != reviewer_id:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                "Another reviewer already picked this request up; it is theirs "
                "until they decide or an admin reassigns it."
            ),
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

    if assigned_reviewer_id == reviewer_id:
        if request_status == "IN_REVIEW":
            return _detail(connection, request_id)
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="This request is already assigned to you and is no longer open.",
        )

    if request_status != "PENDING":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="This request is not waiting in the queue.",
        )

    set_audit_context(connection, actor=actor, action="review.claimed")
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

    return _detail(connection, request_id)


def _decision_error(field: str, code: str, message: str) -> dict[str, str]:
    return {"field": field, "code": code, "message": message}


def _decision_rejection(errors: list[dict[str, str]]) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        detail={
            "message": "Decide every procedure at once; correct the listed issues.",
            "errors": errors,
        },
    )


def decide_request(
    connection: psycopg.Connection,
    *,
    reviewer_id: int,
    actor: str,
    request_id: int,
    decisions: list[tuple[int, str, str | None]],
) -> RequestDetail:
    """Approve or deny every procedure in one final decision."""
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

    if request_status == "DECIDED":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="This request is already decided; decisions are final.",
        )

    if assigned_reviewer_id is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Claim this request before deciding it.",
        )

    if assigned_reviewer_id != reviewer_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only the reviewer this request is assigned to may decide it.",
        )

    if request_status != "IN_REVIEW":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="This request must be claimed before it can be decided.",
        )

    if reviewer_treats_patient(
        connection, reviewer_id=reviewer_id, patient_id=patient_id
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=(
                "You treat this patient and must not decide their request; "
                "another reviewer must decide it."
            ),
        )

    with connection.cursor(row_factory=dict_row) as cursor:
        cursor.execute(
            """
            SELECT id, code, units
            FROM request_procedures
            WHERE request_id = %s
            ORDER BY id
            FOR UPDATE
            """,
            (request_id,),
        )
        existing_ids = {procedure["id"] for procedure in cursor.fetchall()}

    decision_by_id: dict[int, tuple[str, str | None, int]] = {}
    errors: list[dict[str, str]] = []
    for index, (procedure_id, decision, reason) in enumerate(decisions):
        if procedure_id in decision_by_id:
            errors.append(
                _decision_error(
                    f"procedures[{index}].procedure_id",
                    "procedure_decided_twice",
                    f"List procedure {procedure_id} only once; the whole "
                    "request is decided at once.",
                )
            )
            continue
        decision_by_id[procedure_id] = (decision, reason, index)

    for procedure_id in sorted(existing_ids - decision_by_id.keys()):
        errors.append(
            _decision_error(
                "procedures",
                "procedure_decision_missing",
                f"Add a decision for procedure {procedure_id}; every "
                "procedure must be decided in the same request.",
            )
        )

    for procedure_id in sorted(decision_by_id.keys() - existing_ids):
        _, _, index = decision_by_id[procedure_id]
        errors.append(
            _decision_error(
                f"procedures[{index}].procedure_id",
                "procedure_not_in_request",
                f"Procedure {procedure_id} is not part of this request.",
            )
        )

    for procedure_id, (decision, reason, index) in decision_by_id.items():
        if procedure_id not in existing_ids:
            continue
        if decision not in {"APPROVED", "DENIED"}:
            errors.append(
                _decision_error(
                    f"procedures[{index}].decision",
                    "decision_not_supported",
                    "Use APPROVED or DENIED for each procedure.",
                )
            )
        elif decision == "DENIED" and not reason:
            errors.append(
                _decision_error(
                    f"procedures[{index}].reason",
                    "denial_reason_required",
                    f"A denial for procedure {procedure_id} needs a reason "
                    "so the office knows what to fix.",
                )
            )

    if errors:
        raise _decision_rejection(errors)

    set_audit_context(connection, actor=actor)
    normalised = [
        (
            procedure_id,
            decision,
            reason if decision == "DENIED" else None,
        )
        for procedure_id, (decision, reason, _) in decision_by_id.items()
    ]

    for procedure_id, decision, reason in normalised:
        updated = connection.execute(
            """
            UPDATE request_procedures
            SET decision = %s,
                denial_reason = %s,
                decided_by = %s,
                decided_at = now()
            WHERE id = %s AND request_id = %s
            RETURNING id
            """,
            (decision, reason, reviewer_id, procedure_id, request_id),
        ).fetchone()
        if updated is None:
            raise RuntimeError("procedure decision update returned no row")

    finalised = connection.execute(
        """
        UPDATE requests
        SET status = 'DECIDED'
        WHERE id = %s
          AND status = 'IN_REVIEW'
          AND assigned_reviewer_id = %s
        RETURNING id
        """,
        (request_id, reviewer_id),
    ).fetchone()
    if finalised is None:
        raise RuntimeError("request decision update returned no row")

    return _detail(connection, request_id)


def reassign_request(
    connection: psycopg.Connection,
    *,
    actor: str,
    request_id: int,
    reviewer_id: int,
) -> RequestDetail:
    """Admin handoff; records from/to/status and when via the audit trigger."""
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

    patient_id, request_status, current_reviewer_id = row

    if request_status == "DECIDED":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="This request is already decided; decisions are final.",
        )

    if current_reviewer_id == reviewer_id:
        return _detail(connection, request_id)

    target = connection.execute(
        "SELECT id FROM reviewers WHERE id = %s", (reviewer_id,)
    ).fetchone()
    if target is None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=(
                f"Reviewer {reviewer_id} does not exist; choose an existing "
                "reviewer."
            ),
        )

    if reviewer_treats_patient(
        connection, reviewer_id=reviewer_id, patient_id=patient_id
    ):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=(
                "That reviewer treats this patient and must not review their "
                "request; assign someone else."
            ),
        )

    set_audit_context(connection, actor=actor, action="review.reassigned")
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
        raise RuntimeError("admin reassignment update returned no row")

    return _detail(connection, request_id)


def _detail(connection: psycopg.Connection, request_id: int) -> RequestDetail:
    """Read one request and its procedures back in response shape."""
    with connection.cursor(row_factory=dict_row) as cursor:
        cursor.execute(DETAIL_QUERY, (request_id,))
        request_row = cursor.fetchone()
        if request_row is None:
            raise RuntimeError("request detail query returned no row")

        cursor.execute(PROCEDURE_DETAIL_QUERY, (request_id,))
        procedure_rows = cursor.fetchall()

    return RequestDetail(
        id=request_row["id"],
        office_id=request_row["office_id"],
        patient_id=request_row["patient_id"],
        status=request_row["status"],
        diagnosis_code=request_row["diagnosis_icd10"],
        service_date=request_row["date_of_service"],
        clinical_note=request_row["clinical_note"],
        submitted_at=request_row["submitted_at"],
        assigned_reviewer_id=request_row["assigned_reviewer_id"],
        procedures=tuple(ProcedureDetail(**row) for row in procedure_rows),
    )
