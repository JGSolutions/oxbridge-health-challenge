"""Append-only audit trail for submission attempts.

Rejections are recorded before the error leaves the endpoint, so support can
follow the reference on an office's screenshot to the exact attempt.
"""

from uuid import UUID, uuid4

import psycopg
from psycopg.types.json import Jsonb


def record_rejected_submission(
    connection: psycopg.Connection,
    *,
    actor: str,
    office_id: int,
    patient_id: int,
    failure_codes: list[str],
) -> UUID:
    """Record a business-rule rejection and return its support reference."""
    reference = uuid4()
    connection.execute(
        """
        INSERT INTO audit_events (actor, action, request_id, detail)
        VALUES (%s, 'submission.rejected', NULL, %s)
        """,
        (
            actor,
            Jsonb(
                {
                    "correlation_id": str(reference),
                    "office_id": office_id,
                    "patient_id": patient_id,
                    "failure_codes": failure_codes,
                }
            ),
        ),
    )
    connection.commit()
    return reference


def record_review_claimed(
    connection: psycopg.Connection,
    *,
    actor: str,
    request_id: int,
    reviewer_id: int,
) -> None:
    """Record who picked the request up; the claim route commits it."""
    connection.execute(
        """
        INSERT INTO audit_events (actor, action, request_id, detail)
        VALUES (%s, 'review.claimed', %s, %s)
        """,
        (actor, request_id, Jsonb({"reviewer_id": reviewer_id})),
    )


def record_submitted_request(
    connection: psycopg.Connection,
    *,
    actor: str,
    request_id: int,
    office_id: int,
    patient_id: int,
    procedure_count: int,
) -> None:
    """Record an accepted submission; the route commits it with the request."""
    connection.execute(
        """
        INSERT INTO audit_events (actor, action, request_id, detail)
        VALUES (%s, 'request.submitted', %s, %s)
        """,
        (
            actor,
            request_id,
            Jsonb(
                {
                    "office_id": office_id,
                    "patient_id": patient_id,
                    "procedure_count": procedure_count,
                }
            ),
        ),
    )
