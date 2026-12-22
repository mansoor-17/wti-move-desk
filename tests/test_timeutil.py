"""(b) DST correctness: New York wall-clock times convert to the right UTC instant on both sides
of each daylight-saving switch, and impossible/ambiguous times are refused."""

from datetime import UTC, date, datetime

import pytest

from ingest.timeutil import RIYADH, AmbiguousLocalTime, ensure_utc, et_to_utc, window_for


def utc(*a: int) -> datetime:
    return datetime(*a, tzinfo=UTC)


@pytest.mark.parametrize(
    ("day", "clock", "expected"),
    [
        (date(2026, 3, 4), "14:30", utc(2026, 3, 4, 19, 30)),  # EST, UTC-5
        (date(2026, 3, 6), "14:30", utc(2026, 3, 6, 19, 30)),  # last Friday before the switch
        (date(2026, 3, 9), "14:30", utc(2026, 3, 9, 18, 30)),  # EDT, UTC-4 (switch Sun 8 Mar)
        (date(2026, 10, 30), "14:30", utc(2026, 10, 30, 18, 30)),  # still EDT
        (date(2026, 11, 2), "14:30", utc(2026, 11, 2, 19, 30)),  # EST again (switch Sun 1 Nov)
        (date(2026, 3, 4), "10:30", utc(2026, 3, 4, 15, 30)),  # EIA Wednesday release
        (date(2026, 7, 1), "10:30", utc(2026, 7, 1, 14, 30)),  # same release in summer
        (date(2026, 3, 8), "03:00", utc(2026, 3, 8, 7, 0)),  # first valid time after the gap
    ],
)
def test_et_to_utc_across_dst(day, clock, expected):
    assert et_to_utc(day, clock) == expected


def test_nonexistent_spring_forward_time_refused():
    with pytest.raises(AmbiguousLocalTime, match="does not exist"):
        et_to_utc(date(2026, 3, 8), "02:30")


def test_ambiguous_fall_back_time_refused():
    with pytest.raises(AmbiguousLocalTime, match="ambiguous"):
        et_to_utc(date(2026, 11, 1), "01:30")


def test_naive_datetime_refused():
    with pytest.raises(ValueError, match="naive"):
        ensure_utc(datetime(2026, 3, 4, 14, 30))


def test_window_close_in_riyadh_winter_and_summer():
    # DESIGN.md §2.1: the window closes 22:30 Riyadh in winter, 21:30 in summer.
    winter = window_for(date(2026, 3, 4), date(2026, 3, 3)).end.astimezone(RIYADH)
    summer = window_for(date(2026, 7, 1), date(2026, 6, 30)).end.astimezone(RIYADH)
    assert (winter.hour, winter.minute) == (22, 30)
    assert (summer.hour, summer.minute) == (21, 30)


def test_monday_window_spans_the_weekend():
    w = window_for(date(2026, 3, 9), date(2026, 3, 6))  # Mon, previous trading day Fri
    assert w.start == utc(2026, 3, 6, 19, 30)  # Fri 14:30 EST
    assert w.end == utc(2026, 3, 9, 18, 30)  # Mon 14:30 EDT: DST switched over the weekend
