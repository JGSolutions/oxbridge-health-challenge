"""They told us offices cannot tell why a submission was rejected. These tests
pin down the answer an office gets, including the nationwide-calendar cases."""

import asyncio
from datetime import date, datetime, timedelta, timezone
from uuid import UUID

import httpx
import psycopg

from app.main import app
from app.provider_office import practice_local_date

OFFICE_TOKEN = "demo:office:submitter|provider_office"
NORTHEAST_TIME_ZONE = "America/New_York"


def submit(body: dict, token: str = OFFICE_TOKEN) -> httpx.Response:
    async def request() -> httpx.Response:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            return await client.post(
                "/authorization-requests",
                json=body,
                headers={"Authorization": f"Bearer {token}"},
            )

    return asyncio.run(request())


def northeast_practice_id() -> str:
    with psycopg.connect("dbname=health_approval") as connection:
        return str(
            connection.execute(
                "SELECT id FROM practices WHERE organization_npi = '1111111112'"
            ).fetchone()[0]
        )


def northeast_service_date(days: int = 1) -> str:
    return (practice_local_date(NORTHEAST_TIME_ZONE) + timedelta(days=days)).isoformat()


def submission(**overrides) -> dict:
    body = {
        "practice_id": northeast_practice_id(),
        "member_number": "DEMO-M-001",
        "diagnosis_code": "M54.50",
        "service_date": northeast_service_date(),
        "procedures": [{"code_system": "CPT", "procedure_code": "97110", "units": 2}],
    }
    body.update(overrides)
    return body


def errors_of(response: httpx.Response) -> list[dict[str, str]]:
    return response.json()["detail"]["errors"]


def delete_request(request_id: str) -> None:
    with psycopg.connect("dbname=health_approval") as connection:
        connection.execute(
            "DELETE FROM audit_events WHERE authorization_request_id = %s", (request_id,)
        )
        connection.execute(
            "DELETE FROM submission_attempts WHERE authorization_request_id = %s",
            (request_id,),
        )
        connection.execute(
            "DELETE FROM request_procedures WHERE authorization_request_id = %s",
            (request_id,),
        )
        connection.execute("DELETE FROM authorization_requests WHERE id = %s", (request_id,))


def discard_attempts_since(started_at: datetime) -> None:
    with psycopg.connect("dbname=health_approval") as connection:
        attempt_ids = [
            row[0]
            for row in connection.execute(
                """
                SELECT id FROM submission_attempts
                WHERE received_at >= %s
                """,
                (started_at,),
            ).fetchall()
        ]
        for attempt_id in attempt_ids:
            connection.execute(
                "DELETE FROM audit_events WHERE entity_type = 'submission_attempt' AND entity_id = %s",
                (attempt_id,),
            )
            connection.execute("DELETE FROM submission_attempts WHERE id = %s", (attempt_id,))


def test_practice_calendar_date_follows_the_practice_not_the_server():
    # 02:00 UTC on December 5th is still the evening of December 4th in Hawaii,
    # while the far side of the Pacific is already into the next day.
    moment = datetime(2026, 12, 5, 2, 0, tzinfo=timezone.utc)

    assert practice_local_date("Pacific/Honolulu", moment=moment) == date(2026, 12, 4)
    assert practice_local_date("America/New_York", moment=moment) == date(2026, 12, 4)
    assert practice_local_date("Pacific/Kiritimati", moment=moment) == date(2026, 12, 5)


def test_past_service_date_is_rejected_with_the_practice_local_date():
    started_at = datetime.now(timezone.utc)

    response = submit(submission(service_date=northeast_service_date(-1)))

    try:
        assert response.status_code == 422
        error = errors_of(response)[0]
        assert error["field"] == "service_date"
        assert error["code"] == "service_date_in_past"
        assert practice_local_date(NORTHEAST_TIME_ZONE).isoformat() in error["message"]
        assert NORTHEAST_TIME_ZONE in error["message"]
        assert "retro review" in error["message"]
        assert UUID(response.json()["detail"]["reference"])
    finally:
        discard_attempts_since(started_at)


def test_service_date_more_than_a_year_out_is_rejected():
    started_at = datetime.now(timezone.utc)

    response = submit(submission(service_date=northeast_service_date(366)))

    try:
        assert response.status_code == 422
        error = errors_of(response)[0]
        assert error["code"] == "service_date_too_far_ahead"
        allowed_limit = (
            practice_local_date(NORTHEAST_TIME_ZONE) + timedelta(days=365)
        ).isoformat()
        assert allowed_limit in error["message"]
    finally:
        discard_attempts_since(started_at)


def test_malformed_cpt_code_says_what_a_cpt_code_looks_like():
    response = submit(
        submission(
            procedures=[{"code_system": "CPT", "procedure_code": "ABC12", "units": 1}]
        )
    )

    assert response.status_code == 422
    error = errors_of(response)[0]
    assert error["field"] == "procedures[0].procedure_code"
    assert error["code"] == "procedure_code_format"
    assert "97110" in error["message"]


def test_hcpcs_code_is_accepted_and_stored_uppercased():
    response = submit(
        submission(
            procedures=[{"code_system": "HCPCS", "procedure_code": "j9035", "units": 1}]
        )
    )

    assert response.status_code == 201
    body = response.json()
    try:
        assert body["procedures"][0]["code_system"] == "HCPCS"
        assert body["procedures"][0]["procedure_code"] == "J9035"
    finally:
        delete_request(body["id"])


def test_missing_fields_are_reported_one_by_one():
    body = submission()
    del body["service_date"]
    del body["member_number"]

    response = submit(body)

    assert response.status_code == 422
    reported = {(error["field"], error["code"]) for error in errors_of(response)}
    assert ("service_date", "service_date_required") in reported
    assert ("member_number", "member_number_required") in reported
    assert all(error["message"] for error in errors_of(response))


def test_empty_procedure_list_says_to_add_a_procedure():
    response = submit(submission(procedures=[]))

    assert response.status_code == 422
    assert errors_of(response)[0]["code"] == "procedures_required"
    assert "97110" in errors_of(response)[0]["message"]


def test_unexpected_field_is_named_so_the_office_can_remove_it():
    response = submit(submission(patient_ssn="000-00-0000"))

    assert response.status_code == 422
    error = errors_of(response)[0]
    assert error["field"] == "patient_ssn"
    assert error["code"] == "unexpected_field"
    assert "Remove patient_ssn" in error["message"]


def test_one_rejection_lists_both_the_bad_date_and_the_unlinked_patient():
    started_at = datetime.now(timezone.utc)

    response = submit(
        submission(service_date=northeast_service_date(-1), member_number="DEMO-M-002")
    )

    try:
        assert response.status_code == 422
        codes = {error["code"] for error in errors_of(response)}
        assert codes == {"service_date_in_past", "member_not_linked_to_practice"}
        reference = UUID(response.json()["detail"]["reference"])

        with psycopg.connect("dbname=health_approval") as connection:
            stored = connection.execute(
                "SELECT failure_codes FROM submission_attempts WHERE correlation_id = %s",
                (reference,),
            ).fetchone()[0]
        assert set(stored) == {"service_date_in_past", "member_not_linked_to_practice"}
    finally:
        discard_attempts_since(started_at)
