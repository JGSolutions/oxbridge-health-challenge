"""An office can see the requests it submitted, and only its own."""

import asyncio
from datetime import timedelta

import httpx
import psycopg

from app.main import app
from app.provider_office import practice_local_date

OFFICE_TOKEN = "demo:office:submitter|provider_office"
NORTHEAST_TIME_ZONE = "America/New_York"


def call(method: str, path: str, token: str | None = OFFICE_TOKEN, body: dict | None = None) -> httpx.Response:
    async def request() -> httpx.Response:
        transport = httpx.ASGITransport(app=app)
        headers = {} if token is None else {"Authorization": f"Bearer {token}"}
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            return await client.request(method, path, json=body, headers=headers)

    return asyncio.run(request())


def practice_id(npi: str = "1111111112") -> str:
    with psycopg.connect("dbname=health_approval") as connection:
        return str(
            connection.execute(
                "SELECT id FROM practices WHERE organization_npi = %s", (npi,)
            ).fetchone()[0]
        )


def create_request() -> str:
    response = call(
        "POST",
        "/authorization-requests",
        body={
            "practice_id": practice_id(),
            "member_number": "DEMO-M-001",
            "diagnosis_code": "M54.50",
            "service_date": (
                practice_local_date(NORTHEAST_TIME_ZONE) + timedelta(days=3)
            ).isoformat(),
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


def test_lists_a_submitted_request_with_its_procedure_lines():
    request_id = create_request()
    try:
        response = call("GET", "/authorization-requests")

        assert response.status_code == 200
        listed = {item["id"]: item for item in response.json()}
        assert request_id in listed
        summary = listed[request_id]
        assert summary["status"] == "submitted"
        assert summary["member_number"] == "DEMO-M-001"
        assert summary["diagnosis_code"] == "M54.50"
        assert summary["practice_id"] == practice_id()
        assert [(line["code_system"], line["procedure_code"], line["units"]) for line in summary["procedures"]] == [
            ("CPT", "97110", 2),
            ("HCPCS", "J9035", 1),
        ]
    finally:
        delete_request(request_id)


def test_newest_request_comes_first():
    older = create_request()
    newer = create_request()
    try:
        ids = [item["id"] for item in call("GET", "/authorization-requests").json()]
        assert ids.index(newer) < ids.index(older)
    finally:
        delete_request(older)
        delete_request(newer)


def test_listing_only_returns_the_callers_practices():
    northeast = practice_id()
    listed = call("GET", "/authorization-requests").json()

    assert all(item["practice_id"] == northeast for item in listed)


def test_listing_requires_a_provider_office_caller():
    assert call("GET", "/authorization-requests", token=None).status_code == 401

    for role, token in (
        ("reviewer", "demo:reviewer:nurse|reviewer"),
        ("member", "demo:member:alex|member"),
        ("admin", "demo:admin:ops|admin"),
    ):
        response = call("GET", "/authorization-requests", token=token)
        assert response.status_code == 403, role
