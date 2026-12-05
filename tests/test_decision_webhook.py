"""Office decision webhooks: delivery, signature, retries, and the audit trail."""

from __future__ import annotations

import hashlib
import hmac
import json
import threading
from collections import deque
from datetime import timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from uuid import uuid4

import pytest

from app.domain import notifications
from app.domain.validation import practice_local_date

PROVIDER = "demo:office:submitter|provider"
REVIEWER = "demo:reviewer:taylor|reviewer"
SECRET = "demo-office-webhook-secret"


def auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture(autouse=True)
def no_retry_delay(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(notifications, "BACKOFF_SECONDS", 0.0)


@pytest.fixture(autouse=True)
def clear_webhooks(db):
    """Each test starts and ends with no office webhook configured."""
    db.execute("UPDATE offices SET webhook_url = NULL, webhook_secret = NULL")
    yield
    db.execute("UPDATE offices SET webhook_url = NULL, webhook_secret = NULL")


@pytest.fixture
def webhook_server():
    """A local endpoint that records deliveries and replays scripted statuses."""
    received: list[tuple[bytes, dict[str, str]]] = []
    statuses: deque[int] = deque()

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            body = self.rfile.read(length)
            received.append(
                (body, {key.lower(): value for key, value in self.headers.items()})
            )
            status = statuses.popleft() if statuses else 200
            self.send_response(status)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, *args: object) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield SimpleNamespace(
            url=f"http://127.0.0.1:{server.server_port}/decision-webhook",
            received=received,
            statuses=statuses,
        )
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def office(db, name: str = "Demo Northeast Office") -> tuple[int, str]:
    return db.execute(
        "SELECT id, time_zone FROM offices WHERE name = %s", (name,)
    ).fetchone()


def configure_webhook(
    db, office_id: int, url: str, secret: str | None = SECRET
) -> None:
    db.execute(
        "UPDATE offices SET webhook_url = %s, webhook_secret = %s WHERE id = %s",
        (url, secret, office_id),
    )


def create_request(client, db, *, office_id: int, time_zone: str) -> dict:
    patient_id = db.execute(
        "INSERT INTO patients (name) VALUES (%s) RETURNING id",
        (f"Webhook Test Patient {uuid4().hex}",),
    ).fetchone()[0]
    db.execute(
        "INSERT INTO office_patients (office_id, patient_id) VALUES (%s, %s)",
        (office_id, patient_id),
    )
    db.execute(
        "INSERT INTO coverage (patient_id, start_date, end_date) VALUES (%s, %s, NULL)",
        (patient_id, practice_local_date(time_zone) - timedelta(days=30)),
    )
    response = client.post(
        "/authorization-requests",
        headers=auth(PROVIDER),
        json={
            "office_id": office_id,
            "patient_id": patient_id,
            "diagnosis_code": "M54.50",
            "service_date": (
                practice_local_date(time_zone) + timedelta(days=7)
            ).isoformat(),
            "procedures": [
                {"code": "97110", "units": 2},
                {"code": "J9035", "units": 1},
            ],
        },
    )
    assert response.status_code == 201, response.text
    return response.json()


def decide(client, request_id: int, *, decide_one_denied: bool = False) -> dict:
    claimed = client.post(
        f"/reviewer/requests/{request_id}/claim", headers=auth(REVIEWER)
    )
    assert claimed.status_code == 200, claimed.text
    procedures = claimed.json()["procedures"]
    decided = client.post(
        f"/reviewer/requests/{request_id}/decision",
        headers=auth(REVIEWER),
        json={
            "procedures": [
                {
                    "procedure_id": procedure["id"],
                    "decision": (
                        "DENIED"
                        if decide_one_denied and index == 1
                        else "APPROVED"
                    ),
                    "reason": (
                        "Needs a trial of conservative care first."
                        if decide_one_denied and index == 1
                        else None
                    ),
                }
                for index, procedure in enumerate(procedures)
            ]
        },
    )
    assert decided.status_code == 200, decided.text
    return decided.json()


def notification_audit(db, request_id: int, action: str):
    return db.execute(
        """
        SELECT actor, detail FROM audit_events
        WHERE action = %s AND request_id = %s
        ORDER BY id DESC
        LIMIT 1
        """,
        (action, request_id),
    ).fetchone()


