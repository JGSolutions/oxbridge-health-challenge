"""Unit tests for pure submission validation; no database is involved."""

from datetime import date, datetime, timezone

import pytest

from app.domain import validation


@pytest.mark.parametrize(
    ("raw", "expected"), [(" 97110 ", "97110"), ("j9035", "J9035")]
)
def test_procedure_codes_are_normalised(raw, expected):
    assert validation.normalise_procedure_code(raw) == expected


@pytest.mark.parametrize("raw", ["", "1234", "ABCDE", "9711"])
def test_bad_procedure_codes_are_rejected(raw):
    with pytest.raises(ValueError, match="CPT code"):
        validation.normalise_procedure_code(raw)


def test_procedure_code_system_is_inferred_from_the_code():
    assert validation.code_system_for("97110") == "CPT"
    assert validation.code_system_for("J9035") == "HCPCS"


@pytest.mark.parametrize(
    ("raw", "expected"),
    [(" cpt ", "CPT"), ("hcpcs", "HCPCS"), (None, None)],
)
def test_code_system_is_normalised(raw, expected):
    assert validation.normalise_code_system(raw) == expected


def test_unknown_code_system_is_rejected():
    with pytest.raises(ValueError):
        validation.normalise_code_system("ICD10")


@pytest.mark.parametrize(
    ("raw", "expected"), [(" m54.50 ", "M54.50"), ("s83.511a", "S83.511A")]
)
def test_diagnosis_codes_are_normalised(raw, expected):
    assert validation.normalise_diagnosis_code(raw) == expected


@pytest.mark.parametrize("raw", ["", "123.4", "M54.12345"])
def test_bad_diagnosis_codes_are_rejected(raw):
    with pytest.raises(ValueError, match="ICD-10"):
        validation.normalise_diagnosis_code(raw)


def test_practice_date_uses_the_office_time_zone():
    moment = datetime(2026, 12, 5, 6, 0, tzinfo=timezone.utc)
    assert validation.practice_local_date(
        "Pacific/Honolulu", moment=moment
    ) == date(2026, 12, 4)
    assert validation.practice_local_date(
        "America/New_York", moment=moment
    ) == date(2026, 12, 5)


def test_unknown_office_time_zone_is_a_configuration_error():
    with pytest.raises(RuntimeError, match="IANA"):
        validation.practice_local_date("Mars/Olympus")


def test_one_year_from_handles_leap_day():
    assert validation.one_year_from(date(2024, 2, 29)) == date(2025, 2, 28)
    assert validation.one_year_from(date(2026, 12, 5)) == date(2027, 12, 5)


def test_today_is_accepted():
    errors, codes = validation.date_problems(
        date(2026, 12, 5),
        today=date(2026, 12, 5),
        time_zone="America/New_York",
    )
    assert errors == []
    assert codes == []


def test_past_date_says_the_office_date_and_retro_review():
    errors, codes = validation.date_problems(
        date(2026, 12, 4),
        today=date(2026, 12, 5),
        time_zone="America/New_York",
    )
    assert codes == ["service_date_in_past"]
    assert len(errors) == 1
    assert errors[0]["field"] == "service_date"
    assert "2026-12-05" in errors[0]["message"]
    assert "America/New_York" in errors[0]["message"]
    assert "retro review" in errors[0]["message"]


def test_date_one_year_out_is_accepted():
    assert validation.date_problems(
        date(2027, 12, 5),
        today=date(2026, 12, 5),
        time_zone="America/New_York",
    ) == ([], [])


def test_date_beyond_one_year_names_the_last_allowed_date():
    errors, codes = validation.date_problems(
        date(2027, 12, 6),
        today=date(2026, 12, 5),
        time_zone="America/New_York",
    )
    assert codes == ["service_date_too_far_ahead"]
    assert "2027-12-05" in errors[0]["message"]
    assert "America/New_York" in errors[0]["message"]


def test_leap_day_window_ends_on_february_28_next_year():
    errors, codes = validation.date_problems(
        date(2025, 2, 28),
        today=date(2024, 2, 29),
        time_zone="America/New_York",
    )
    assert errors == []
    assert codes == []

    errors, codes = validation.date_problems(
        date(2025, 3, 1),
        today=date(2024, 2, 29),
        time_zone="America/New_York",
    )
    assert codes == ["service_date_too_far_ahead"]
    assert "2025-02-28" in errors[0]["message"]
