"""(a) part 1: the Python layer refuses rows without a valid available_at / basis."""

from datetime import UTC, date, datetime

import pytest
from pydantic import ValidationError

from ingest.models import EvidenceRow, PriceRow


def evidence(**overrides):
    base = dict(
        evidence_id="eia:TEST:2026-02-27",
        source="eia",
        series_id="TEST",
        period_start=date(2026, 2, 21),
        period_end=date(2026, 2, 27),
        value=1.0,
        available_at=datetime(2026, 3, 4, 15, 30, tzinfo=UTC),
        available_at_basis="release_calendar_rule",
    )
    base.update(overrides)
    return EvidenceRow(**{k: v for k, v in base.items() if v is not ...})


def test_valid_row_accepted():
    assert evidence().available_at.tzinfo is not None


@pytest.mark.parametrize("missing", ["available_at", "available_at_basis"])
def test_missing_field_rejected(missing):
    with pytest.raises(ValidationError, match=missing):
        evidence(**{missing: ...})


def test_none_available_at_rejected():
    with pytest.raises(ValidationError):
        evidence(available_at=None)


def test_naive_available_at_rejected():
    with pytest.raises(ValidationError, match="naive"):
        evidence(available_at=datetime(2026, 3, 4, 15, 30))


def test_unknown_basis_rejected():
    with pytest.raises(ValidationError):
        evidence(available_at_basis="i_think_so")


def test_non_utc_input_normalised_to_utc():
    from ingest.timeutil import NY

    row = evidence(available_at=datetime(2026, 3, 4, 10, 30, tzinfo=NY))
    assert row.available_at == datetime(2026, 3, 4, 15, 30, tzinfo=UTC)


def test_public_before_period_ended_rejected():
    with pytest.raises(ValidationError, match="before the period"):
        evidence(available_at=datetime(2026, 2, 20, 12, 0, tzinfo=UTC))


def test_price_without_available_at_rejected():
    with pytest.raises(ValidationError, match="available_at"):
        PriceRow(
            series_id="DCOILWTICO",
            date=date(2026, 3, 4),
            value=70.0,
            market_time=datetime(2026, 3, 4, 19, 30, tzinfo=UTC),
            available_at_basis="market_close_rule",
        )
