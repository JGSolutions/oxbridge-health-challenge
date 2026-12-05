"""Provider-office API surface: submitting prior-authorization requests.

Provider offices submit requests for their own patients only. A request covers
one or more procedures (CPT or HCPCS, each with units), an ICD-10 diagnosis, the
planned service date, and an optional clinical note.

Everything an office can get wrong is answered with the shared actionable
envelope from :mod:`app.errors`: what field, what code, and what to change.
"""

import re
from datetime import date, datetime, timezone as dt_timezone
from typing import Any, Literal, NoReturn, TypeVar
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import psycopg
from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, ConfigDict, Field, ValidationInfo, field_validator
from psycopg.types.json import Jsonb

from app.auth import DemoIdentity, get_demo_identity, registered_actor_id
from app.config import DATABASE_DSN
from app.errors import FIELD_HINTS, GENERAL_REJECTION_MESSAGE, api_error, rejection

router = APIRouter(tags=["authorization requests"])

RowT = TypeVar("RowT")

# CPT is four digits plus a category character (97110, 0001U, 99213);
# HCPCS Level II is a letter plus four digits (J9035, G0480).
PROCEDURE_CODE_FORMATS = {
    "CPT": re.compile(r"[0-9]{4}[0-9A-Z]"),
    "HCPCS": re.compile(r"[A-Z][0-9]{4}"),
}

MAX_UNITS_PER_PROCEDURE = 30


class ProcedureInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    code_system: Literal["CPT", "HCPCS"]
    procedure_code: str = Field(min_length=1, max_length=32)
    units: int = Field(ge=1, le=MAX_UNITS_PER_PROCEDURE)

    @field_validator("procedure_code")
    @classmethod
    def procedure_code_must_match_code_system(cls, value: str, info: ValidationInfo) -> str:
        value = value.strip().upper()
        if not value:
            raise ValueError(FIELD_HINTS["procedure_code"])
        pattern = PROCEDURE_CODE_FORMATS.get(info.data.get("code_system", ""))
        if pattern is not None and not pattern.fullmatch(value):
            code_system = info.data["code_system"]
            if code_system == "CPT":
                example = "CPT codes are five characters, such as 97110."
            else:
                example = "HCPCS codes are a letter plus four digits, such as J9035."
            raise ValueError(f"'{value}' is not a {code_system} code; {example}")
        return value


class AuthorizationRequestInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    practice_id: UUID
    member_number: str = Field(min_length=1, max_length=100)
    diagnosis_code: str = Field(min_length=1, max_length=16)
    service_date: date
    clinical_note: str | None = Field(default=None, max_length=100_000)
    procedures: list[ProcedureInput] = Field(min_length=1)

    @field_validator("member_number")
    @classmethod
    def member_number_must_not_be_blank(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError(FIELD_HINTS["member_number"])
        return value

    @field_validator("diagnosis_code")
    @classmethod
    def diagnosis_code_must_match_icd10_format(cls, value: str) -> str:
        value = value.strip().upper()
        if not re.fullmatch(r"[A-Z][0-9][A-Z0-9](?:\.[A-Z0-9]{1,4})?", value):
            raise ValueError("diagnosis_code must use ICD-10 format, such as M54.50 or S83.511A.")
        return value


class ProcedureResponse(BaseModel):
    id: UUID
    code_system: str
    procedure_code: str
    units: int


class AuthorizationRequestResponse(BaseModel):
    id: UUID
    status: str
    submitted_at: datetime
    service_date: date
    diagnosis_code: str
    procedures: list[ProcedureResponse]


class SubmittedRequestSummary(BaseModel):
    """One row of an office's submitted-request history."""

    id: UUID
    status: str
    submitted_at: datetime
    service_date: date
    diagnosis_code: str
    member_number: str
    practice_id: UUID
    procedures: list[ProcedureResponse]


def practice_local_date(time_zone: str, *, moment: datetime | None = None) -> date:
    """Return the calendar date the practice is living in right now.

    Offices run from Maine to Hawaii, so "today" and "one year out" are judged
    on the office's own calendar day. Otherwise a Hawaii office submitting for
    today at 4pm local time would be told its service date is already in the
    past, because the server has rolled over to tomorrow.
    """
    try:
        zone = ZoneInfo(time_zone)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise RuntimeError(
            f"practice time zone {time_zone!r} is not a known IANA time zone"
        ) from exc

    instant = moment or datetime.now(dt_timezone.utc)
    if instant.tzinfo is None:
        instant = instant.replace(tzinfo=dt_timezone.utc)
    return instant.astimezone(zone).date()


def _date_one_year_from(today: date) -> date:
    try:
        return today.replace(year=today.year + 1)
    except ValueError:
        # A February 29 submission window ends on February 28 next year.
        return today.replace(year=today.year + 1, day=28)


def _require_row(row: RowT | None, operation: str) -> RowT:
    if row is None:
        raise RuntimeError(f"{operation} returned no row")
    return row


def _raise_rejection(
    connection: psycopg.Connection,
    status_code: int,
    *,
    errors: list[dict[str, str]],
    message: str = GENERAL_REJECTION_MESSAGE,
    reference: str | None = None,
) -> NoReturn:
    """Commit the rejection record, then reject.

    Raising while the transaction is still open would roll the audit trail back,
    so the rejected attempt is committed before the error leaves the handler.
    """
    connection.commit()
    raise rejection(status_code, message=message, errors=errors, reference=reference)


def _record_rejected_submission(
    connection: psycopg.Connection | Any,
    *,
    actor_id: UUID,
    practice_id: UUID,
    failure_codes: list[str],
) -> UUID:
    """Record a business-rule rejection for support/audit and return its reference."""
    attempt_id, correlation_id = _require_row(
        connection.execute(
            """
            INSERT INTO submission_attempts (actor_id, practice_id, outcome, failure_codes)
            VALUES (%s, %s, 'rejected', %s)
            RETURNING id, correlation_id
            """,
            (actor_id, practice_id, failure_codes),
        ).fetchone(),
        "rejected submission insert",
    )
    connection.execute(
        """
        INSERT INTO audit_events (
            actor_id, action, entity_type, entity_id, details
        )
        VALUES (%s, 'submission.rejected', 'submission_attempt', %s, %s)
        """,
        (actor_id, attempt_id, Jsonb({"failure_codes": failure_codes})),
    )
    return correlation_id


def _date_rejections(
    request: AuthorizationRequestInput,
    *,
    today: date,
    time_zone: str,
) -> tuple[list[dict[str, str]], list[str]]:
    """Reject dates that already happened or sit more than a year out."""
    errors: list[dict[str, str]] = []
    failure_codes: list[str] = []
    latest_service_date = _date_one_year_from(today)

    if request.service_date < today:
        failure_codes.append("service_date_in_past")
        errors.append(
            api_error(
                "service_date",
                "service_date_in_past",
                f"Choose today or a future date; it is {today.isoformat()} at the practice "
                f"({time_zone}). Procedures that already happened go through retro review, "
                "which this service does not accept.",
            )
        )
    elif request.service_date > latest_service_date:
        failure_codes.append("service_date_too_far_ahead")
        errors.append(
            api_error(
                "service_date",
                "service_date_too_far_ahead",
                f"Choose a service date no later than {latest_service_date.isoformat()}, "
                f"one year from today at the practice ({time_zone}).",
            )
        )

    return errors, failure_codes


def _member_rejections(
    connection: psycopg.Connection,
    request: AuthorizationRequestInput,
) -> tuple[list[dict[str, str]], list[str]]:
    """Reject patients who are unknown, unlinked to the practice, or uninsured on the date."""
    errors: list[dict[str, str]] = []
    failure_codes: list[str] = []

    member_row = connection.execute(
        "SELECT id FROM patients WHERE member_number = %s",
        (request.member_number,),
    ).fetchone()
    if member_row is None:
        failure_codes.append("member_not_found")
        errors.append(
            api_error(
                "member_number",
                "member_not_found",
                "Check the member number against the plan card and submit again.",
            )
        )
        return errors, failure_codes

    member_id = member_row[0]

    linked_to_practice = _require_row(
        connection.execute(
            """
            SELECT EXISTS (
                SELECT 1
                FROM member_practice_links
                WHERE member_id = %s
                  AND practice_id = %s
                  AND effective_from <= %s
                  AND (effective_to IS NULL OR effective_to >= %s)
            )
            """,
            (
                member_id,
                request.practice_id,
                request.service_date,
                request.service_date,
            ),
        ).fetchone(),
        "member practice link query",
    )[0]
    if not linked_to_practice:
        failure_codes.append("member_not_linked_to_practice")
        errors.append(
            api_error(
                "member_number",
                "member_not_linked_to_practice",
                "This patient is not linked to the selected practice for the service date; "
                "verify the patient and practice selection, or have the patient's care "
                "relationship recorded.",
            )
        )

    has_active_coverage = _require_row(
        connection.execute(
            """
            SELECT EXISTS (
                SELECT 1
                FROM member_coverages
                WHERE member_id = %s
                  AND effective_from <= %s
                  AND (effective_to IS NULL OR effective_to >= %s)
            )
            """,
            (member_id, request.service_date, request.service_date),
        ).fetchone(),
        "member coverage query",
    )[0]
    if not has_active_coverage:
        failure_codes.append("coverage_inactive_on_service_date")
        errors.append(
            api_error(
                "service_date",
                "coverage_inactive_on_service_date",
                "The member has no active coverage on this date; verify the service date, "
                "or ask the member to confirm their plan's effective dates.",
            )
        )

    return errors, failure_codes


def _persist_request(
    connection: psycopg.Connection,
    request: AuthorizationRequestInput,
    *,
    actor_id: UUID,
    member_id: UUID,
) -> AuthorizationRequestResponse:
    request_id, request_status, submitted_at = _require_row(
        connection.execute(
            """
            INSERT INTO authorization_requests (
                member_id,
                practice_id,
                submitted_by_actor_id,
                diagnosis_code,
                service_date,
                clinical_note
            )
            VALUES (%s, %s, %s, %s, %s, %s)
            RETURNING id, status, submitted_at
            """,
            (
                member_id,
                request.practice_id,
                actor_id,
                request.diagnosis_code,
                request.service_date,
                request.clinical_note,
            ),
        ).fetchone(),
        "authorization request insert",
    )

    procedure_responses = []
    for line_number, procedure in enumerate(request.procedures, start=1):
        procedure_id = _require_row(
            connection.execute(
                """
                INSERT INTO request_procedures (
                    authorization_request_id,
                    line_number,
                    code_system,
                    procedure_code,
                    units
                )
                VALUES (%s, %s, %s, %s, %s)
                RETURNING id
                """,
                (
                    request_id,
                    line_number,
                    procedure.code_system,
                    procedure.procedure_code,
                    procedure.units,
                ),
            ).fetchone(),
            "procedure insert",
        )[0]
        procedure_responses.append(
            ProcedureResponse(
                id=procedure_id,
                code_system=procedure.code_system,
                procedure_code=procedure.procedure_code,
                units=procedure.units,
            )
        )

    connection.execute(
        """
        INSERT INTO audit_events (
            authorization_request_id,
            actor_id,
            action,
            entity_type,
            entity_id,
            details
        )
        VALUES (%s, %s, 'request.submitted', 'authorization_request', %s, %s)
        """,
        (
            request_id,
            actor_id,
            request_id,
            Jsonb({"procedure_count": len(request.procedures)}),
        ),
    )
    connection.execute(
        """
        INSERT INTO submission_attempts (
            actor_id,
            practice_id,
            authorization_request_id,
            outcome
        )
        VALUES (%s, %s, %s, 'accepted')
        """,
        (actor_id, request.practice_id, request_id),
    )

    return AuthorizationRequestResponse(
        id=request_id,
        status=request_status,
        submitted_at=submitted_at,
        service_date=request.service_date,
        diagnosis_code=request.diagnosis_code,
        procedures=procedure_responses,
    )


@router.post(
    "/authorization-requests",
    response_model=AuthorizationRequestResponse,
    status_code=status.HTTP_201_CREATED,
)
def submit_authorization_request(
    request: AuthorizationRequestInput,
    identity: DemoIdentity = Depends(get_demo_identity),
) -> AuthorizationRequestResponse:
    """Submit a prior-authorization request for a patient linked to the caller's practice."""
    if identity.role != "provider_office":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only provider-office callers may submit authorization requests",
        )

    try:
        with psycopg.connect(DATABASE_DSN, connect_timeout=2) as connection:
            actor_id = registered_actor_id(connection, identity)

            practice_row = connection.execute(
                "SELECT time_zone FROM practices WHERE id = %s",
                (request.practice_id,),
            ).fetchone()
            if practice_row is None:
                _raise_rejection(
                    connection,
                    status.HTTP_422_UNPROCESSABLE_CONTENT,
                    errors=[
                        api_error(
                            "practice_id",
                            "practice_not_found",
                            "Choose a practice that exists in the service, then submit again.",
                        )
                    ],
                )
            practice_time_zone = practice_row[0]

            practice_membership = _require_row(
                connection.execute(
                    """
                    SELECT EXISTS (
                        SELECT 1
                        FROM practice_memberships
                        WHERE actor_id = %s
                          AND practice_id = %s
                          AND membership_role IN ('submitter', 'practice_admin')
                          AND active_from <= CURRENT_DATE
                          AND (active_to IS NULL OR active_to >= CURRENT_DATE)
                    )
                    """,
                    (actor_id, request.practice_id),
                ).fetchone(),
                "practice membership query",
            )[0]
            if not practice_membership:
                reference = _record_rejected_submission(
                    connection,
                    actor_id=actor_id,
                    practice_id=request.practice_id,
                    failure_codes=["caller_not_linked_to_practice"],
                )
                _raise_rejection(
                    connection,
                    status.HTTP_403_FORBIDDEN,
                    message="You cannot submit for this practice.",
                    errors=[
                        api_error(
                            "practice_id",
                            "caller_not_linked_to_practice",
                            "Use a practice linked to your account, or ask an administrator "
                            "to add the link.",
                        )
                    ],
                    reference=str(reference),
                )

            today = practice_local_date(practice_time_zone)
            errors, failure_codes = _date_rejections(
                request, today=today, time_zone=practice_time_zone
            )

            # Report every problem in one answer: a date that is already past and
            # a patient who is not the practice's are both worth fixing now.
            member_errors, member_failure_codes = _member_rejections(connection, request)
            errors.extend(member_errors)
            failure_codes.extend(member_failure_codes)

            if errors:
                reference = _record_rejected_submission(
                    connection,
                    actor_id=actor_id,
                    practice_id=request.practice_id,
                    failure_codes=failure_codes,
                )
                _raise_rejection(
                    connection,
                    status.HTTP_422_UNPROCESSABLE_CONTENT,
                    errors=errors,
                    reference=str(reference),
                )

            member_id = _require_row(
                connection.execute(
                    "SELECT id FROM patients WHERE member_number = %s",
                    (request.member_number,),
                ).fetchone(),
                "member lookup",
            )[0]

            return _persist_request(
                connection, request, actor_id=actor_id, member_id=member_id
            )
    except psycopg.OperationalError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database unavailable",
        ) from exc


