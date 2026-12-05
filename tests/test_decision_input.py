"""Unit tests for the decision request models; no endpoint or database involved."""

import pytest
from pydantic import ValidationError

from app.reviewer.routes import DecisionInput, DecisionItem


@pytest.mark.parametrize(
    "spelling", ["approve", "APPROVE", "approved", "APPROVED"]
)
def test_approve_spellings_normalise(spelling):
    item = DecisionItem(procedure_id=5, decision=spelling)
    assert item.decision == "APPROVED"


@pytest.mark.parametrize("spelling", ["deny", "DENY", "denied", "DENIED"])
def test_deny_spellings_normalise(spelling):
    item = DecisionItem(
        procedure_id=5, decision=spelling, reason="Needs more detail"
    )
    assert item.decision == "DENIED"


def test_procedure_id_and_denial_reason_aliases_are_accepted():
    item = DecisionItem.model_validate(
        {
            "id": 5,
            "decision": "deny",
            "denial_reason": "  Not medically necessary  ",
        }
    )
    assert item.procedure_id == 5
    assert item.decision == "DENIED"
    assert item.reason == "Not medically necessary"


def test_blank_reason_is_treated_as_missing():
    item = DecisionItem(procedure_id=5, decision="DENIED", reason="   ")
    assert item.reason is None


def test_unknown_decision_is_rejected():
    with pytest.raises(ValidationError, match="Use APPROVED or DENIED"):
        DecisionItem(procedure_id=5, decision="maybe")


def test_unexpected_decision_field_is_rejected():
    with pytest.raises(ValidationError):
        DecisionItem(procedure_id=5, decision="APPROVED", code="97110")


def test_procedure_id_is_required():
    with pytest.raises(ValidationError):
        DecisionItem(decision="APPROVED")


def test_decision_must_cover_at_least_one_procedure():
    with pytest.raises(ValidationError):
        DecisionInput(procedures=[])


def test_decision_input_rejects_unexpected_top_level_field():
    with pytest.raises(ValidationError):
        DecisionInput(
            procedures=[{"procedure_id": 5, "decision": "APPROVED"}],
            extra=True,
        )
