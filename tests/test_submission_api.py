"""Submission and coverage integration tests against the disposable database."""

from datetime import date, timedelta
from uuid import uuid4

import pytest

from app.domain.validation import one_year_from, practice_local_date

PROVIDER = "demo:office:submitter|provider"
MEMBER = "demo:member:alex|member"
ADMIN = "demo:admin:ops|admin"
REVIEWER = "demo:reviewer:taylor|reviewer"
PROVIDER_SUBJECT = "demo:office:submitter"


def auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def office(db, name: str) -> tuple[int, str]:
    return db.execute(
        "SELECT id, time_zone FROM offices WHERE name = %s", (name,)
    ).fetchone()


def create_patient(
    db,
    *,
    office_id: int,
    linked: bool = True,
    start: date | None = None,
    end: date | None = None,
) -> int:
    patient_id = db.execute(
        "INSERT INTO patients (name) VALUES (%s) RETURNING id",
        (f"Test Patient {uuid4().hex}",),
    ).fetchone()[0]
    if linked:
        db.execute(
            "INSERT INTO office_patients (office_id, patient_id) VALUES (%s, %s)",
            (office_id, patient_id),
        )
    if start is not None:
        db.execute(
            "INSERT INTO coverage (patient_id, start_date, end_date) VALUES (%s, %s, %s)",
            (patient_id, start, end),
        )
    return patient_id


def payload(
    *,
    office_id: int,
    patient_id: int,
    service_date: date,
    units: int = 2,
    code: str = "97110",
    diagnosis: str = "M54.50",
    **extra,
) -> dict:
    body = {
        "office_id": office_id,
        "patient_id": patient_id,
        "diagnosis_code": diagnosis,
        "service_date": service_date.isoformat(),
        "procedures": [{"code": code, "units": units}],
    }
    body.update(extra)
    return body


def request_count(db) -> int:
    return db.execute("SELECT count(*) FROM requests").fetchone()[0]


def rejection_count(db) -> int:
    return db.execute(
        "SELECT count(*) FROM audit_events WHERE action = 'submission.rejected'"
    ).fetchone()[0]


def assert_rejected(response, db, *, status: int, code: str):
    assert response.status_code == status, response.text
    detail = response.json()["detail"]
    codes = {error["code"] for error in detail["errors"]}
    assert code in codes, detail
    reference = detail["reference"]
    audit = db.execute(
        """
        SELECT actor, action, detail
        FROM audit_events
        WHERE detail->>'correlation_id' = %s
        """,
        (reference,),
    ).fetchone()
    assert audit is not None
    actor, action, audit_detail = audit
    assert actor == PROVIDER_SUBJECT
    assert action == "submission.rejected"
    assert code in audit_detail["failure_codes"]
    return detail


def test_active_coverage_submission_is_accepted(client, db):
    office_id, time_zone = office(db, "Demo Northeast Office")
    today = practice_local_date(time_zone)
    patient_id = create_patient(
        db, office_id=office_id, start=today - timedelta(days=30)
    )
    service_date = today + timedelta(days=7)
    before = request_count(db)

    response = client.post(
        "/authorization-requests",
        headers=auth(PROVIDER),
        json=payload(
            office_id=office_id,
            patient_id=patient_id,
            service_date=service_date,
        ),
    )

    assert response.status_code == 201, response.text
    body = response.json()
    assert body["status"] == "PENDING"
    assert body["office_id"] == office_id
    assert body["patient_id"] == patient_id
    assert body["service_date"] == service_date.isoformat()
    assert body["procedures"] == [
        {"id": body["procedures"][0]["id"], "code": "97110", "units": 2}
    ]
    assert request_count(db) == before + 1

    stored = db.execute(
        """
        SELECT status, office_id, patient_id, diagnosis_icd10, date_of_service
        FROM requests
        WHERE id = %s
        """,
        (body["id"],),
    ).fetchone()
    assert stored == ("PENDING", office_id, patient_id, "M54.50", service_date)

    lines = db.execute(
        "SELECT code, units FROM request_procedures WHERE request_id = %s ORDER BY id",
        (body["id"],),
    ).fetchall()
    assert lines == [("97110", 2)]

    audit = db.execute(
        """
        SELECT actor, detail
        FROM audit_events
        WHERE action = 'request.submitted' AND request_id = %s
        """,
        (body["id"],),
    ).fetchone()
    assert audit[0] == PROVIDER_SUBJECT
    assert audit[1]["office_id"] == office_id
    assert audit[1]["patient_id"] == patient_id
    assert audit[1]["procedure_count"] == 1


