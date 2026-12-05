"""Direct-SQL enforcement tests for the database audit triggers."""

from datetime import timedelta
from uuid import uuid4

import psycopg
import pytest

from app.domain.validation import practice_local_date

PROVIDER = "demo:office:submitter|provider"
TAYLOR = "demo:reviewer:taylor|reviewer"


def auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def create_request(client, db):
    office_id, time_zone = db.execute(
        "SELECT id, time_zone FROM offices WHERE name = 'Demo Northeast Office'"
    ).fetchone()
    today = practice_local_date(time_zone)
    patient_id = db.execute(
        "INSERT INTO patients (name) VALUES (%s) RETURNING id",
        (f"DB Audit Patient {uuid4().hex}",),
    ).fetchone()[0]
    db.execute(
        "INSERT INTO office_patients (office_id, patient_id) VALUES (%s, %s)",
        (office_id, patient_id),
    )
    db.execute(
        "INSERT INTO coverage (patient_id, start_date, end_date) VALUES (%s, %s, NULL)",
        (patient_id, today - timedelta(days=30)),
    )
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


def test_direct_assignment_without_actor_is_rejected(client, db):
    request = create_request(client, db)
    taylor = reviewer_id(db, "demo:reviewer:taylor")

    with pytest.raises(psycopg.errors.RaiseException, match="app.actor"):
        db.execute(
            "UPDATE requests SET assigned_reviewer_id = %s WHERE id = %s",
            (taylor, request["id"]),
        )

    stored = db.execute(
        "SELECT status, assigned_reviewer_id FROM requests WHERE id = %s",
        (request["id"],),
    ).fetchone()
    assert stored == ("PENDING", None)


def test_request_cannot_be_decided_without_decided_procedures(client, db):
    request = create_request(client, db)
    taylor = reviewer_id(db, "demo:reviewer:taylor")
    db.execute("SELECT set_config('app.actor', %s, false)", ("test:admin",))
    db.execute(
        "SELECT set_config('app.audit_action', %s, false)",
        ("review.reassigned",),
    )

    assigned = client.post(
        f"/admin/requests/{request['id']}/reassign",
        headers=auth("demo:admin:ops|admin"),
        json={"reviewer_id": taylor},
    )
    assert assigned.status_code == 200, assigned.text

    with pytest.raises(
        psycopg.errors.RaiseException, match="every procedure must be decided"
    ):
        db.execute(
            "UPDATE requests SET status = 'DECIDED' WHERE id = %s",
            (request["id"],),
        )

    stored = db.execute(
        "SELECT status, assigned_reviewer_id FROM requests WHERE id = %s",
        (request["id"],),
    ).fetchone()
    assert stored == ("IN_REVIEW", taylor)


def test_direct_procedure_decision_without_audit_is_rejected(client, db):
    request = create_request(client, db)
    taylor = reviewer_id(db, "demo:reviewer:taylor")
    procedure_id = db.execute(
        "SELECT id FROM request_procedures WHERE request_id = %s ORDER BY id LIMIT 1",
        (request["id"],),
    ).fetchone()[0]
    db.execute("SELECT set_config('app.actor', %s, false)", ("test:reviewer",))

    with pytest.raises(
        psycopg.errors.RaiseException, match="review.decided audit event"
    ):
        db.execute(
            """
            UPDATE request_procedures
            SET decision = 'APPROVED',
                denial_reason = NULL,
                decided_by = %s,
                decided_at = now()
            WHERE id = %s
            """,
            (taylor, procedure_id),
        )

    stored = db.execute(
        "SELECT decision FROM request_procedures WHERE id = %s",
        (procedure_id,),
    ).fetchone()[0]
    assert stored is None


def test_decided_procedure_cannot_be_changed_or_request_deleted(client, db):
    request = create_request(client, db)
    claimed = client.post(
        f"/reviewer/requests/{request['id']}/claim", headers=auth(TAYLOR)
    )
    assert claimed.status_code == 200, claimed.text
    procedures = claimed.json()["procedures"]
    decided = client.post(
        f"/reviewer/requests/{request['id']}/decision",
        headers=auth(TAYLOR),
        json={
            "procedures": [
                {"procedure_id": p["id"], "decision": "APPROVED"}
                for p in procedures
            ]
        },
    )
    assert decided.status_code == 200, decided.text
    procedure_id = procedures[0]["id"]

    with pytest.raises(
        psycopg.errors.RaiseException, match="decided procedures are final"
    ):
        db.execute(
            "UPDATE request_procedures SET units = 3 WHERE id = %s",
            (procedure_id,),
        )

    with pytest.raises(
        psycopg.errors.RaiseException, match="requests cannot be deleted"
    ):
        db.execute("DELETE FROM requests WHERE id = %s", (request["id"],))

    stored = db.execute(
        """
        SELECT r.status, rp.units, rp.decision
        FROM requests r
        JOIN request_procedures rp ON rp.request_id = r.id
        WHERE r.id = %s
        ORDER BY rp.id
        LIMIT 1
        """,
        (request["id"],),
    ).fetchone()
    assert stored == ("DECIDED", 2, "APPROVED")
