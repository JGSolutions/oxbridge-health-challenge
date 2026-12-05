"""Business rules for provider-office prior-authorization submissions.

Every rejection reports all the problems in one answer, so an office can fix
the whole submission instead of discovering one issue per attempt.
"""

import re
from datetime import date, datetime, timezone as dt_timezone
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import psycopg
from fastapi import HTTPException
from fastapi.exceptions import RequestValidationError

GENERAL_REJECTION_MESSAGE = "Request not accepted; correct the listed issues."
MAX_UNITS_PER_PROCEDURE = 30
UNITS_OUT_OF_RANGE_MESSAGE = (
    "Use 1 to 30 units per procedure; more than 30 is almost always a typo. "
    "If the plan of care really needs more, split it into separate requests."
)

CPT_CODE_FORMAT = re.compile(r"[0-9]{4}[0-9A-Z]")
HCPCS_CODE_FORMAT = re.compile(r"[A-Z][0-9]{4}")
ICD10_CODE_FORMAT = re.compile(r"[A-Z][0-9][A-Z0-9](?:\.[A-Z0-9]{1,4})?")

FIELD_HINTS = {
    "office_id": "Send the office ID the patient is linked to.",
    "patient_id": "Send the patient ID for the person the request is for.",
    "diagnosis_code": "Send the ICD-10 code that supports the procedure, such as M54.50.",
    "service_date": "Send the planned service date as YYYY-MM-DD, for example 2026-12-18.",
    "procedures": (
        'Add at least one procedure, for example {"code": "97110", "units": 2}.'
    ),
    "code": "Send a CPT code such as 97110 or an HCPCS code such as J9035.",
    "code_system": "Use CPT or HCPCS as the code system.",
    "units": "Send the number of units as a whole number between 1 and 30, such as 2.",
    "clinical_note": "Shorten the clinical note.",
    "procedure_id": "Send the procedure ID from the request you claimed.",
    "decision": "Use APPROVED or DENIED for each procedure.",
    "reason": "A denial needs a reason so the office knows what to fix.",
}


def api_error(field: str, code: str, message: str) -> dict[str, str]:
    """One actionable problem, tied to the field that caused it."""
    return {"field": field, "code": code, "message": message}


def rejection(
    status_code: int,
    *,
    errors: list[dict[str, str]],
    message: str = GENERAL_REJECTION_MESSAGE,
    reference: str | None = None,
) -> HTTPException:
    """Build a rejection carrying every problem the office has to fix."""
    detail: dict[str, Any] = {"message": message, "errors": errors}
    if reference is not None:
        detail["reference"] = reference
    return HTTPException(status_code=status_code, detail=detail)


def normalise_procedure_code(value: str) -> str:
    """Normalise one CPT/HCPCS code and reject anything of the wrong shape."""
    value = value.strip().upper()
    if not value:
        raise ValueError(FIELD_HINTS["code"])
    if CPT_CODE_FORMAT.fullmatch(value) or HCPCS_CODE_FORMAT.fullmatch(value):
        return value
    raise ValueError(
        "Use a CPT code (four digits plus a category character, such as 97110) "
        "or an HCPCS code (a letter plus four digits, such as J9035)."
    )


def code_system_for(code: str) -> str:
    """The code system implied by a well-formed procedure code."""
    return "CPT" if CPT_CODE_FORMAT.fullmatch(code) else "HCPCS"


def code_example(code_system: str) -> str:
    if code_system == "CPT":
        return "CPT codes are five characters, such as 97110."
    return "HCPCS codes are a letter plus four digits, such as J9035."


def normalise_code_system(value: str | None) -> str | None:
    if value is None:
        return None
    value = value.strip().upper()
    if value not in {"CPT", "HCPCS"}:
        raise ValueError(FIELD_HINTS["code_system"])
    return value


def normalise_diagnosis_code(value: str) -> str:
    value = value.strip().upper()
    if not value or not ICD10_CODE_FORMAT.fullmatch(value):
        raise ValueError("Use ICD-10 format, such as M54.50 or S83.511A.")
    return value


def practice_local_date(time_zone: str, *, moment: datetime | None = None) -> date:
    """Return the calendar date the office is living in right now.

    Offices run from Maine to Hawaii, so "today" and "one year out" are judged
    on the office's own calendar day, not the server's.
    """
    try:
        zone = ZoneInfo(time_zone)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise RuntimeError(
            f"office time zone {time_zone!r} is not a known IANA time zone"
        ) from exc

    instant = moment or datetime.now(dt_timezone.utc)
    if instant.tzinfo is None:
        instant = instant.replace(tzinfo=dt_timezone.utc)
    return instant.astimezone(zone).date()