def test_coverage_must_cover_the_service_date_not_just_today(client, db):
    office_id, time_zone = office(db, "Demo Northeast Office")
    today = practice_local_date(time_zone)
    patient_id = create_patient(
        db,
        office_id=office_id,
        start=today + timedelta(days=5),
        end=today + timedelta(days=10),
    )

    response = client.post(
        "/authorization-requests",
        headers=auth(PROVIDER),
        json=payload(
            office_id=office_id,
            patient_id=patient_id,
            service_date=today + timedelta(days=7),
        ),
    )

    assert response.status_code == 201, response.text


@pytest.mark.parametrize(
    ("start_offset", "end_offset"),
    [(-60, -1), (30, None), (None, None)],
    ids=["expired", "not-started", "no-coverage"],
)
def test_inactive_coverage_is_rejected(client, db, start_offset, end_offset):
    office_id, time_zone = office(db, "Demo Northeast Office")
    today = practice_local_date(time_zone)
    start = None if start_offset is None else today + timedelta(days=start_offset)
    end = None if end_offset is None else today + timedelta(days=end_offset)
    patient_id = create_patient(
        db, office_id=office_id, start=start, end=end
    )
    before = request_count(db)

    response = client.post(
        "/authorization-requests",
        headers=auth(PROVIDER),
        json=payload(
            office_id=office_id,
            patient_id=patient_id,
            service_date=today + timedelta(days=7),
        ),
    )

    detail = assert_rejected(
        response,
        db,
        status=422,
        code="coverage_inactive_on_service_date",
    )
    assert "no active coverage" in detail["errors"][0]["message"]
    assert request_count(db) == before


def test_provider_may_only_submit_for_a_linked_office(client, db):
    office_id, time_zone = office(db, "Demo Pacific Office")
    today = practice_local_date(time_zone)
    patient_id = create_patient(
        db, office_id=office_id, start=today - timedelta(days=30)
    )
    before = request_count(db)

    response = client.post(
        "/authorization-requests",
        headers=auth(PROVIDER),
        json=payload(
            office_id=office_id,
            patient_id=patient_id,
            service_date=today + timedelta(days=7),
        ),
    )

    assert_rejected(
        response, db, status=403, code="caller_not_linked_to_office"
    )
    assert request_count(db) == before


def test_patient_must_be_linked_to_the_office(client, db):
    office_id, time_zone = office(db, "Demo Northeast Office")
    today = practice_local_date(time_zone)
    patient_id = create_patient(
        db,
        office_id=office_id,
        linked=False,
        start=today - timedelta(days=30),
    )
    before = request_count(db)

    response = client.post(
        "/authorization-requests",
        headers=auth(PROVIDER),
        json=payload(
            office_id=office_id,
            patient_id=patient_id,
            service_date=today + timedelta(days=7),
        ),
    )

    assert_rejected(
        response, db, status=422, code="patient_not_linked_to_office"
    )
    assert request_count(db) == before


def test_past_service_date_is_rejected(client, db):
    office_id, time_zone = office(db, "Demo Northeast Office")
    today = practice_local_date(time_zone)
    patient_id = create_patient(
        db, office_id=office_id, start=today - timedelta(days=30)
    )
    before = request_count(db)

    response = client.post(
        "/authorization-requests",
        headers=auth(PROVIDER),
        json=payload(
            office_id=office_id,
            patient_id=patient_id,
            service_date=today - timedelta(days=1),
        ),
    )

    detail = assert_rejected(
        response, db, status=422, code="service_date_in_past"
    )
    assert "retro review" in detail["errors"][0]["message"]
    assert request_count(db) == before


