"""Provider-office surface: submitting requests, and reading them back.

A request covers one or more procedures (CPT or HCPCS, each with units), an
ICD-10 diagnosis, the planned service date, and an optional clinical note.
Submission is write-only from the office's side, so the same surface also
serves the office's own requests read back, including why a procedure was
denied.
"""

from datetime import date, datetime

import psycopg
from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import (
    AliasChoices,
    BaseModel,
    ConfigDict,
    Field,
    ValidationInfo,
    field_validator,
)

from app.auth import Identity, get_identity
from app.db import connect
from app.domain import access, offices, validation
from app.domain.audit import record_rejected_submission, record_submitted_request

router = APIRouter(tags=["authorization requests"])


class ProcedureInput(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    code_system: str | None = Field(
        default=None, validation_alias=AliasChoices("code_system")
    )
    code: str = Field(
        min_length=1,
        max_length=16,
        validation_alias=AliasChoices("code", "procedure_code"),
    )
    units: int

    @field_validator("code_system")
    @classmethod
    def code_system_must_be_known(cls, value: str | None) -> str | None:
        return validation.normalise_code_system(value)

    @field_validator("code")
    @classmethod
    def code_must_be_cpt_or_hcpcs(cls, value: str, info: ValidationInfo) -> str:
        value = validation.normalise_procedure_code(value)
        code_system = info.data.get("code_system")
        if code_system is not None and code_system != validation.code_system_for(value):
            raise ValueError(
                f"'{value}' is not a {code_system} code; "
                f"{validation.code_example(code_system)}"
            )
        return value


class SubmissionInput(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    office_id: int = Field(
        validation_alias=AliasChoices("office_id", "practice_id")
    )
    patient_id: int = Field(
        validation_alias=AliasChoices("patient_id", "member_id")
    )
    diagnosis_code: str = Field(
        min_length=1,
        max_length=16,
        validation_alias=AliasChoices("diagnosis_code", "diagnosis_icd10"),
    )
    service_date: date = Field(
        validation_alias=AliasChoices("service_date", "date_of_service")
    )
    clinical_note: str | None = None
    procedures: list[ProcedureInput] = Field(min_length=1)

    @field_validator("diagnosis_code")
    @classmethod
    def diagnosis_code_must_be_icd10(cls, value: str) -> str:
        return validation.normalise_diagnosis_code(value)


class ProcedureResponse(BaseModel):
    id: int
    code: str
    units: int


class SubmissionResponse(BaseModel):
    id: int
    office_id: int
    patient_id: int
    status: str
    service_date: date
    diagnosis_code: str
    submitted_at: datetime
    procedures: list[ProcedureResponse]


class OfficeProcedureResponse(BaseModel):
    """A procedure line, with the decision and the reason behind it.

    The office submitted the request, so it is told why a procedure was denied:
    that is what it needs in order to correct and resubmit.
    """

    model_config = ConfigDict(from_attributes=True)

    id: int
    code: str
    units: int
    decision: str | None
    denial_reason: str | None
    decided_at: datetime | None


class OfficeRequestResponse(BaseModel):
    """One of the caller's offices' requests, as the office may see it."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    office_id: int
    patient_id: int
    status: str
    diagnosis_code: str
    service_date: date
    clinical_note: str | None
    submitted_at: datetime
    procedures: list[OfficeProcedureResponse]


def _office_caller(
    connection: psycopg.Connection, identity: Identity
) -> access.Caller:
    """Resolve the caller and confirm their login is scoped to an office."""
    caller = access.require_caller(
        connection,
        identity,
        role="provider",
        denied="Only provider-office callers may see their office's requests",
    )
    offices.require_office_link(connection, user_id=caller.user_id)
    return caller


@router.post(
    "/authorization-requests",
    response_model=SubmissionResponse,
    status_code=status.HTTP_201_CREATED,
)
@router.post(
    "/requests",
    response_model=SubmissionResponse,
    status_code=status.HTTP_201_CREATED,
    include_in_schema=False,
)
def submit_request(
    request: SubmissionInput,
    identity: Identity = Depends(get_identity),
) -> SubmissionResponse:
    """Submit a prior-authorization request for a patient linked to the caller's office."""
    try:
        with connect() as connection:
            caller = access.require_caller(
                connection,
                identity,
                role="provider",
                denied="Only provider-office callers may submit requests",
            )

            errors, failure_codes = validation.submission_rejections(
                connection,
                user_id=caller.user_id,
                office_id=request.office_id,
                patient_id=request.patient_id,
                service_date=request.service_date,
                procedure_units=[procedure.units for procedure in request.procedures],
            )
            if errors:
                reference = record_rejected_submission(
                    connection,
                    actor=caller.subject,
                    office_id=request.office_id,
                    patient_id=request.patient_id,
                    failure_codes=failure_codes,
                )
                rejection_status = (
                    status.HTTP_403_FORBIDDEN
                    if "caller_not_linked_to_office" in failure_codes
                    else status.HTTP_422_UNPROCESSABLE_CONTENT
                )
                raise validation.rejection(
                    rejection_status, errors=errors, reference=str(reference)
                )

            request_row = connection.execute(
                """
                INSERT INTO requests (
                    office_id,
                    patient_id,
                    diagnosis_icd10,
                    date_of_service,
                    clinical_note
                )
                VALUES (%s, %s, %s, %s, %s)
                RETURNING id, status, created_at
                """,
                (
                    request.office_id,
                    request.patient_id,
                    request.diagnosis_code,
                    request.service_date,
                    request.clinical_note,
                ),
            ).fetchone()
            if request_row is None:
                raise RuntimeError("authorization request insert returned no row")

            request_id, request_status, submitted_at = request_row
            procedures: list[ProcedureResponse] = []
            for procedure in request.procedures:
                procedure_row = connection.execute(
                    """
                    INSERT INTO request_procedures (
                        request_id,
                        code,
                        units
                    )
                    VALUES (%s, %s, %s)
                    RETURNING id
                    """,
                    (request_id, procedure.code, procedure.units),
                ).fetchone()
                if procedure_row is None:
                    raise RuntimeError("procedure insert returned no row")
                procedures.append(
                    ProcedureResponse(
                        id=procedure_row[0],
                        code=procedure.code,
                        units=procedure.units,
                    )
                )

            record_submitted_request(
                connection,
                actor=caller.subject,
                request_id=request_id,
                office_id=request.office_id,
                patient_id=request.patient_id,
                procedure_count=len(procedures),
            )

            return SubmissionResponse(
                id=request_id,
                office_id=request.office_id,
                patient_id=request.patient_id,
                status=request_status,
                service_date=request.service_date,
                diagnosis_code=request.diagnosis_code,
                submitted_at=submitted_at,
                procedures=procedures,
            )
    except psycopg.OperationalError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database unavailable",
        ) from exc


@router.get("/authorization-requests", response_model=list[OfficeRequestResponse])
def list_office_requests(
    office_id: int | None = Query(default=None, ge=1),
    identity: Identity = Depends(get_identity),
) -> list[OfficeRequestResponse]:
    """Return the requests of every office linked to the caller, newest first.

    ``office_id`` narrows the list to one of those offices. An office the
    caller is not linked to answers 404 rather than revealing whether it has
    requests.
    """
    try:
        with connect() as connection:
            caller = _office_caller(connection, identity)
            return [
                OfficeRequestResponse.model_validate(entry)
                for entry in offices.requests_for_offices(
                    connection, user_id=caller.user_id, office_id=office_id
                )
            ]
    except psycopg.OperationalError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database unavailable",
        ) from exc


@router.get(
    "/authorization-requests/{request_id}",
    response_model=OfficeRequestResponse,
)
def get_office_request(
    request_id: int,
    identity: Identity = Depends(get_identity),
) -> OfficeRequestResponse:
    """Read one request submitted by one of the caller's offices."""
    try:
        with connect() as connection:
            caller = _office_caller(connection, identity)
            detail = offices.request_for_office(
                connection,
                user_id=caller.user_id,
                request_id=request_id,
            )
            return OfficeRequestResponse.model_validate(detail)
    except psycopg.OperationalError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database unavailable",
        ) from exc
