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


def test_cot_monday_holiday_week_by_rule_is_friday_but_unverified(monkeypatch):
    _with_overrides(monkeypatch, [])
    e = calendar.entry("cftc_cot", date(2026, 1, 20))  # MLK Day week
    assert at(e) == "Fri 2026-01-23 15:30"
    assert e.basis == "release_calendar_rule_unverified"


@pytest.mark.parametrize(
    ("as_of", "expected"),
    [
        (date(2025, 1, 21), "Fri 2025-01-24 15:30"),
        (date(2025, 2, 18), "Fri 2025-02-21 15:30"),
        (date(2025, 5, 27), "Fri 2025-05-30 15:30"),
        (date(2025, 9, 2), "Fri 2025-09-05 15:30"),
        (date(2026, 1, 20), "Fri 2026-01-23 15:30"),
        (date(2026, 2, 17), "Fri 2026-02-20 15:30"),
        (date(2026, 5, 26), "Fri 2026-05-29 15:30"),
        (date(2026, 9, 8), "Fri 2026-09-11 15:30"),
        (date(2026, 10, 13), "Fri 2026-10-16 15:30"),
    ],
)
def test_cot_monday_holiday_weeks_confirmed_one_by_one(as_of, expected):
    e = calendar.entry("cftc_cot", as_of)
    assert (at(e), e.basis) == (expected, "release_calendar_override")


def test_cot_christmas_2025_report_came_out_on_new_years_eve():
    """Once stored as 2025-12-29, which leaked it into the runs for 30 and 31 December."""
    assert at(calendar.entry("cftc_cot", date(2025, 12, 23))) == "Wed 2025-12-31 15:30"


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
def test_weekly_cot_monday_holiday_week_is_unverified(monkeypatch, as_of):
    # The 2027 citation covers the twice-weekly regime only; each such week needs its own override.
    _with_overrides(monkeypatch, [])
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


# --- Phase 2 review: "can't time this" is not "the file is broken", and mistyped dates ------


@pytest.mark.parametrize(
    ("source", "period"),
    [("eia_wpsr", date(2026, 2, 26)), ("cftc_cot", date(2026, 2, 26)),
     ("cftc_cot", date(2026, 12, 15))],  # a Thursday, a Thursday, a Tuesday in the new regime
)  # fmt: skip
def test_period_no_rule_covers_has_its_own_error(source, period):
    with pytest.raises(calendar.UntimeablePeriod):
        calendar.entry(source, period)


def test_broken_file_is_not_reported_as_untimeable(monkeypatch):
    _with_overrides(monkeypatch, [{"period": "2026-02-27", "actual_et": "2026-03-05 12:00",
                                   "note": "x"}])  # fmt: skip
    with pytest.raises(ValueError) as e:
        calendar.entry("eia_wpsr", date(2026, 2, 27))
    assert not isinstance(e.value, calendar.UntimeablePeriod)


@pytest.mark.parametrize(
    ("source", "period", "match"),
    [("eia_wpsr", date(2026, 2, 26), "Friday"),  # meant 2026-02-27
     ("cftc_cot", date(2026, 2, 25), "irregular_period")],  # meant 2026-02-24
)  # fmt: skip
def test_override_for_a_mistyped_period_refused(monkeypatch, source, period, match):
    _with_overrides(monkeypatch, [{"period": period, "actual_et": "2026-03-20 15:30",
                                   "note": "typo"}])  # fmt: skip
    with pytest.raises(ValueError, match=match):
        calendar.overrides(source)


def test_irregular_cot_period_accepted_only_when_declared(monkeypatch):
    item = {"period": date(2026, 2, 25), "actual_et": "2026-03-20 15:30", "note": "real"}
    _with_overrides(monkeypatch, [{**item, "irregular_period": True}])
    assert at(calendar.entry("cftc_cot", date(2026, 2, 25))) == "Fri 2026-03-20 15:30"
    calendar.overrides.cache_clear()
    _with_overrides(monkeypatch, [{**item, "irregular_period": "true"}])
    with pytest.raises(ValueError, match="true/false"):
        calendar.overrides("cftc_cot")


def test_irregular_flag_cannot_excuse_a_non_friday_eia_period(monkeypatch):
    _with_overrides(monkeypatch, [{"period": date(2026, 2, 26), "actual_et": "2026-03-20 15:30",
                                   "note": "x", "irregular_period": True}])  # fmt: skip
    with pytest.raises(ValueError, match="Friday"):
        calendar.overrides("eia_wpsr")


def test_validate_accepts_the_committed_files():
    calendar.validate()