def one_year_from(today: date) -> date:
    try:
        return today.replace(year=today.year + 1)
    except ValueError:
        # A February 29 submission window ends on February 28 next year.
        return today.replace(year=today.year + 1, day=28)


def date_problems(
    service_date: date, *, today: date, time_zone: str
) -> tuple[list[dict[str, str]], list[str]]:
    """Reject dates that already happened or sit more than a year out."""
    errors: list[dict[str, str]] = []
    failure_codes: list[str] = []
    latest_service_date = one_year_from(today)

    if service_date < today:
        failure_codes.append("service_date_in_past")
        errors.append(
            api_error(
                "service_date",
                "service_date_in_past",
                f"Choose today or a future date; it is {today.isoformat()} at the "
                f"office ({time_zone}). Procedures that already happened go through "
                "retro review, which this service does not accept.",
            )
        )
    elif service_date > latest_service_date:
        failure_codes.append("service_date_too_far_ahead")
        errors.append(
            api_error(
                "service_date",
                "service_date_too_far_ahead",
                f"Choose a service date no later than "
                f"{latest_service_date.isoformat()}, one year from today at the "
                f"office ({time_zone}).",
            )
        )

    return errors, failure_codes


def submission_rejections(
    connection: psycopg.Connection,
    *,
    user_id: int,
    office_id: int,
    patient_id: int,
    service_date: date,
    procedure_units: list[int],
) -> tuple[list[dict[str, str]], list[str]]:
    """Check the office, patient, coverage, and date rules in one pass."""
    errors: list[dict[str, str]] = []
    failure_codes: list[str] = []

    office_row = connection.execute(
        "SELECT time_zone FROM offices WHERE id = %s", (office_id,)
    ).fetchone()

    if office_row is None:
        failure_codes.append("office_not_found")
        errors.append(
            api_error(
                "office_id",
                "office_not_found",
                "Choose an office that exists in the service, then submit again.",
            )
        )
    else:
        time_zone = office_row[0]
        is_member = connection.execute(
            """
            SELECT EXISTS (
                SELECT 1 FROM user_offices
                WHERE user_id = %s AND office_id = %s
            )
            """,
            (user_id, office_id),
        ).fetchone()[0]
        if not is_member:
            failure_codes.append("caller_not_linked_to_office")
            errors.append(
                api_error(
                    "office_id",
                    "caller_not_linked_to_office",
                    "Use an office linked to your account, or ask an administrator "
                    "to add the link.",
                )
            )

        today = practice_local_date(time_zone)
        date_errors, date_codes = date_problems(
            service_date, today=today, time_zone=time_zone
        )
        errors.extend(date_errors)
        failure_codes.extend(date_codes)

    patient_row = connection.execute(
        "SELECT id FROM patients WHERE id = %s", (patient_id,)
    ).fetchone()

    if patient_row is None:
        failure_codes.append("patient_not_found")
        errors.append(
            api_error(
                "patient_id",
                "patient_not_found",
                "Choose a patient that exists in the service, then submit again.",
            )
        )
        return errors, failure_codes

    if office_row is not None:
        linked = connection.execute(
            """
            SELECT EXISTS (
                SELECT 1 FROM office_patients
                WHERE office_id = %s AND patient_id = %s
            )
            """,
            (office_id, patient_id),
        ).fetchone()[0]
        if not linked:
            failure_codes.append("patient_not_linked_to_office")
            errors.append(
                api_error(
                    "patient_id",
                    "patient_not_linked_to_office",
                    "This patient is not linked to the selected office; verify the "
                    "patient and office, or have the care relationship recorded.",
                )
            )

    covered = connection.execute(
        """
        SELECT EXISTS (
            SELECT 1 FROM coverage
            WHERE patient_id = %s
              AND start_date <= %s
              AND (end_date IS NULL OR end_date >= %s)
        )
        """,
        (patient_id, service_date, service_date),
    ).fetchone()[0]
    if not covered:
        failure_codes.append("coverage_inactive_on_service_date")
        errors.append(
            api_error(
                "service_date",
                "coverage_inactive_on_service_date",
                "The patient has no active coverage on this date; verify the "
                "service date, or ask the patient to confirm their plan's "
                "effective dates.",
            )
        )

    for index, units in enumerate(procedure_units):
        if not 1 <= units <= MAX_UNITS_PER_PROCEDURE:
            failure_codes.append("units_out_of_range")
            errors.append(
                api_error(
                    f"procedures[{index}].units",
                    "units_out_of_range",
                    UNITS_OUT_OF_RANGE_MESSAGE,
                )
            )

    return errors, failure_codes


