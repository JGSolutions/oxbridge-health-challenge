"""Admin reassignment integration tests against the disposable database."""

from datetime import timedelta
from uuid import uuid4

import pytest

from app.domain.validation import practice_local_date

ADMIN = "demo:admin:ops|admin"
PROVIDER = "demo:office:submitter|provider"
MEMBER = "demo:member:alex|member"
REVIEWER = "demo:reviewer:taylor|reviewer"
ADMIN_SUBJECT = "demo:admin:ops"


def auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def office(db, name: str = "Demo Northeast Office") -> tuple[int, str]:
    return db.execute(
        "SELECT id, time_zone FROM offices WHERE name = %s", (name,)
    ).fetchone()


def reviewer_id(db, subject: str) -> int:
    return db.execute(
        """
        SELECT x.reviewer_id
        FROM user_reviewers x
        JOIN users u ON u.id = x.user_id
        WHERE u.identity_subject = %s
        """,
        (subject,),
    ).fetchone()[0]


def create_patient(db, *, office_id: int) -> int:
    patient_id = db.execute(
        "INSERT INTO patients (name) VALUES (%s) RETURNING id",
        (f"Admin Test Patient {uuid4().hex}",),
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


def create_request(client, db, *, patient_id: int | None = None):
    office_id, time_zone = office(db)
    today = practice_local_date(time_zone)
    if patient_id is None:
        patient_id = create_patient(db, office_id=office_id)
    response = client.post(
        "/authorization-requests",
        headers=auth(PROVIDER),
        json={
            "office_id": office_id,
            "patient_id": patient_id,
            "diagnosis_code": "M54.50",
            "service_date": (today + timedelta(days=7)).isoformat(),
            "procedures": [{"code": "97110", "units": 2}],
        },
    )
    assert response.status_code == 201, response.text
    return response.json()


def reassignment_audit(db, request_id: int):
    return db.execute(
        """
        SELECT at, actor, detail
        FROM audit_events
        WHERE action = 'review.reassigned' AND request_id = %s
        ORDER BY id DESC
        LIMIT 1
        """,
        (request_id,),
    ).fetchone()


def reassignment_count(db, request_id: int | None = None):
    if request_id is None:
        return db.execute(
            "SELECT count(*) FROM audit_events WHERE action = 'review.reassigned'"
        ).fetchone()[0]
    return db.execute(
        """
        SELECT count(*) FROM audit_events
        WHERE action = 'review.reassigned' AND request_id = %s
        """,
        (request_id,),
    ).fetchone()[0]


def test_admin_can_assign_and_reassign_a_pending_request(client, db):
    request = create_request(client, db)
    robin = reviewer_id(db, "demo:reviewer:robin")
    taylor = reviewer_id(db, "demo:reviewer:taylor")

    assigned = client.post(
        f"/admin/requests/{request['id']}/reassign",
        headers=auth(ADMIN),
        json={"reviewer_id": robin},
    )
    assert assigned.status_code == 200, assigned.text
    body = assigned.json()
    assert body["status"] == "IN_REVIEW"
    assert body["assigned_reviewer_id"] == robin
    assert all(p["decision"] is None for p in body["procedures"])

    audit_at, actor, detail = reassignment_audit(db, request["id"])
    assert audit_at is not None
    assert actor == ADMIN_SUBJECT
    assert detail["from_reviewer_id"] is None
    assert detail["to_reviewer_id"] == robin
    assert detail["reviewer_id"] == robin
    assert detail["previous_status"] == "PENDING"
    assert detail["status"] == "IN_REVIEW"

    same = client.post(
        f"/admin/requests/{request['id']}/reassign",
        headers=auth(ADMIN),
        json={"reviewer_id": robin},
    )
    assert same.status_code == 200
    assert reassignment_count(db, request["id"]) == 1

    handed_to_taylor = client.post(
        f"/admin/requests/{request['id']}/reassign",
        headers=auth(ADMIN),
        json={"to_reviewer_id": taylor},
    )
    assert handed_to_taylor.status_code == 200, handed_to_taylor.text
    assert handed_to_taylor.json()["assigned_reviewer_id"] == taylor

    _, _, latest = reassignment_audit(db, request["id"])
    assert latest["from_reviewer_id"] == robin
    assert latest["to_reviewer_id"] == taylor
    assert latest["previous_status"] == "IN_REVIEW"
    assert latest["status"] == "IN_REVIEW"

    stored = db.execute(
        "SELECT status, assigned_reviewer_id FROM requests WHERE id = %s",
        (request["id"],),
    ).fetchone()
    assert stored == ("IN_REVIEW", taylor)


def test_admin_cannot_assign_a_reviewer_who_treats_the_patient(client, db):
    office_id, _ = office(db)
    alex = db.execute(
        "SELECT id FROM patients WHERE name = 'Alex Example'"
    ).fetchone()[0]
    request = create_request(client, db, patient_id=alex)
    morgan = reviewer_id(db, "demo:reviewer:morgan")
    before = reassignment_count(db)

    response = client.post(
        f"/admin/requests/{request['id']}/reassign",
        headers=auth(ADMIN),
        json={"reviewer_id": morgan},
    )
    assert response.status_code == 422, response.text
    assert "treats this patient" in response.json()["detail"]
    assert reassignment_count(db) == before

    stored = db.execute(
        "SELECT status, assigned_reviewer_id FROM requests WHERE id = %s",
        (request["id"],),
    ).fetchone()
    assert stored == ("PENDING", None)


def test_admin_cannot_reassign_a_decided_request(client, db):
    request = create_request(client, db)
    taylor = reviewer_id(db, "demo:reviewer:taylor")
    robin = reviewer_id(db, "demo:reviewer:robin")

    claimed = client.post(
        f"/reviewer/requests/{request['id']}/claim",
        headers=auth("demo:reviewer:taylor|reviewer"),
    )
    assert claimed.status_code == 200, claimed.text
    claim_audit = db.execute(
        """
        SELECT actor, detail FROM audit_events
        WHERE action = 'review.claimed' AND request_id = %s
        ORDER BY id DESC LIMIT 1
        """,
        (request["id"],),
    ).fetchone()
    assert claim_audit[0] == "demo:reviewer:taylor"
    assert claim_audit[1]["reviewer_id"] == taylor
    assert claim_audit[1]["from_reviewer_id"] is None
    assert claim_audit[1]["to_reviewer_id"] == taylor

    procedures = claimed.json()["procedures"]
    decided = client.post(
        f"/reviewer/requests/{request['id']}/decision",
        headers=auth("demo:reviewer:taylor|reviewer"),
        json={
            "procedures": [
                {"procedure_id": p["id"], "decision": "APPROVED"}
                for p in procedures
            ]
        },
    )
    assert decided.status_code == 200, decided.text

    decision_audit = db.execute(
        """
        SELECT actor, detail FROM audit_events
        WHERE action = 'review.decided' AND request_id = %s
        ORDER BY id DESC LIMIT 1
        """,
        (request["id"],),
    ).fetchone()
    assert decision_audit[0] == "demo:reviewer:taylor"
    assert decision_audit[1]["reviewer_id"] == taylor
    assert len(decision_audit[1]["procedures"]) == len(procedures)
    assert decision_audit[1]["previous_status"] == "IN_REVIEW"
    assert decision_audit[1]["status"] == "DECIDED"

    before = reassignment_count(db)
    response = client.post(
        f"/admin/requests/{request['id']}/reassign",
        headers=auth(ADMIN),
        json={"reviewer_id": robin},
    )
    assert response.status_code == 409, response.text
    assert "decisions are final" in response.json()["detail"]
    assert reassignment_count(db) == before

    stored = db.execute(
        "SELECT status, assigned_reviewer_id FROM requests WHERE id = %s",
        (request["id"],),
    ).fetchone()
    assert stored == ("DECIDED", taylor)


def test_admin_reassignment_requires_admin_identity(client, db):
    request = create_request(client, db)
    body = {"reviewer_id": reviewer_id(db, "demo:reviewer:robin")}

    for token, expected in (
        (None, 401),
        (MEMBER, 403),
        (PROVIDER, 403),
        (REVIEWER, 403),
    ):
        headers = {} if token is None else auth(token)
        response = client.post(
            f"/admin/requests/{request['id']}/reassign",
            headers=headers,
            json=body,
        )
        assert response.status_code == expected, (token, response.text)

    assert (
        client.post(
            f"/admin/requests/{request['id']}/reassign",
            headers=auth("demo:unknown|admin"),
            json=body,
        ).status_code
        == 401
    )
    assert (
        client.post(
            f"/admin/requests/{request['id']}/reassign",
            headers=auth("demo:member:alex|admin"),
            json=body,
        ).status_code
        == 403
    )


def test_admin_reassignment_rejects_unknown_target_and_request(client, db):
    request = create_request(client, db)
    before = reassignment_count(db)

    target = client.post(
        f"/admin/requests/{request['id']}/reassign",
        headers=auth(ADMIN),
        json={"reviewer_id": 999999},
    )
    assert target.status_code == 422, target.text
    assert "does not exist" in target.json()["detail"]
    assert reassignment_count(db) == before

    missing = client.post(
        "/admin/requests/999999/reassign",
        headers=auth(ADMIN),
        json={"reviewer_id": 1},
    )
    assert missing.status_code == 404
