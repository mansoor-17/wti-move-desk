"""(c) COT Tuesday -> Friday 15:30 ET, plus the EIA calendar and their verified exceptions.

Expected dates come from the agencies' own published schedules (see config/calendars/*.yaml)."""

from datetime import UTC, date, datetime

import pytest

from ingest import calendar
from ingest.timeutil import NY


def at(e):
    return e.available_at.astimezone(NY).strftime("%a %Y-%m-%d %H:%M")


def test_cot_tuesday_becomes_available_friday_1530_et():
    e = calendar.entry("cftc_cot", date(2026, 2, 24))
    assert e.available_at == datetime(2026, 2, 27, 20, 30, tzinfo=UTC)  # 15:30 EST
    assert e.basis == "release_calendar_rule"


def test_cot_summer_friday_is_1930_utc():
    e = calendar.entry("cftc_cot", date(2026, 6, 2))
    assert e.available_at == datetime(2026, 6, 5, 19, 30, tzinfo=UTC)  # 15:30 EDT


def test_cot_release_is_after_the_window_close():
    # Friday 15:30 > Friday 14:30, so Tuesday's positions can only explain Monday onward.
    e = calendar.entry("cftc_cot", date(2026, 2, 24))
    assert e.available_at.astimezone(NY).time() > datetime(2026, 1, 1, 14, 30).time()


@pytest.mark.parametrize(
    ("as_of", "expected"),
    [
        (date(2025, 7, 1), "Mon 2025-07-07 15:30"),  # July 4 (Fri)
        (date(2025, 6, 17), "Mon 2025-06-23 15:30"),  # Juneteenth (Thu)
        (date(2026, 11, 24), "Mon 2026-11-30 15:30"),  # Thanksgiving + day after
    ],
)
def test_cot_holiday_week_shifts_to_next_business_day(as_of, expected):
    assert at(calendar.entry("cftc_cot", as_of)) == expected


def test_cot_shutdown_backlog_uses_override_not_rule():
    # As-of 2025-10-14 would be "Fri 2025-10-17" by rule; CFTC actually published it 2025-11-25.
    e = calendar.entry("cftc_cot", date(2025, 10, 14))
    assert e.basis == "release_calendar_override"
    assert at(e) == "Tue 2025-11-25 15:30"
    assert e.available_at > e.scheduled_at  # the rule alone would have leaked ~5 weeks early


def test_cot_monday_asof_in_veterans_day_week():
    assert at(calendar.entry("cftc_cot", date(2025, 11, 10))) == "Wed 2025-12-10 15:30"


def test_cot_twice_weekly_regime():
    assert at(calendar.entry("cftc_cot", date(2026, 12, 14))) == "Wed 2026-12-16 15:30"
    assert at(calendar.entry("cftc_cot", date(2026, 12, 16))) == "Fri 2026-12-18 15:30"


def test_cot_unknown_weekday_refused_not_guessed():
    with pytest.raises(ValueError):
        calendar.entry("cftc_cot", date(2026, 2, 26))  # a Thursday


def test_eia_normal_week():
    e = calendar.entry("eia_wpsr", date(2026, 2, 27))
    assert e.available_at == datetime(2026, 3, 4, 15, 30, tzinfo=UTC)  # Wed 10:30 EST


@pytest.mark.parametrize(
    ("week_ending", "expected"),
    [
        (date(2026, 2, 13), "Thu 2026-02-19 12:00"),  # Presidents' Day (EIA schedule page)
        (date(2026, 11, 6), "Thu 2026-11-12 12:00"),  # Veterans Day falls on the Wednesday
        (date(2024, 12, 27), "Thu 2025-01-02 12:00"),  # New Year's Day (EIA archive)
        (date(2025, 6, 13), "Wed 2025-06-18 10:30"),  # Juneteenth is Thu: no shift (archive)
    ],
)
def test_eia_holiday_weeks(week_ending, expected):
    assert at(calendar.entry("eia_wpsr", week_ending)) == expected


def test_eia_unplanned_delay_override():
    e = calendar.entry("eia_wpsr", date(2025, 12, 19))
    assert e.basis == "release_calendar_override"
    assert at(e) == "Mon 2025-12-29 17:00"


def test_eia_period_must_be_friday():
    with pytest.raises(ValueError):
        calendar.entry("eia_wpsr", date(2026, 2, 26))


# --- pit-reviewer finding 2: rule results before the verified period are labelled -----------