def _field_pointer(location: tuple[Any, ...]) -> str:
    """Turn a Pydantic error location into a field path offices can recognise."""
    pointer = ""
    for part in location:
        if part == "body":
            continue
        if isinstance(part, int):
            pointer += f"[{part}]"
        elif pointer:
            pointer += f".{part}"
        else:
            pointer = str(part)
    return pointer


def _describe(error: dict[str, Any]) -> tuple[str, str]:
    """Map one Pydantic error to a stable code and a message that says what to fix."""
    pointer = _field_pointer(tuple(error.get("loc") or ()))
    leaf = pointer.rsplit(".", 1)[-1] if pointer else "body"
    kind = str(error.get("type") or "")
    context = error.get("ctx") or {}
    message = str(error.get("msg") or "").removeprefix("Value error, ")

    if kind == "missing":
        return f"{leaf}_required", FIELD_HINTS.get(leaf, f"Send {leaf}.")
    if kind == "extra_forbidden":
        return "unexpected_field", f"Remove {leaf}; this request does not accept that field."
    if kind == "literal_error":
        if leaf == "code_system":
            return "code_system_not_supported", FIELD_HINTS["code_system"]
        return f"{leaf}_not_supported", f"Use one of the supported values for {leaf}."
    if kind in {"int_parsing", "int_type", "int_from_float"}:
        return f"{leaf}_not_a_whole_number", f"Send {leaf} as a whole number, such as 1."
    if kind in {"greater_than_equal", "greater_than", "less_than_equal", "less_than"}:
        if leaf == "units":
            return "units_out_of_range", UNITS_OUT_OF_RANGE_MESSAGE
        return f"{leaf}_out_of_range", f"Send {leaf} within the allowed range."
    if kind in {"too_short", "too_long"}:
        if leaf == "procedures":
            return "procedures_required", FIELD_HINTS["procedures"]
        limit = context.get("min_length") or context.get("max_length")
        comparison = "at least" if kind == "too_short" else "no more than"
        return f"{leaf}_length", f"Send {leaf} with {comparison} {limit} items."
    if kind in {"string_too_short", "string_too_long"}:
        if leaf == "diagnosis_code":
            return "diagnosis_code_format", FIELD_HINTS["diagnosis_code"]
        if leaf == "code":
            return "procedure_code_format", FIELD_HINTS["code"]
        limit = context.get("min_length") or context.get("max_length")
        comparison = "at least" if kind == "string_too_short" else "no more than"
        return f"{leaf}_length", f"Send {leaf} with {comparison} {limit} characters."
    if kind in {
        "date_parsing",
        "date_type",
        "date_from_datetime_parsing",
        "date_from_datetime_inexact",
    }:
        return f"{leaf}_format", FIELD_HINTS.get(leaf, "Send the date as YYYY-MM-DD.")
    if kind in {"json_invalid", "dict_type", "model_attributes_type"}:
        return "invalid_json", (
            "Send a JSON object with office_id, patient_id, diagnosis_code, "
            "service_date, and procedures."
        )
    if kind == "value_error":
        if leaf == "code":
            return "procedure_code_format", message
        if leaf == "diagnosis_code":
            return "diagnosis_code_format", message
        if leaf == "code_system":
            return "code_system_not_supported", message
        return f"{leaf}_format", message or f"Correct {leaf} and submit again."

    return f"{leaf}_invalid", message or f"Correct {leaf} and submit again."


def validation_detail(error: RequestValidationError) -> dict[str, Any]:
    """Turn a request-shape rejection into the shared actionable envelope."""
    problems = []
    for item in error.errors():
        code, message = _describe(item)
        field = _field_pointer(tuple(item.get("loc") or ())) or "body"
        problems.append(api_error(field, code, message))

    return {"message": GENERAL_REJECTION_MESSAGE, "errors": problems}