# Only the caller's own, currently active practices; a practice they once worked
# for should not keep exposing its patients' requests.
SUBMITTED_REQUESTS_QUERY = """
    SELECT
        ar.id,
        ar.status,
        ar.submitted_at,
        ar.service_date,
        ar.diagnosis_code,
        m.member_number,
        ar.practice_id,
        rp.id,
        rp.code_system,
        rp.procedure_code,
        rp.units
    FROM authorization_requests ar
    JOIN patients m ON m.id = ar.member_id
    LEFT JOIN request_procedures rp ON rp.authorization_request_id = ar.id
    WHERE ar.practice_id IN (
        SELECT practice_id
        FROM practice_memberships
        WHERE actor_id = %s
          AND membership_role IN ('submitter', 'practice_admin')
          AND active_from <= CURRENT_DATE
          AND (active_to IS NULL OR active_to >= CURRENT_DATE)
    )
    ORDER BY ar.submitted_at DESC, ar.id, rp.line_number
"""


def _submitted_request_summaries(
    connection: psycopg.Connection, actor_id: UUID
) -> list[SubmittedRequestSummary]:
    """Collapse the request X procedure join into one summary per request."""
    summaries: dict[UUID, SubmittedRequestSummary] = {}
    for (
        request_id,
        request_status,
        submitted_at,
        service_date,
        diagnosis_code,
        member_number,
        practice_id,
        procedure_id,
        code_system,
        procedure_code,
        units,
    ) in connection.execute(SUBMITTED_REQUESTS_QUERY, (actor_id,)).fetchall():
        summary = summaries.get(request_id)
        if summary is None:
            summary = SubmittedRequestSummary(
                id=request_id,
                status=request_status,
                submitted_at=submitted_at,
                service_date=service_date,
                diagnosis_code=diagnosis_code,
                member_number=member_number,
                practice_id=practice_id,
                procedures=[],
            )
            summaries[request_id] = summary
        if procedure_id is not None:
            summary.procedures.append(
                ProcedureResponse(
                    id=procedure_id,
                    code_system=code_system,
                    procedure_code=procedure_code,
                    units=units,
                )
            )

    return list(summaries.values())


@router.get("/authorization-requests", response_model=list[SubmittedRequestSummary])
def list_submitted_requests(
    identity: DemoIdentity = Depends(get_demo_identity),
) -> list[SubmittedRequestSummary]:
    """List the requests the caller's practices have submitted, newest first."""
    if identity.role != "provider_office":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only provider-office callers may list their authorization requests",
        )

    try:
        with psycopg.connect(DATABASE_DSN, connect_timeout=2) as connection:
            actor_id = registered_actor_id(connection, identity)
            return _submitted_request_summaries(connection, actor_id)
    except psycopg.OperationalError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database unavailable",
        ) from exc