def test_service_date_more_than_one_year_out_is_rejected(client, db):
    office_id, time_zone = office(db, "Demo Northeast Office")
    today = practice_local_date(time_zone)
    patient_id = create_patient(
        db, office_id=office_id, start=today - timedelta(days=30)
    )
    service_date = one_year_from(today) + timedelta(days=1)
    before = request_count(db)

    response = client.post(
        "/authorization-requests",
        headers=auth(PROVIDER),
        json=payload(
            office_id=office_id,
            patient_id=patient_id,
            service_date=service_date,
        ),
    )

    detail = assert_rejected(
        response, db, status=422, code="service_date_too_far_ahead"
    )
    assert one_year_from(today).isoformat() in detail["errors"][0]["message"]
    assert request_count(db) == before


@pytest.mark.parametrize("units", [0, 31])
def test_units_outside_one_to_thirty_are_rejected(client, db, units):
    office_id, time_zone = office(db, "Demo Northeast Office")
    today = practice_local_date(time_zone)
    patient_id = create_patient(
        db, office_id=office_id, start=today - timedelta(days=30)
    )
    before = request_count(db)

    response = client.post(
        "/authorization-requests",
        headers=auth(PROVIDER),
        json=payload(
            office_id=office_id,
            patient_id=patient_id,
            service_date=today + timedelta(days=7),
            units=units,
        ),
    )

    assert_rejected(response, db, status=422, code="units_out_of_range")
    assert request_count(db) == before


@pytest.mark.parametrize(
    ("mutate", "expected_code"),
    [
        (
            lambda body: body.pop("diagnosis_code"),
            "diagnosis_code_required",
        ),
        (
            lambda body: body.update(
                {"procedures": [{"code": "abc", "units": 2}]}
            ),
            "procedure_code_format",
        ),
        (
            lambda body: body.update({"unexpected": True}),
            "unexpected_field",
        ),
        (
            lambda body: body.pop("procedures"),
            "procedures_required",
        ),
    ],
    ids=["missing-diagnosis", "bad-cpt", "extra-field", "missing-procedures"],
)
def test_bad_request_shape_is_rejected_without_an_audit_row(
    client, db, mutate, expected_code
):
    office_id, time_zone = office(db, "Demo Northeast Office")
    today = practice_local_date(time_zone)
    patient_id = create_patient(
        db, office_id=office_id, start=today - timedelta(days=30)
    )
    body = payload(
        office_id=office_id,
        patient_id=patient_id,
        service_date=today + timedelta(days=7),
    )
    mutate(body)
    before = rejection_count(db)

    response = client.post(
        "/authorization-requests", headers=auth(PROVIDER), json=body
    )

    assert response.status_code == 422, response.text
    detail = response.json()["detail"]
    assert expected_code in {error["code"] for error in detail["errors"]}
    assert rejection_count(db) == before


def test_submission_requires_a_provider_office_identity(client, db):
    office_id, time_zone = office(db, "Demo Northeast Office")
    today = practice_local_date(time_zone)
    body = payload(
        office_id=office_id,
        patient_id=1,
        service_date=today + timedelta(days=7),
    )

    for token, expected in (
        (None, 401),
        (MEMBER, 403),
        (ADMIN, 403),
        (REVIEWER, 403),
    ):
        headers = {} if token is None else auth(token)
        response = client.post(
            "/authorization-requests", headers=headers, json=body
        )
        assert response.status_code == expected, (token, response.text)

    assert (
        client.post(
            "/authorization-requests",
            headers=auth("demo:unknown|provider"),
            json=body,
        ).status_code
        == 401
    )
    assert (
        client.post(
            "/authorization-requests",
            headers=auth("demo:member:alex|provider"),
            json=body,
        ).status_code
        == 403
    )
