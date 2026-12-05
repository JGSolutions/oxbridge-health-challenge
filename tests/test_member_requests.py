"""Member surface integration tests against the disposable database."""

from datetime import timedelta
from uuid import uuid4

import pytest

from app.domain.validation import practice_local_date

PROVIDER = "demo:office:submitter|provider"
REVIEWER = "demo:reviewer:taylor|reviewer"


def auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def office(db, name: str = "Demo Northeast Office") -> tuple[int, str]:
    return db.execute(
        "SELECT id, time_zone FROM offices WHERE name = %s", (name,)
    ).fetchone()


def create_patient(db, *, office_id: int) -> int:
    patient_id = db.execute(
        "INSERT INTO patients (name) VALUES (%s) RETURNING id",
        (f"Member Test Patient {uuid4().hex}",),
    ).fetchone()[0]
    db.execute(
        "INSERT INTO office_patients (office_id, patient_id) VALUES (%s, %s)",
        (office_id, patient_id),
    )
    db.execute(
        "INSERT INTO coverage (patient_id, start_date, end_date) VALUES (%s, %s, NULL)",
        (patient_id, practice_local_date("America/New_York") - timedelta(days=30)),
    )
    return patient_id


def create_member(db, patient_id: int) -> str:
    """Create a portal login for a patient and return its bearer token."""
    subject = f"test:member:{uuid4().hex}"
    user_id = db.execute(
        """
        INSERT INTO users (identity_subject, role_name, display_name)
        VALUES (%s, 'member', %s)
        RETURNING id
        """,
        (subject, "Member Test Login"),
    ).fetchone()[0]
    db.execute(
        "INSERT INTO user_patients (user_id, patient_id) VALUES (%s, %s)",
        (user_id, patient_id),
    )
    return f"{subject}|member"


def create_request(
    client,
    db,
    *,
    patient_id: int,
    clinical_note: str | None = None,
    procedures: list[dict] | None = None,
) -> dict:
    office_id, time_zone = office(db)
    body = {
        "office_id": office_id,
        "patient_id": patient_id,
        "diagnosis_code": "M54.50",
        "service_date": (
            practice_local_date(time_zone) + timedelta(days=7)
        ).isoformat(),
        "procedures": procedures or [{"code": "97110", "units": 2}],
    }
    if clinical_note is not None:
        body["clinical_note"] = clinical_note
    response = client.post(
        "/authorization-requests", headers=auth(PROVIDER), json=body
    )
    assert response.status_code == 201, response.text
    return response.json()


def decide(client, request_id: int, decisions: list[dict]) -> dict:
    claimed = client.post(
        f"/reviewer/requests/{request_id}/claim", headers=auth(REVIEWER)
    )
    assert claimed.status_code == 200, claimed.text
    response = client.post(
        f"/reviewer/requests/{request_id}/decision",
        headers=auth(REVIEWER),
        json={"procedures": decisions},
    )
    assert response.status_code == 200, response.text
    return response.json()


def test_member_sees_only_their_own_requests(client, db):
    office_id, _ = office(db)
    mine = create_patient(db, office_id=office_id)
    theirs = create_patient(db, office_id=office_id)
    token = create_member(db, mine)

    first = create_request(client, db, patient_id=mine)
    second = create_request(client, db, patient_id=mine)
    someone_elses = create_request(client, db, patient_id=theirs)

    listed = client.get("/member/requests", headers=auth(token))
    assert listed.status_code == 200, listed.text
    assert [entry["id"] for entry in listed.json()] == [
        second["id"],
        first["id"],
    ]

    hidden = client.get(
        f"/member/requests/{someone_elses['id']}", headers=auth(token)
    )
    assert hidden.status_code == 404, hidden.text
    assert hidden.json()["detail"] == "Request not found."

    missing = client.get("/member/requests/999999", headers=auth(token))
    assert missing.status_code == 404, missing.text


def test_member_sees_the_decision_but_not_the_reviewer_reasoning(client, db):
    office_id, _ = office(db)
    patient = create_patient(db, office_id=office_id)
    token = create_member(db, patient)
    note = "Internal clinical note: patient reports flare since Tuesday."
    reason = "Not medically necessary at this time"

    request = create_request(
        client,
        db,
        patient_id=patient,
        clinical_note=note,
        procedures=[{"code": "97110", "units": 2}, {"code": "J9035", "units": 1}],
    )
    procedures = request["procedures"]
    decided = decide(
        client,
        request["id"],
        [
            {"procedure_id": procedures[0]["id"], "decision": "APPROVED"},
            {
                "procedure_id": procedures[1]["id"],
                "decision": "DENIED",
                "reason": reason,
            },
        ],
    )
    # The reviewer's answer carries the internal fields; the member's must not.
    assert decided["procedures"][1]["denial_reason"] == reason

    response = client.get(
        f"/member/requests/{request['id']}", headers=auth(token)
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert set(body) == {
        "id",
        "status",
        "diagnosis_code",
        "service_date",
        "submitted_at",
        "procedures",
    }
    assert body["status"] == "DECIDED"
    assert [procedure["decision"] for procedure in body["procedures"]] == [
        "APPROVED",
        "DENIED",
    ]
    for procedure in body["procedures"]:
        assert set(procedure) == {"id", "code", "units", "decision"}

    listed = client.get("/member/requests", headers=auth(token))
    assert listed.status_code == 200, listed.text
    assert listed.json()[0]["procedures"] == body["procedures"]

    # The withheld text is stored, so its absence above is the projection.
    stored_reason, stored_note = db.execute(
        """
        SELECT
            (SELECT denial_reason FROM request_procedures
             WHERE request_id = %s AND decision = 'DENIED'),
            (SELECT clinical_note FROM requests WHERE id = %s)
        """,
        (request["id"], request["id"]),
    ).fetchone()
    assert stored_reason == reason
    assert stored_note == note
    assert reason not in response.text
    assert note not in response.text


def test_member_surface_requires_a_member_identity(client, db):
    for token, expected in (
        (None, 401),
        (PROVIDER, 403),
        (REVIEWER, 403),
        ("demo:admin:ops|admin", 403),
        ("demo:unknown|member", 401),
        # A token cannot promote an account that is not a member.
        ("demo:office:submitter|member", 403),
    ):
        headers = {} if token is None else auth(token)
        response = client.get("/member/requests", headers=headers)
        assert response.status_code == expected, (token, response.text)


def test_member_login_without_a_patient_link_is_told_so(client, db):
    subject = f"test:member:{uuid4().hex}"
    db.execute(
        """
        INSERT INTO users (identity_subject, role_name, display_name)
        VALUES (%s, 'member', %s)
        """,
        (subject, "Unlinked Member Login"),
    )

    response = client.get("/member/requests", headers=auth(f"{subject}|member"))
    assert response.status_code == 404, response.text
    assert "No patient record is linked" in response.json()["detail"]
