import asyncio
from datetime import date, timedelta

import httpx
import psycopg
import pytest
from uuid import UUID

from app.main import _record_rejected_submission, app
from app.provider_office import practice_local_date


OFFICE_TOKEN = "demo:office:submitter|provider_office"
NORTHEAST_TIME_ZONE = "America/New_York"


def demo_service_date(days: int = 1) -> date:
    """A service date the demo Northeast practice would consider open."""
    return practice_local_date(NORTHEAST_TIME_ZONE) + timedelta(days=days)


def submit(body: dict, token: str | None = OFFICE_TOKEN) -> httpx.Response:
    async def request() -> httpx.Response:
        transport = httpx.ASGITransport(app=app)
        headers = {} if token is None else {"Authorization": f"Bearer {token}"}
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            return await client.post(
                "/authorization-requests",
                json=body,
                headers=headers,
            )

    return asyncio.run(request())


def demo_practice_id() -> str:
    with psycopg.connect("dbname=health_approval") as connection:
        return str(
            connection.execute(
                "SELECT id FROM practices WHERE organization_npi = '1111111112'"
            ).fetchone()[0]
        )


def test_office_submission_persists_request_procedure_and_audit():
    response = submit(
        {
            "practice_id": demo_practice_id(),
            "member_number": "DEMO-M-001",
            "diagnosis_code": "M54.50",
            "service_date": demo_service_date().isoformat(),
            "clinical_note": "Synthetic test note",
            "procedures": [
                {"code_system": "CPT", "procedure_code": "97110", "units": 2}
            ],
        }
    )

    assert response.status_code == 201
    result = response.json()
    assert result["status"] == "submitted"
    assert len(result["procedures"]) == 1
    request_id = result["id"]

    try:
        with psycopg.connect("dbname=health_approval") as connection:
            stored = connection.execute(
                """
                SELECT authorization_requests.diagnosis_code,
                       request_procedures.code_system,
                       request_procedures.procedure_code,
                       request_procedures.units,
                       actors.identity_subject,
                       count(audit_events.id),
                       count(submission_attempts.id)
                FROM authorization_requests
                JOIN request_procedures
                  ON request_procedures.authorization_request_id = authorization_requests.id
                JOIN actors ON actors.id = authorization_requests.submitted_by_actor_id
                LEFT JOIN audit_events
                  ON audit_events.authorization_request_id = authorization_requests.id
                LEFT JOIN submission_attempts
                  ON submission_attempts.authorization_request_id = authorization_requests.id
                WHERE authorization_requests.id = %s
                GROUP BY authorization_requests.id, request_procedures.id, actors.identity_subject
                """,
                (request_id,),
            ).fetchone()
        assert stored == (
            "M54.50",
            "CPT",
            "97110",
            2,
            "demo:office:submitter",
            1,
            1,
        )
    finally:
        with psycopg.connect("dbname=health_approval") as connection:
            connection.execute("DELETE FROM audit_events WHERE authorization_request_id = %s", (request_id,))
            connection.execute("DELETE FROM submission_attempts WHERE authorization_request_id = %s", (request_id,))
            connection.execute("DELETE FROM request_procedures WHERE authorization_request_id = %s", (request_id,))
            connection.execute("DELETE FROM authorization_requests WHERE id = %s", (request_id,))


def test_submission_requires_a_provider_office_bearer_token():
    response = submit({}, token=None)

    assert response.status_code == 401
    assert response.json()["detail"] == "Bearer token required"


def test_reviewer_cannot_submit_as_a_provider_office():
    response = submit(
        {
            "practice_id": demo_practice_id(),
            "member_number": "DEMO-M-001",
            "diagnosis_code": "M54.50",
            "service_date": demo_service_date().isoformat(),
            "procedures": [
                {"code_system": "CPT", "procedure_code": "97110", "units": 2}
            ],
        },
        token="demo:reviewer:nurse|reviewer",
    )

    assert response.status_code == 403


def test_service_date_validation_explains_past_date():
    with psycopg.connect("dbname=health_approval") as connection:
        practice_id = connection.execute(
            "SELECT id FROM practices WHERE organization_npi = '1111111112'"
        ).fetchone()[0]
        actor_id = connection.execute(
            "SELECT id FROM actors WHERE identity_subject = 'demo:office:submitter'"
        ).fetchone()[0]
        existing_attempts = {
            row[0]
            for row in connection.execute(
                """
                SELECT id FROM submission_attempts
                WHERE actor_id = %s AND practice_id = %s
                  AND 'service_date_in_past' = ANY(failure_codes)
                """,
                (actor_id, practice_id),
            ).fetchall()
        }

    response = submit(
        {
            "practice_id": str(practice_id),
            "member_number": "DEMO-M-001",
            "diagnosis_code": "M54.50",
            "service_date": demo_service_date(-1).isoformat(),
            "procedures": [
                {"code_system": "CPT", "procedure_code": "97110", "units": 2}
            ],
        }
    )

    assert response.status_code == 422
    assert response.json()["detail"]["errors"][0]["code"] == "service_date_in_past"

    with psycopg.connect("dbname=health_approval") as connection:
        new_attempts = {
            row[0]
            for row in connection.execute(
                """
                SELECT id FROM submission_attempts
                WHERE actor_id = %s AND practice_id = %s
                  AND 'service_date_in_past' = ANY(failure_codes)
                """,
                (actor_id, practice_id),
            ).fetchall()
        } - existing_attempts
        for attempt_id in new_attempts:
            connection.execute(
                "DELETE FROM audit_events WHERE entity_type = 'submission_attempt' AND entity_id = %s",
                (attempt_id,),
            )
            connection.execute("DELETE FROM submission_attempts WHERE id = %s", (attempt_id,))


