"""Members see their own requests and each procedure's outcome -- and nothing else."""

import asyncio
from datetime import datetime, timedelta, timezone

import httpx
import psycopg

from app.main import app
from app.provider_office import practice_local_date

OFFICE_TOKEN = "demo:office:submitter|provider_office"
ALEX_TOKEN = "demo:member:alex|member"
CASEY_TOKEN = "demo:member:casey|member"
NORTHEAST_TIME_ZONE = "America/New_York"


def call(method: str, path: str, token: str | None, body: dict | None = None) -> httpx.Response:
    async def request() -> httpx.Response:
        transport = httpx.ASGITransport(app=app)
        headers = {} if token is None else {"Authorization": f"Bearer {token}"}
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            return await client.request(method, path, json=body, headers=headers)

    return asyncio.run(request())


def northeast_practice_id() -> str:
    with psycopg.connect("dbname=health_approval") as connection:
        return str(
            connection.execute(
                "SELECT id FROM practices WHERE organization_npi = '1111111112'"
            ).fetchone()[0]
        )


def office_request(member_number: str) -> str:
    response = call(
        "POST",
        "/authorization-requests",
        OFFICE_TOKEN,
        {
            "practice_id": northeast_practice_id(),
            "member_number": member_number,
            "diagnosis_code": "M54.50",
            "service_date": (
                practice_local_date(NORTHEAST_TIME_ZONE) + timedelta(days=4)
            ).isoformat(),
            "clinical_note": "Internal clinical context that members must not see.",
            "procedures": [
                {"code_system": "CPT", "procedure_code": "97110", "units": 2},
                {"code_system": "HCPCS", "procedure_code": "J9035", "units": 1},
            ],
        },
    )
    assert response.status_code == 201, response.text
    return response.json()["id"]


def delete_request(request_id: str) -> None:
    with psycopg.connect("dbname=health_approval") as connection:
        connection.execute(
            "DELETE FROM procedure_decisions WHERE authorization_request_id = %s",
            (request_id,),
        )
        connection.execute(
            "DELETE FROM decisions WHERE authorization_request_id = %s", (request_id,)
        )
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


def record_decision(request_id: str, outcomes: list[tuple[str, str | None]]) -> None:
    """Write a decision directly: deciding endpoints do not exist yet."""
    with psycopg.connect("dbname=health_approval") as connection:
        reviewer_actor_id = connection.execute(
            "SELECT id FROM actors WHERE identity_subject = 'demo:reviewer:nurse'"
        ).fetchone()[0]
        decision_id = connection.execute(
            """
            INSERT INTO decisions (authorization_request_id, reviewer_actor_id)
            VALUES (%s, %s)
            RETURNING id
            """,
            (request_id, reviewer_actor_id),
        ).fetchone()[0]
        procedure_ids = [
            row[0]
            for row in connection.execute(
                """
                SELECT id FROM request_procedures
                WHERE authorization_request_id = %s
                ORDER BY line_number
                """,
                (request_id,),
            ).fetchall()
        ]
        for procedure_id, (outcome, denial_reason) in zip(procedure_ids, outcomes):
            connection.execute(
                """
                INSERT INTO procedure_decisions (
                    request_procedure_id, authorization_request_id, decision_id,
                    outcome, denial_reason
                )
                VALUES (%s, %s, %s, %s, %s)
                """,
                (procedure_id, request_id, decision_id, outcome, denial_reason),
            )
        connection.execute(
            "UPDATE authorization_requests SET status = 'decided' WHERE id = %s",
            (request_id,),
        )


def test_member_sees_own_request_with_pending_procedures():
    request_id = office_request("DEMO-M-001")
    try:
        response = call("GET", "/members/me/requests", ALEX_TOKEN)

        assert response.status_code == 200
        listed = {item["id"]: item for item in response.json()}
        assert request_id in listed
        request = listed[request_id]
        assert request["status"] == "submitted"
        assert [(line["procedure_code"], line["outcome"]) for line in request["procedures"]] == [
            ("97110", "pending"),
            ("J9035", "pending"),
        ]
        assert request["procedures"][0]["decided_at"] is None
    finally:
        delete_request(request_id)


def test_member_never_sees_clinical_notes_or_reviewer_reasoning():
    request_id = office_request("DEMO-M-001")
    try:
        record_decision(
            request_id,
            [("approved", None), ("denied", "Internal reviewer reasoning: step therapy not documented.")],
        )

        response = call("GET", "/members/me/requests", ALEX_TOKEN)

        assert response.status_code == 200
        request = {item["id"]: item for item in response.json()}[request_id]
        assert [line["outcome"] for line in request["procedures"]] == ["approved", "denied"]
        assert request["procedures"][1]["decided_at"] is not None
        assert request["status"] == "decided"

        body = response.text
        assert "Internal clinical context" not in body
        assert "Internal reviewer reasoning" not in body
        assert "clinical_note" not in body
        assert "denial_reason" not in body
    finally:
        delete_request(request_id)


def test_member_does_not_see_another_members_requests():
    request_id = office_request("DEMO-M-001")
    try:
        alex = {item["id"] for item in call("GET", "/members/me/requests", ALEX_TOKEN).json()}
        casey = {item["id"] for item in call("GET", "/members/me/requests", CASEY_TOKEN).json()}

        assert request_id in alex
        assert request_id not in casey
        assert alex.isdisjoint(casey)
    finally:
        delete_request(request_id)


def test_member_requests_requires_a_member_caller():
    assert call("GET", "/members/me/requests", None).status_code == 401

    for role, token in (
        ("provider_office", OFFICE_TOKEN),
        ("reviewer", "demo:reviewer:nurse|reviewer"),
        ("admin", "demo:admin:ops|admin"),
    ):
        assert call("GET", "/members/me/requests", token).status_code == 403, role


def test_unlinked_member_actor_is_told_to_contact_support():
    with psycopg.connect("dbname=health_approval") as connection:
        connection.execute(
            "INSERT INTO actors (identity_subject, display_name) VALUES (%s, %s)",
            ("demo:member:unlinked", "Unlinked Member"),
        )
    try:
        response = call("GET", "/members/me/requests", "demo:member:unlinked|member")

        assert response.status_code == 404
        assert "support" in response.json()["detail"]
    finally:
        with psycopg.connect("dbname=health_approval") as connection:
            connection.execute(
                "DELETE FROM actors WHERE identity_subject = 'demo:member:unlinked'"
            )