def test_office_receives_a_signed_decision(client, db, webhook_server):
    office_id, time_zone = office(db)
    configure_webhook(db, office_id, webhook_server.url)
    request = create_request(client, db, office_id=office_id, time_zone=time_zone)

    decided = decide(client, request["id"], decide_one_denied=True)

    assert len(webhook_server.received) == 1
    body, headers = webhook_server.received[0]
    payload = json.loads(body)
    assert payload["event"] == "review.decided"
    assert payload["request_id"] == request["id"]
    assert payload["office_id"] == office_id
    assert payload["patient_id"] == request["patient_id"]
    assert payload["status"] == "DECIDED"
    assert payload["diagnosis_code"] == "M54.50"
    assert payload["service_date"] == request["service_date"]
    assert payload["decided_at"] == decided["procedures"][0]["decided_at"]
    assert payload["procedures"] == [
        {
            "id": procedure["id"],
            "code": procedure["code"],
            "units": procedure["units"],
            "decision": procedure["decision"],
            "denial_reason": procedure["denial_reason"],
        }
        for procedure in decided["procedures"]
    ]
    assert payload["procedures"][1]["denial_reason"] == (
        "Needs a trial of conservative care first."
    )

    expected = "sha256=" + hmac.new(
        SECRET.encode(), body, hashlib.sha256
    ).hexdigest()
    assert headers["x-health-approval-signature"] == expected
    assert headers["x-health-approval-event"] == "review.decided"
    assert headers["x-health-approval-delivery"] == payload["delivery_id"]
    assert headers["content-type"] == "application/json"

    actor, detail = notification_audit(db, request["id"], "request.notification_sent")
    assert actor == notifications.WEBHOOK_ACTOR
    assert detail["delivery_id"] == payload["delivery_id"]
    assert detail["url"] == webhook_server.url
    assert detail["attempts"] == 1
    assert detail["status_code"] == 200


def test_delivery_is_unsigned_when_the_office_has_no_secret(client, db, webhook_server):
    office_id, time_zone = office(db)
    configure_webhook(db, office_id, webhook_server.url, secret=None)
    request = create_request(client, db, office_id=office_id, time_zone=time_zone)

    decide(client, request["id"])

    assert len(webhook_server.received) == 1
    _, headers = webhook_server.received[0]
    assert "x-health-approval-signature" not in headers


def test_office_without_a_webhook_gets_nothing(client, db):
    office_id, time_zone = office(db)
    request = create_request(client, db, office_id=office_id, time_zone=time_zone)

    decided = decide(client, request["id"])

    assert decided["status"] == "DECIDED"
    stored = db.execute(
        """
        SELECT count(*) FROM audit_events
        WHERE request_id = %s AND action LIKE 'request.notification%%'
        """,
        (request["id"],),
    ).fetchone()[0]
    assert stored == 0


def test_only_the_submitting_office_is_notified(client, db, webhook_server):
    office_id, time_zone = office(db)
    other_office_id, _ = office(db, "Demo Pacific Office")
    configure_webhook(db, other_office_id, webhook_server.url)
    request = create_request(client, db, office_id=office_id, time_zone=time_zone)

    decide(client, request["id"])

    assert webhook_server.received == []


def test_a_flaky_webhook_is_retried_until_it_accepts(client, db, webhook_server):
    office_id, time_zone = office(db)
    configure_webhook(db, office_id, webhook_server.url)
    webhook_server.statuses.extend([503, 500, 200])
    request = create_request(client, db, office_id=office_id, time_zone=time_zone)

    decided = decide(client, request["id"])

    assert decided["status"] == "DECIDED"
    assert len(webhook_server.received) == 3
    bodies = {body for body, _ in webhook_server.received}
    assert len(bodies) == 1, "a retry must resend the same body and delivery id"
    actor, detail = notification_audit(db, request["id"], "request.notification_sent")
    assert detail["attempts"] == 3
    assert detail["status_code"] == 200


def test_a_broken_webhook_never_undoes_the_decision(client, db, webhook_server):
    office_id, time_zone = office(db)
    configure_webhook(db, office_id, webhook_server.url)
    webhook_server.statuses.extend([500, 500, 500, 500])
    request = create_request(client, db, office_id=office_id, time_zone=time_zone)

    decided = decide(client, request["id"])

    assert decided["status"] == "DECIDED"
    assert len(webhook_server.received) == notifications.ATTEMPTS
    actor, detail = notification_audit(
        db, request["id"], "request.notification_failed"
    )
    assert actor == notifications.WEBHOOK_ACTOR
    assert detail["attempts"] == notifications.ATTEMPTS
    assert detail["status_code"] == 500
    assert detail["error"] == "HTTP 500"

    stored = db.execute(
        "SELECT status FROM requests WHERE id = %s", (request["id"],)
    ).fetchone()
    assert stored == ("DECIDED",)
    assert notification_audit(db, request["id"], "review.decided") is not None


def test_a_rejecting_webhook_is_not_retried(client, db, webhook_server):
    office_id, time_zone = office(db)
    configure_webhook(db, office_id, webhook_server.url)
    webhook_server.statuses.extend([400])
    request = create_request(client, db, office_id=office_id, time_zone=time_zone)

    decide(client, request["id"])

    assert len(webhook_server.received) == 1
    _, detail = notification_audit(db, request["id"], "request.notification_failed")
    assert detail["attempts"] == 1
    assert detail["status_code"] == 400


def test_an_unreachable_webhook_is_recorded_as_failed(client, db):
    office_id, time_zone = office(db)
    configure_webhook(db, office_id, "http://127.0.0.1:9/decision-webhook")
    request = create_request(client, db, office_id=office_id, time_zone=time_zone)

    decided = decide(client, request["id"])

    assert decided["status"] == "DECIDED"
    _, detail = notification_audit(db, request["id"], "request.notification_failed")
    assert detail["attempts"] == notifications.ATTEMPTS
    assert detail["status_code"] is None
    assert detail["error"]