def test_validate_rejects_a_bad_verified_from(monkeypatch):
    _with_overrides(monkeypatch, [])
    from ingest import config

    good = config.load
    monkeypatch.setattr(
        config,
        "load",
        lambda name: (
            {"rule_verified_from": "2025-01-01", "overrides": []}
            if name.startswith("calendars/")
            else good(name)
        ),
    )
    with pytest.raises(ValueError, match="rule_verified_from"):
        calendar.validate()


# --- Second Phase 2 review: valid-looking typos in the calendar files -----------------------


def _with_file(monkeypatch, data):
    from ingest import config

    real = config.load
    calendar.overrides.cache_clear()
    monkeypatch.setattr(
        config, "load", lambda name: data if name.startswith("calendars/") else real(name)
    )


GOOD = {"period": date(2026, 2, 24), "actual_et": "2026-03-20 15:30", "note": "x"}


@pytest.mark.parametrize(
    ("data", "match"),
    [
        ({"override": [GOOD]}, "exactly"),  # misspelt: would silently drop every override
        ({}, "exactly"),
        ({"overrides": None}, "exactly"),
        ({"overrides": [], "extra": 1}, "exactly"),
        ({"overrides": [{**GOOD, "earlier_then_rule": True}]}, "unknown keys"),
        ({"overrides": [{"period": date(2026, 2, 24)}]}, "missing or"),
        ({"overrides": [], "rule_verified_from": datetime(2025, 1, 1)}, "unquoted date"),
    ],
)
def test_calendar_file_with_wrong_shape_refused(monkeypatch, data, match):
    _with_file(monkeypatch, {"rule_verified_from": date(2025, 1, 1), **data})
    with pytest.raises(ValueError, match=match):
        calendar.validate()


def test_yaml_with_a_repeated_key_refused(tmp_path, monkeypatch):
    # Plain YAML keeps only the last block, silently dropping every override in the first.
    from ingest import config

    (tmp_path / "x.yaml").write_text("overrides: [1]\noverrides: [2]\n")
    monkeypatch.setattr(config, "CONFIG_DIR", tmp_path)
    config.load.cache_clear()
    with pytest.raises(ValueError, match="overrides"):
        config.load("x.yaml")
    config.load.cache_clear()


def test_cot_monday_override_without_tuesday_holiday_refused(monkeypatch):
    # Meant Tue 2026-02-24. Mon 2025-11-10 (Veterans Day Tuesday) in the real file still passes.
    _with_overrides(monkeypatch, [{**GOOD, "period": date(2026, 2, 23)}])
    with pytest.raises(ValueError, match="irregular_period"):
        calendar.overrides("cftc_cot")


def test_irregular_override_cannot_be_implausibly_early(monkeypatch):
    item = {**GOOD, "period": date(2026, 2, 25), "irregular_period": True}
    _with_overrides(monkeypatch, [{**item, "actual_et": "2026-02-25 00:30"}])
    with pytest.raises(ValueError, match="earlier than"):
        calendar.overrides("cftc_cot")


def test_irregular_flag_on_a_normal_date_refused(monkeypatch):
    _with_overrides(monkeypatch, [{**GOOD, "irregular_period": True}])
    with pytest.raises(ValueError, match="normal as-of date"):
        calendar.overrides("cftc_cot")


@pytest.mark.parametrize(
    "change",
    [
        {"release_et": "05:30"},  # would make COT public before that day's 14:30 cutoff
        {"release_et": "15.30"},
        {"twice_weekly_from": date(2026, 2, 14)},  # meant 2026-12-14; this is a Saturday
        {"twice_weekly_from": "2026-12-14"},
    ],
)
def test_bad_cot_settings_refused(monkeypatch, change):
    from ingest import config

    src = config.sources()
    monkeypatch.setattr(
        config, "sources", lambda: {**src, "cftc_cot": {**src["cftc_cot"], **change}}
    )
    with pytest.raises(ValueError):
        calendar.validate()


def test_dates_that_decide_trust_are_pinned():
    """Changing one of these re-labels or re-times many rows: do it on purpose, here too."""
    from ingest import config

    assert config.sources()["cftc_cot"]["twice_weekly_from"] == date(2026, 12, 14)
    assert calendar.rule_verified_from("cftc_cot") == date(2025, 1, 1)
    assert calendar.rule_verified_from("eia_wpsr") == date(2024, 12, 27)
    assert len(calendar.overrides("cftc_cot")) == 23
    assert len(calendar.overrides("eia_wpsr")) == 2


def test_cot_loader_does_not_report_a_broken_file_as_a_refused_row(monkeypatch):
    from ingest.sources import cot

    _with_overrides(monkeypatch, [{**GOOD, "period": "2026-02-24"}])
    rec = {"cftc_contract_market_code": "067651", "report_date_as_yyyy_mm_dd": "2026-02-24"}
    with pytest.raises(ValueError, match="unquoted date"):
        cot.parse([rec])
