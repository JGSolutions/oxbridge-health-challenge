"""Actionable rejection responses shared by every actor-facing API surface.

Provider offices told us they cannot tell why a submission was rejected, so a
rejection always uses one envelope and always says what to change::

    {
      "detail": {
        "message": "Request not accepted; correct the listed issues.",
        "errors": [{"field": "procedures[0].units", "code": "units_out_of_range", "message": "..."}],
        "reference": "8b6ad7b2-..."   # only when the rejection was recorded
      }
    }

The same shape covers body-shape problems (a missing field, a date in the wrong
format) and business rules (member not linked to the practice, coverage lapsed),
so an office sees one consistent list of things to fix.
"""

from typing import Any

from fastapi import HTTPException
from fastapi.exceptions import RequestValidationError

GENERAL_REJECTION_MESSAGE = "Request not accepted; correct the listed issues."

# Guidance per known field, used when a field is missing or unusable.
FIELD_HINTS = {
    "practice_id": "Send the UUID of the practice the patient is linked to.",
    "member_number": "Send the member's ID number from their plan card, such as DEMO-M-001.",
    "diagnosis_code": "Send the ICD-10 code that supports the procedure, such as M54.50.",
    "service_date": "Send the planned service date as YYYY-MM-DD, for example 2026-12-18.",
    "clinical_note": "Shorten the clinical note.",
    "procedures": (
        'Add at least one procedure, for example {"code_system": "CPT", '
        '"procedure_code": "97110", "units": 2}.'
    ),
    "code_system": "Use CPT or HCPCS as the code system.",
    "procedure_code": "Send the CPT or HCPCS code, such as 97110 or J9035.",
    "units": "Send the number of units as a whole number between 1 and 30, such as 2.",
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
    """Build a rejection carrying every problem the caller has to fix."""
    detail: dict[str, Any] = {"message": message, "errors": errors}
    if reference is not None:
        detail["reference"] = reference
    return HTTPException(status_code=status_code, detail=detail)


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


def _leaf_name(pointer: str) -> str:
    return pointer.rsplit(".", 1)[-1] if pointer else "body"


def _describe(error: dict[str, Any]) -> tuple[str, str]:
    """Map one Pydantic error to a stable code and a message that says what to fix."""
    pointer = _field_pointer(tuple(error.get("loc") or ()))
    leaf = _leaf_name(pointer)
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
        return f"{leaf}_not_a_whole_number", f"Send {leaf} as a whole number, such as 2."
    if kind in {"greater_than_equal", "greater_than", "less_than_equal", "less_than"}:
        if leaf == "units":
            return "units_out_of_range", (
                "Use 1 to 30 units per procedure; more than 30 is almost always a typo. "
                "If the plan of care really needs more, split it into separate requests."
            )
        return f"{leaf}_out_of_range", f"Send {leaf} within the allowed range."
    if kind in {"too_short", "too_long"}:
        if leaf == "procedures":
            return "procedures_required", FIELD_HINTS["procedures"]
        limit = context.get("min_length") or context.get("max_length")
        comparison = "at least" if kind == "too_short" else "no more than"
        return f"{leaf}_length", f"Send {leaf} with {comparison} {limit} items."
    if kind in {"string_too_short", "string_too_long"}:
        limit = context.get("min_length") or context.get("max_length")
        comparison = "at least" if kind == "string_too_short" else "no more than"
        return f"{leaf}_length", f"Send {leaf} with {comparison} {limit} characters."
    if kind in {"uuid_parsing", "uuid_type", "uuid_version"}:
        return f"{leaf}_format", FIELD_HINTS.get(leaf, f"Send {leaf} as a UUID.")
    if kind in {"date_parsing", "date_type", "date_from_datetime_parsing", "date_from_datetime_inexact"}:
        return f"{leaf}_format", FIELD_HINTS.get(leaf, "Send the date as YYYY-MM-DD.")
    if kind in {"json_invalid", "dict_type", "model_attributes_type"}:
        return "invalid_json", (
            "Send a JSON object with practice_id, member_number, diagnosis_code, "
            "service_date, and a procedures list."
        )
    if kind == "value_error":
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
