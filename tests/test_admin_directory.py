"""Admin read surface integration tests against the disposable database."""

from datetime import timedelta
from uuid import uuid4

from app.domain.validation import practice_local_date

ADMIN = "demo:admin:ops|admin"
NORTHEAST = "demo:office:submitter|provider"
PACIFIC = "demo:office:pacific|provider"
MEMBER = "demo:member:alex|member"
REVIEWER = "demo:reviewer:taylor|reviewer"


def auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def office(db, name: str) -> tuple[int, str]:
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
        (f"Admin Directory Test Patient {uuid4().hex}",),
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
    token: str = NORTHEAST,
    office_name: str = "Demo Northeast Office",
    patient_id: int | None = None,
    clinical_note: str | None = None,
) -> dict:
    office_id, time_zone = office(db, office_name)
    if patient_id is None:
        patient_id = create_patient(db, office_id=office_id)

    body = {
        "office_id": office_id,
        "patient_id": patient_id,
        "diagnosis_code": "M54.50",
        "service_date": (practice_local_date(time_zone) + timedelta(days=7)).isoformat(),
        "procedures": [{"code": "97110", "units": 2}],
    }
    if clinical_note is not None:
        body["clinical_note"] = clinical_note

    response = client.post("/authorization-requests", headers=auth(token), json=body)
    assert response.status_code == 201, response.text
    return response.json()


def test_admin_lists_every_request_and_filters_it(client, db):
    northeast_id, _ = office(db, "Demo Northeast Office")
    pacific_id, _ = office(db, "Demo Pacific Office")
    robin = reviewer_id(db, "demo:reviewer:robin")

    pending = create_request(client, db)
    pacific = create_request(
        client, db, token=PACIFIC, office_name="Demo Pacific Office"
    )
    assigned = create_request(client, db)
    reassigned = client.post(
        f"/admin/requests/{assigned['id']}/reassign",
        headers=auth(ADMIN),
        json={"reviewer_id": robin},
    )
    assert reassigned.status_code == 200, reassigned.text

    listed = client.get("/admin/requests", headers=auth(ADMIN))
    assert listed.status_code == 200, listed.text
    entries = {entry["id"]: entry for entry in listed.json()}
    assert {pending["id"], pacific["id"], assigned["id"]} <= entries.keys()
    # Newest first: the reassigned request was submitted last.
    ids = [entry["id"] for entry in listed.json()]
    assert ids.index(assigned["id"]) < ids.index(pending["id"])

    assert entries[assigned["id"]]["status"] == "IN_REVIEW"
    assert entries[assigned["id"]]["assigned_reviewer_id"] == robin
    assert entries[assigned["id"]]["assigned_reviewer_name"] == "Robin Nurse"
    assert entries[assigned["id"]]["office_name"] == "Demo Northeast Office"
    assert entries[assigned["id"]]["patient_name"].startswith(
        "Admin Directory Test Patient"
    )

    by_status = client.get(
        "/admin/requests", params={"status": "PENDING"}, headers=auth(ADMIN)
    )
    assert by_status.status_code == 200, by_status.text
    status_ids = {entry["id"] for entry in by_status.json()}
    assert pending["id"] in status_ids
    assert assigned["id"] not in status_ids
    assert all(entry["status"] == "PENDING" for entry in by_status.json())

    by_reviewer = client.get(
        "/admin/requests", params={"reviewer_id": robin}, headers=auth(ADMIN)
    )
    assert by_reviewer.status_code == 200, by_reviewer.text
    reviewer_ids = {entry["id"] for entry in by_reviewer.json()}
    assert assigned["id"] in reviewer_ids
    assert pending["id"] not in reviewer_ids

    by_office = client.get(
        "/admin/requests", params={"office_id": northeast_id}, headers=auth(ADMIN)
    )
    assert by_office.status_code == 200, by_office.text
    assert pacific["id"] not in {entry["id"] for entry in by_office.json()}
    assert all(entry["office_id"] == northeast_id for entry in by_office.json())
    assert pacific["office_id"] == pacific_id

    combined = client.get(
        "/admin/requests",
        params={"status": "IN_REVIEW", "reviewer_id": robin, "office_id": northeast_id},
        headers=auth(ADMIN),
    )
    assert combined.status_code == 200, combined.text
    combined_ids = {entry["id"] for entry in combined.json()}
    assert combined_ids == {assigned["id"]}

    invalid = client.get(
        "/admin/requests", params={"status": "OPEN"}, headers=auth(ADMIN)
    )
    assert invalid.status_code == 422, invalid.text
    assert "message" in invalid.json()["detail"]


def test_admin_reads_one_request_in_full(client, db):
    note = "Admin detail note: flare since Tuesday."
    request = create_request(client, db, clinical_note=note)

    response = client.get(
        f"/admin/requests/{request['id']}", headers=auth(ADMIN)
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["id"] == request["id"]
    assert body["status"] == "PENDING"
    assert body["clinical_note"] == note
    assert body["assigned_reviewer_id"] is None
    assert body["assigned_reviewer_name"] is None
    assert body["office_name"] == "Demo Northeast Office"
    assert body["patient_name"].startswith("Admin Directory Test Patient")
    assert [procedure["code"] for procedure in body["procedures"]] == ["97110"]
    assert body["procedures"][0]["decision"] is None

    missing = client.get("/admin/requests/999999", headers=auth(ADMIN))
    assert missing.status_code == 404, missing.text
    assert missing.json()["detail"] == "Request not found."


def test_admin_reviewer_directory_shows_the_patients_each_treats(client, db):
    response = client.get("/admin/reviewers", headers=auth(ADMIN))
    assert response.status_code == 200, response.text
    directory = {entry["name"]: entry for entry in response.json()}

    assert set(directory) >= {
        "Morgan Physician",
        "Taylor Clinician",
        "Robin Nurse",
        "Jamie Specialist",
    }
    assert [entry["name"] for entry in response.json()] == sorted(directory)

    morgan = directory["Morgan Physician"]
    assert morgan["id"] == reviewer_id(db, "demo:reviewer:morgan")
    assert [patient["name"] for patient in morgan["patients"]] == ["Alex Example"]
    assert [patient["name"] for patient in directory["Taylor Clinician"]["patients"]] == [
        "Casey Sample"
    ]
    assert directory["Robin Nurse"]["patients"] == []

    # The conflict the directory warns about: Morgan treats Alex, so a request
    # for Alex shows Alex in Morgan's list and would be refused if assigned.
    office_id, _ = office(db, "Demo Northeast Office")
    alex = db.execute("SELECT id FROM patients WHERE name = 'Alex Example'").fetchone()[0]
    request = create_request(client, db, patient_id=alex)
    assert request["patient_id"] == alex
    assert alex in {patient["id"] for patient in morgan["patients"]}
    assert office_id


def test_admin_read_surface_requires_an_admin_identity(client, db):
    for token, expected in (
        (None, 401),
        (MEMBER, 403),
        (NORTHEAST, 403),
        (REVIEWER, 403),
        ("demo:unknown|admin", 401),
        ("demo:member:alex|admin", 403),
    ):
        headers = {} if token is None else auth(token)
        for path in ("/admin/requests", "/admin/requests/1", "/admin/reviewers"):
            response = client.get(path, headers=headers)
            assert response.status_code == expected, (token, path, response.text)
