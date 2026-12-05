"""Provider-office read surface integration tests against the disposable database."""

from datetime import timedelta
from uuid import uuid4

from app.domain.validation import practice_local_date

NORTHEAST = "demo:office:submitter|provider"
PACIFIC = "demo:office:pacific|provider"
REVIEWER = "demo:reviewer:taylor|reviewer"


def auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def office(db, name: str) -> tuple[int, str]:
    return db.execute(
        "SELECT id, time_zone FROM offices WHERE name = %s", (name,)
    ).fetchone()


def create_patient(db, *, office_id: int) -> int:
    patient_id = db.execute(
        "INSERT INTO patients (name) VALUES (%s) RETURNING id",
        (f"Office Read Test Patient {uuid4().hex}",),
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


def create_request(
    client,
    db,
    *,
    token: str,
    office_id: int,
    time_zone: str,
    patient_id: int,
    clinical_note: str | None = None,
    procedures: list[dict] | None = None,
) -> dict:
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
        "/authorization-requests", headers=auth(token), json=body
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


def test_office_sees_its_own_offices_requests_and_no_others(client, db):
    northeast_id, northeast_tz = office(db, "Demo Northeast Office")
    patient = create_patient(db, office_id=northeast_id)

    first = create_request(
        client,
        db,
        token=NORTHEAST,
        office_id=northeast_id,
        time_zone=northeast_tz,
        patient_id=patient,
    )
    second = create_request(
        client,
        db,
        token=NORTHEAST,
        office_id=northeast_id,
        time_zone=northeast_tz,
        patient_id=patient,
    )

    listed = client.get("/authorization-requests", headers=auth(NORTHEAST))
    assert listed.status_code == 200, listed.text
    bodies = listed.json()
    ids = [entry["id"] for entry in bodies]
    # Newest first, relative to each other; the shared test database may hold
    # requests submitted by other tests for the same office.
    assert ids.index(second["id"]) < ids.index(first["id"])
    assert all(entry["office_id"] == northeast_id for entry in bodies)
    submitted = next(entry for entry in bodies if entry["id"] == first["id"])
    assert submitted["patient_id"] == patient

    # The other office's login does not see this office's requests at all.
    other = client.get("/authorization-requests", headers=auth(PACIFIC))
    assert other.status_code == 200, other.text
    assert first["id"] not in [entry["id"] for entry in other.json()]

    hidden = client.get(
        f"/authorization-requests/{first['id']}", headers=auth(PACIFIC)
    )
    assert hidden.status_code == 404, hidden.text
    assert hidden.json()["detail"] == "Request not found."


def test_office_may_narrow_the_list_to_one_linked_office(client, db):
    northeast_id, northeast_tz = office(db, "Demo Northeast Office")
    pacific_id, pacific_tz = office(db, "Demo Pacific Office")

    northeast_request = create_request(
        client,
        db,
        token=NORTHEAST,
        office_id=northeast_id,
        time_zone=northeast_tz,
        patient_id=create_patient(db, office_id=northeast_id),
    )
    pacific_request = create_request(
        client,
        db,
        token=PACIFIC,
        office_id=pacific_id,
        time_zone=pacific_tz,
        patient_id=create_patient(db, office_id=pacific_id),
    )

    filtered = client.get(
        "/authorization-requests",
        params={"office_id": northeast_id},
        headers=auth(NORTHEAST),
    )
    assert filtered.status_code == 200, filtered.text
    filtered_ids = [entry["id"] for entry in filtered.json()]
    assert northeast_request["id"] in filtered_ids
    assert pacific_request["id"] not in filtered_ids
    assert all(entry["office_id"] == northeast_id for entry in filtered.json())

    # A filter naming an office the caller is not linked to answers 404, so the
    # surface cannot be used to probe another office's requests.
    foreign = client.get(
        "/authorization-requests",
        params={"office_id": pacific_id},
        headers=auth(NORTHEAST),
    )
    assert foreign.status_code == 404, foreign.text
    assert foreign.json()["detail"] == "Office not found."
    assert str(pacific_request["id"]) not in foreign.text


def test_office_sees_the_denial_reason(client, db):
    northeast_id, northeast_tz = office(db, "Demo Northeast Office")
    patient = create_patient(db, office_id=northeast_id)
    note = "Office note: patient reports flare since Tuesday."
    reason = "Not medically necessary at this time"

    request = create_request(
        client,
        db,
        token=NORTHEAST,
        office_id=northeast_id,
        time_zone=northeast_tz,
        patient_id=patient,
        clinical_note=note,
        procedures=[{"code": "97110", "units": 2}, {"code": "J9035", "units": 1}],
    )
    procedures = request["procedures"]
    decide(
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

    response = client.get(
        f"/authorization-requests/{request['id']}", headers=auth(NORTHEAST)
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert set(body) == {
        "id",
        "office_id",
        "patient_id",
        "status",
        "diagnosis_code",
        "service_date",
        "clinical_note",
        "submitted_at",
        "procedures",
    }
    assert body["status"] == "DECIDED"
    assert body["clinical_note"] == note
    approved, denied = body["procedures"]
    assert set(approved) == {
        "id",
        "code",
        "units",
        "decision",
        "denial_reason",
        "decided_at",
    }
    assert approved["decision"] == "APPROVED"
    assert approved["denial_reason"] is None
    assert approved["decided_at"] is not None
    assert denied["decision"] == "DENIED"
    assert denied["denial_reason"] == reason

    listed = client.get("/authorization-requests", headers=auth(NORTHEAST))
    assert listed.status_code == 200, listed.text
    listed_body = next(
        entry for entry in listed.json() if entry["id"] == request["id"]
    )
    assert listed_body["procedures"] == body["procedures"]


def test_office_surface_requires_a_provider_identity(client, db):
    for token, expected in (
        (None, 401),
        ("demo:member:alex|member", 403),
        (REVIEWER, 403),
        ("demo:admin:ops|admin", 403),
        ("demo:unknown|provider", 401),
        # A token cannot promote an account that is not a provider.
        ("demo:office:submitter|member", 403),
    ):
        headers = {} if token is None else auth(token)
        listed = client.get("/authorization-requests", headers=headers)
        assert listed.status_code == expected, (token, listed.text)
        detail = client.get("/authorization-requests/1", headers=headers)
        assert detail.status_code == expected, (token, detail.text)


def test_provider_login_without_an_office_link_is_told_so(client, db):
    subject = f"test:office:{uuid4().hex}"
    db.execute(
        """
        INSERT INTO users (identity_subject, role_name, display_name)
        VALUES (%s, 'provider', %s)
        """,
        (subject, "Unlinked Office Login"),
    )

    response = client.get(
        "/authorization-requests", headers=auth(f"{subject}|provider")
    )
    assert response.status_code == 404, response.text
    assert "No office is linked" in response.json()["detail"]