def test_procedure_units_over_thirty_are_rejected():
    response = submit(
        {
            "practice_id": demo_practice_id(),
            "member_number": "DEMO-M-001",
            "diagnosis_code": "M54.50",
            "service_date": demo_service_date().isoformat(),
            "procedures": [
                {"code_system": "CPT", "procedure_code": "97110", "units": 31}
            ],
        }
    )

    assert response.status_code == 422
    errors = response.json()["detail"]["errors"]
    assert len(errors) == 1
    assert errors[0]["field"] == "procedures[0].units"
    assert errors[0]["code"] == "units_out_of_range"
    assert "1 to 30" in errors[0]["message"]
    assert "typo" in errors[0]["message"]


def test_office_cannot_submit_for_a_member_not_linked_to_its_practice():
    practice_id = demo_practice_id()
    with psycopg.connect("dbname=health_approval") as connection:
        actor_id = connection.execute(
            "SELECT id FROM actors WHERE identity_subject = 'demo:office:submitter'"
        ).fetchone()[0]
        existing_attempts = {
            row[0]
            for row in connection.execute(
                """
                SELECT id FROM submission_attempts
                WHERE actor_id = %s AND practice_id = %s
                  AND 'member_not_linked_to_practice' = ANY(failure_codes)
                """,
                (actor_id, practice_id),
            ).fetchall()
        }

    response = submit(
        {
            "practice_id": practice_id,
            "member_number": "DEMO-M-002",
            "diagnosis_code": "M54.50",
            "service_date": demo_service_date().isoformat(),
            "procedures": [
                {"code_system": "CPT", "procedure_code": "97110", "units": 2}
            ],
        }
    )

    try:
        assert response.status_code == 422
        assert response.json()["detail"]["errors"][0]["code"] == "member_not_linked_to_practice"
    finally:
        with psycopg.connect("dbname=health_approval") as connection:
            new_attempts = {
                row[0]
                for row in connection.execute(
                    """
                    SELECT id FROM submission_attempts
                    WHERE actor_id = %s AND practice_id = %s
                      AND 'member_not_linked_to_practice' = ANY(failure_codes)
                    """,
                    (actor_id, practice_id),
                ).fetchall()
            } - existing_attempts
            for attempt_id in new_attempts:
                connection.execute(
                    "DELETE FROM audit_events WHERE entity_type = 'submission_attempt' AND entity_id = %s",
                    (attempt_id,),
                )
                connection.execute("DELETE FROM submission_attempts WHERE id = %s", (attempt_id,))


def test_malformed_diagnosis_code_is_rejected():
    response = submit(
        {
            "practice_id": demo_practice_id(),
            "member_number": "DEMO-M-001",
            "diagnosis_code": "not-an-icd-code",
            "service_date": demo_service_date().isoformat(),
            "procedures": [
                {"code_system": "CPT", "procedure_code": "97110", "units": 2}
            ],
        }
    )

    request_id = response.json().get("id") if response.status_code == 201 else None
    try:
        assert response.status_code == 422
    finally:
        if request_id:
            with psycopg.connect("dbname=health_approval") as connection:
                connection.execute("DELETE FROM audit_events WHERE authorization_request_id = %s", (request_id,))
                connection.execute("DELETE FROM submission_attempts WHERE authorization_request_id = %s", (request_id,))
                connection.execute("DELETE FROM request_procedures WHERE authorization_request_id = %s", (request_id,))
                connection.execute("DELETE FROM authorization_requests WHERE id = %s", (request_id,))


def test_rejected_submission_requires_inserted_attempt_id():
    class EmptyResult:
        def fetchone(self):
            return None

    class ConnectionWithoutReturnedRow:
        def execute(self, query, params):
            return EmptyResult()

    with pytest.raises(RuntimeError, match="rejected submission insert returned no row"):
        _record_rejected_submission(
            ConnectionWithoutReturnedRow(),
            actor_id=UUID(int=1),
            practice_id=UUID(int=2),
            failure_codes=["invalid_request"],
        )