@pytest.mark.parametrize(
    ("source", "period"),
    [
        ("cftc_cot", date(2019, 1, 8)),  # 2018-19 shutdown backlog: true date unknown to us
        ("eia_wpsr", date(2022, 6, 17)),  # June 2022 EIA outage week
    ],
)
def test_rule_before_verified_period_is_labelled_unverified(source, period):
    assert calendar.entry(source, period).basis == "release_calendar_rule_unverified"


def test_rule_inside_verified_period_is_plain_rule():
    assert calendar.entry("eia_wpsr", date(2025, 6, 13)).basis == "release_calendar_rule"
    assert calendar.entry("cftc_cot", date(2026, 2, 24)).basis == "release_calendar_rule"


def test_cot_monday_holiday_week_time_is_friday_but_unverified():
    e = calendar.entry("cftc_cot", date(2026, 1, 20))  # MLK Day week
    assert at(e) == "Fri 2026-01-23 15:30"
    assert e.basis == "release_calendar_rule_unverified"


@pytest.mark.parametrize(
    ("as_of", "expected"),
    [  # CFTC's published 2027 schedule: "*Delayed release date due to a Federal holiday"
        (date(2026, 12, 30), "Mon 2027-01-04 15:30"),  # New Year's Day (Fri)
        (date(2027, 6, 16), "Mon 2027-06-21 15:30"),  # Juneteenth observed Fri 06-18
        (date(2027, 11, 10), "Mon 2027-11-15 15:30"),  # Veterans Day (Thu)
        (date(2027, 11, 24), "Mon 2027-11-29 15:30"),  # Thanksgiving
        (date(2027, 12, 22), "Mon 2027-12-27 15:30"),  # Christmas observed Fri 12-24
    ],
)
def test_cot_matches_cftc_2027_holiday_delays(as_of, expected):
    assert at(calendar.entry("cftc_cot", as_of)) == expected


# --- pit-reviewer finding 3: override file guards -------------------------------------------


def _with_overrides(monkeypatch, items, verified="2025-01-01"):
    from ingest import config

    data = {"rule_verified_from": date.fromisoformat(verified), "overrides": items}
    real = config.load
    calendar.overrides.cache_clear()
    monkeypatch.setattr(
        config, "load", lambda name: data if name.startswith("calendars/") else real(name)
    )


@pytest.fixture(autouse=True)
def _reset_override_cache():
    yield
    calendar.overrides.cache_clear()


def test_quoted_override_period_refused(monkeypatch):
    _with_overrides(monkeypatch, [{"period": "2026-02-24", "actual_et": "2026-03-02 15:30",
                                   "note": "x"}])  # fmt: skip
    with pytest.raises(ValueError, match="unquoted date"):
        calendar.overrides("cftc_cot")


def test_override_before_its_own_period_refused(monkeypatch):
    _with_overrides(monkeypatch, [{"period": date(2026, 2, 24), "actual_et": "2026-02-23 15:30",
                                   "note": "typo"}])  # fmt: skip
    with pytest.raises(ValueError, match="before the period"):
        calendar.overrides("cftc_cot")


def test_override_earlier_than_rule_needs_explicit_flag(monkeypatch):
    item = {"period": date(2026, 2, 24), "actual_et": "2026-02-26 15:30", "note": "x"}
    _with_overrides(monkeypatch, [item])
    with pytest.raises(ValueError, match="earlier than the rule"):
        calendar.overrides("cftc_cot")
    _with_overrides(monkeypatch, [{**item, "earlier_than_rule": True}])
    assert date(2026, 2, 24) in calendar.overrides("cftc_cot")


# --- pit-reviewer re-review -----------------------------------------------------------------


@pytest.mark.parametrize(
    "as_of",
    [date(2026, 1, 20), date(2025, 9, 2), date(2026, 9, 8)],  # MLK / Labor Day weeks
)
def test_weekly_cot_monday_holiday_week_is_unverified(as_of):
    # The 2027 citation covers the twice-weekly regime only; no source backs these weeks yet.
    assert calendar.entry("cftc_cot", as_of).basis == "release_calendar_rule_unverified"


def test_weekly_cot_monday_asof_is_unverified():
    # Any Monday as-of date in the weekly regime (normally caused by a Tuesday holiday).
    assert calendar.entry("cftc_cot", date(2026, 11, 2)).basis == "release_calendar_rule_unverified"


def test_quoted_false_flag_refused(monkeypatch):
    item = {"period": date(2026, 2, 24), "actual_et": "2026-02-26 15:30", "note": "x",
            "earlier_than_rule": "false"}  # fmt: skip
    _with_overrides(monkeypatch, [item])
    with pytest.raises(ValueError, match="true/false"):
        calendar.overrides("cftc_cot")
