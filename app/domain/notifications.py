"""Office webhooks: tell the submitting office when a decision is made.

The reviewer's decision is committed before anything leaves the API, so an
office's webhook being down can never undo it. Delivery runs after the response:
one POST to the URL the office configured, retried for network errors and 5xx,
and every outcome is written to the append-only audit trail, because "the office
was told" has to be provable later.

The body is signed with the office's ``webhook_secret`` (HMAC-SHA256), so an
office can verify that a delivery really came from this service.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import time
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any
from uuid import uuid4

import httpx
import psycopg
from psycopg.types.json import Jsonb

from app.db import connect
from app.domain.review import RequestDetail

logger = logging.getLogger(__name__)

EVENT = "review.decided"
WEBHOOK_ACTOR = "system:decision-webhook"
EVENT_HEADER = "X-Health-Approval-Event"
DELIVERY_HEADER = "X-Health-Approval-Delivery"
SIGNATURE_HEADER = "X-Health-Approval-Signature"
ATTEMPTS = 3
TIMEOUT_SECONDS = 5.0
BACKOFF_SECONDS = 0.5            # doubled after each retry


@dataclass(frozen=True)
class DecidedProcedure:
    id: int
    code: str
    units: int
    decision: str
    denial_reason: str | None


@dataclass(frozen=True)
class DecisionEvent:
    """What an office is told: its request and how each procedure was decided."""

    request_id: int
    office_id: int
    patient_id: int
    diagnosis_code: str
    service_date: date
    decided_at: datetime
    procedures: tuple[DecidedProcedure, ...]

    def payload(self, delivery_id: str) -> dict[str, Any]:
        return {
            "event": EVENT,
            "delivery_id": delivery_id,
            "request_id": self.request_id,
            "office_id": self.office_id,
            "patient_id": self.patient_id,
            "status": "DECIDED",
            "diagnosis_code": self.diagnosis_code,
            "service_date": self.service_date.isoformat(),
            "decided_at": self.decided_at.isoformat(),
            "procedures": [
                {
                    "id": procedure.id,
                    "code": procedure.code,
                    "units": procedure.units,
                    "decision": procedure.decision,
                    "denial_reason": procedure.denial_reason,
                }
                for procedure in self.procedures
            ],
        }


@dataclass(frozen=True)
class DeliveryOutcome:
    delivered: bool
    attempts: int
    status_code: int | None = None
    error: str | None = None


def decision_event(detail: RequestDetail) -> DecisionEvent:
    """Build the event from the request :func:`review.decide_request` returned."""
    procedures = tuple(
        DecidedProcedure(
            id=procedure.id,
            code=procedure.code,
            units=procedure.units,
            decision=procedure.decision,
            denial_reason=procedure.denial_reason,
        )
        for procedure in detail.procedures
    )
    return DecisionEvent(
        request_id=detail.id,
        office_id=detail.office_id,
        patient_id=detail.patient_id,
        diagnosis_code=detail.diagnosis_code,
        service_date=detail.service_date,
        # Every procedure is decided by the time a decision event is built.
        decided_at=max(procedure.decided_at for procedure in detail.procedures),
        procedures=procedures,
    )


def signature(secret: str, body: bytes) -> str:
    """Sign a delivery body; offices recompute this to authenticate the call."""
    digest = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return f"sha256={digest}"


def delivery_headers(
    secret: str | None, body: bytes, *, delivery_id: str
) -> dict[str, str]:
    headers = {
        "Content-Type": "application/json",
        "User-Agent": "health-approval/0.1 (decision-webhook)",
        EVENT_HEADER: EVENT,
        DELIVERY_HEADER: delivery_id,
    }
    if secret:
        headers[SIGNATURE_HEADER] = signature(secret, body)
    return headers


def post_with_retries(
    url: str, *, body: bytes, headers: dict[str, str]
) -> DeliveryOutcome:
    """POST once, retrying network errors, 429, and 5xx; do not retry other 4xx."""
    status_code: int | None = None
    error: str | None = None
    for attempt in range(1, ATTEMPTS + 1):
        try:
            response = httpx.post(
                url, content=body, headers=headers, timeout=TIMEOUT_SECONDS
            )
        except httpx.HTTPError as exc:
            status_code = None
            error = f"{type(exc).__name__}: {exc}"
        else:
            status_code = response.status_code
            if response.is_success:
                return DeliveryOutcome(
                    delivered=True, attempts=attempt, status_code=status_code
                )
            error = f"HTTP {status_code}"
            if not _worth_retrying(status_code):
                return DeliveryOutcome(
                    delivered=False,
                    attempts=attempt,
                    status_code=status_code,
                    error=error,
                )
        if attempt < ATTEMPTS:
            time.sleep(BACKOFF_SECONDS * 2 ** (attempt - 1))
    return DeliveryOutcome(
        delivered=False, attempts=ATTEMPTS, status_code=status_code, error=error
    )


def _worth_retrying(status_code: int | None) -> bool:
    return status_code is None or status_code >= 500 or status_code == 429


def notify_office(event: DecisionEvent) -> None:
    """Deliver a committed decision to the office's webhook, then record it.

    Runs after the response, so nothing here can fail the reviewer's request: a
    delivery problem is logged and audited instead.
    """
    try:
        webhook = _webhook_for(event.office_id)
    except psycopg.Error:
        logger.exception(
            "could not read the webhook for office %s; decision on request %s "
            "was not reported",
            event.office_id,
            event.request_id,
        )
        return

    if webhook is None:
        return

    url, secret = webhook
    delivery_id = str(uuid4())
    body = json.dumps(
        event.payload(delivery_id), separators=(",", ":"), ensure_ascii=False
    ).encode()
    outcome = post_with_retries(
        url,
        body=body,
        headers=delivery_headers(secret, body, delivery_id=delivery_id),
    )

    try:
        _record(event, url=url, delivery_id=delivery_id, outcome=outcome)
    except psycopg.Error:
        logger.exception(
            "could not record the webhook outcome for request %s", event.request_id
        )

    if not outcome.delivered:
        logger.warning(
            "decision webhook for request %s to office %s failed after %s "
            "attempt(s): %s",
            event.request_id,
            event.office_id,
            outcome.attempts,
            outcome.error,
        )


def _webhook_for(office_id: int) -> tuple[str, str | None] | None:
    with connect() as connection:
        row = connection.execute(
            "SELECT webhook_url, webhook_secret FROM offices WHERE id = %s",
            (office_id,),
        ).fetchone()
    if row is None or row[0] is None:
        return None
    return row[0], row[1]


def _record(
    event: DecisionEvent,
    *,
    url: str,
    delivery_id: str,
    outcome: DeliveryOutcome,
) -> None:
    detail: dict[str, Any] = {
        "event": EVENT,
        "delivery_id": delivery_id,
        "office_id": event.office_id,
        "url": url,
        "attempts": outcome.attempts,
        "status_code": outcome.status_code,
    }
    if not outcome.delivered:
        detail["error"] = outcome.error

    action = (
        "request.notification_sent"
        if outcome.delivered
        else "request.notification_failed"
    )
    with connect() as connection:
        connection.execute(
            """
            INSERT INTO audit_events (actor, action, request_id, detail)
            VALUES (%s, %s, %s, %s)
            """,
            (WEBHOOK_ACTOR, action, event.request_id, Jsonb(detail)),
        )
