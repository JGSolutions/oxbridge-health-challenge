"""Unit tests for the local bearer-token parser; no database is involved."""

import pytest
from fastapi import HTTPException
from fastapi.security import HTTPAuthorizationCredentials

from app.auth import Identity, get_identity


def credentials(token: str) -> HTTPAuthorizationCredentials:
    return HTTPAuthorizationCredentials(scheme="Bearer", credentials=token)


def test_token_is_split_into_subject_and_role():
    identity = get_identity(credentials("demo:reviewer:taylor|reviewer"))
    assert identity == Identity(subject="demo:reviewer:taylor", role="reviewer")


def test_subject_and_role_are_trimmed_and_role_is_case_insensitive():
    identity = get_identity(credentials("  demo:office:submitter  |  PROVIDER  "))
    assert identity.subject == "demo:office:submitter"
    assert identity.role == "provider"


@pytest.mark.parametrize("token", ["demo:reviewer:taylor", ""])
def test_token_without_a_pipe_is_rejected(token):
    with pytest.raises(HTTPException) as exc:
        get_identity(credentials(token))
    assert exc.value.status_code == 401
    assert (
        exc.value.detail
        == "Invalid demo token; expected '<identity_subject>|<role>'"
    )


@pytest.mark.parametrize(
    "token",
    [
        "demo:office:submitter|provider_office",
        "demo:member:alex|patient",
        "|provider",
        "demo:member:alex|",
        "|",
    ],
)
def test_unknown_or_empty_subject_and_role_are_rejected(token):
    with pytest.raises(HTTPException) as exc:
        get_identity(credentials(token))
    assert exc.value.status_code == 401
    assert exc.value.detail == "Invalid demo token subject or role"


def test_missing_credentials_are_rejected():
    with pytest.raises(HTTPException) as exc:
        get_identity(None)
    assert exc.value.status_code == 401
    assert exc.value.detail == "Bearer token required"
