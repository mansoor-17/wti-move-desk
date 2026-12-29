"""Hurricane bulletins: which time counts, reissues, and what happens when the archive is down.
The bulletins are invented, in the official layout."""

from datetime import UTC, date, datetime

import pytest

from ingest import cli, db
from ingest.news import filter as oil_filter
from ingest.sources import nhc

LATER = datetime(2025, 12, 1, tzinfo=UTC)


def bulletin(sent="172036", printed="500 PM AST Sun Aug 17 2025", utc="2100", number="26",
             kind="Advisory", correction="", clock="500 PM AST"):  # fmt: skip
    return f"""\x01
925 
WTNT35 KNHC {sent}{correction}
TCPAT5
 
BULLETIN
Hurricane Example {kind} Number  {number}
NWS National Hurricane Center Miami FL       AL992025
{printed}
 
...EXAMPLE TURNS TOWARD THE COAST...
 
SUMMARY OF {clock}...{utc} UTC...INFORMATION
----------------------------------------------
MAXIMUM SUSTAINED WINDS...125 MPH...205 KM/H
\x03"""  # noqa: W291, W293


def utc(*a):
    return datetime(*a, tzinfo=UTC)


def test_usually_sent_early_so_the_printed_time_counts():
    row = nhc.parse_one(bulletin())
    assert row.available_at == utc(2025, 8, 17, 21, 0)
    assert row.payload["sent_time"].startswith("2025-08-17T20:36")
    assert (row.series_id, row.value, row.unit) == ("AL992025", 125.0, "mph")
    assert row.title == "Hurricane Example Advisory 26: EXAMPLE TURNS TOWARD THE COAST"


def test_reissued_later_so_the_sent_time_counts():
    assert nhc.parse_one(bulletin(sent="172338")).available_at == utc(2025, 8, 17, 23, 38)


def test_reissue_is_its_own_row_and_the_original_is_unchanged(conn):
    both = bulletin() + bulletin(sent="172338") + bulletin(sent="172345", correction=" CCA")
    nhc.load(conn, date(2025, 8, 17), date(2025, 8, 17), now=LATER, fetcher=lambda a, b: both)
    rows = conn.execute(
        "SELECT evidence_id, available_at FROM evidence ORDER BY evidence_id"
    ).fetchall()
    assert rows == [
        ("nhc:AL992025:26:20250817T2036Z", utc(2025, 8, 17, 21, 0)),
        ("nhc:AL992025:26:20250817T2338Z", utc(2025, 8, 17, 23, 38)),
        ("nhc:AL992025:26:20250817T2345Z:CCA", utc(2025, 8, 17, 23, 45)),
    ]


def test_local_evening_is_the_next_day_in_utc():
    row = nhc.parse_one(bulletin(sent="312352", printed="800 PM AST Sun Aug 31 2025", utc="0000",
                                 number="26A", kind="Intermediate Advisory",
                                 clock="800 PM AST"))  # fmt: skip
    assert row.available_at == utc(2025, 9, 1, 0, 0)  # also crosses the month


@pytest.mark.parametrize(
    "broken",
    [
        bulletin(sent="052036"),  # sent on a day that doesn't fit the printed date
        bulletin(printed="time to be announced"),
        bulletin(utc="????"),
    ],
)
def test_unreadable_time_is_refused_not_guessed(broken):
    rows, refused = nhc.parse(bulletin() + broken)
    assert (len(rows), len(refused)) == (1, 1)


def test_correction_that_reuses_the_original_time_is_refused():
    """It was really sent later, and the text doesn't say when."""
    rows, refused = nhc.parse(bulletin() + bulletin(correction=" CCA"))
    assert [r.payload["correction"] for r in rows] == [None]
    assert "reuses the original's sent time" in refused[0]


@pytest.mark.parametrize("original_first", [True, False])
def test_reused_time_is_refused_even_if_the_original_is_unreadable_or_comes_later(original_first):
    """A correction may exist exactly because the original was broken."""
    broken, fixed = bulletin(printed="900 PM AST Sun Aug 17 2025"), bulletin(correction=" CCA")
    rows, refused = nhc.parse(broken + fixed if original_first else fixed + broken)
    assert (rows, len(refused)) == ([], 2)
    rows, refused = nhc.parse(bulletin(correction=" CCA") + bulletin())
    assert [r.payload["correction"] for r in rows] == [None] and len(refused) == 1


def test_correction_without_its_original_is_refused():
    """Its sent time may be the original's, and nothing here can tell."""
    later = bulletin(sent="172338", correction=" CCA")
    other_storm = bulletin().replace("AL992025", "AL982025")
    for others in ("", bulletin(number="25"), other_storm, bulletin(sent="172345")):
        rows, refused = nhc.parse(others + later)
        assert not [r for r in rows if r.payload["correction"]]
        assert "without the version before it" in refused[0]
    # An earlier correction doesn't vouch for a later one.
    assert nhc.parse(bulletin(sent="172330", correction=" CCB") + later)[0] == []
    assert len(nhc.parse(bulletin() + later)[0]) == 2


def test_second_correction_needs_the_first():
    """It could carry the first one's time."""
    first, second = (bulletin(sent=s, correction=c) for s, c in
                     [("172200", " CCA"), ("172338", " CCB")])  # fmt: skip
    assert len(nhc.parse(bulletin() + first + second)[0]) == 3
    rows, refused = nhc.parse(bulletin() + second)
    assert (len(rows), len(refused)) == (1, 1)


def test_two_different_bulletins_with_one_sent_time_are_both_refused():
    reissue = bulletin().replace("TURNS TOWARD", "HITS")
    rows, refused = nhc.parse(bulletin() + reissue)
    assert (rows, len(refused)) == ([], 2)
    resend = bulletin().replace("925", "926")  # the counter on top is not part of the text
    assert nhc.parse(bulletin() + resend)[1] == []


def test_cut_off_answer_is_refused(monkeypatch):
    monkeypatch.setattr(nhc, "get_text", lambda *a: bulletin() * 3)
    monkeypatch.setattr(nhc, "LIMIT", 4)
    assert nhc.fetch(date(2025, 8, 17), date(2025, 8, 18))
    monkeypatch.setattr(nhc, "LIMIT", 3)
    with pytest.raises(nhc.ArchiveUnavailable, match="cut off"):
        nhc.fetch(date(2025, 8, 17), date(2025, 8, 18))


def test_a_new_rule_that_moves_a_bulletin_to_an_earlier_day_does_not_lose_it(conn):
    """Times only move later, so the row stays where it is, and the load says so."""
    first, last = date(2025, 8, 17), date(2025, 8, 18)

    def load():
        return nhc.load(conn, first, last, now=LATER, fetcher=lambda a, b: bulletin())[0]

    assert load().inserted == 1
    late = utc(2025, 8, 18, 1, 0)
    conn.execute("UPDATE evidence SET available_at = %s, period_start = '2025-08-17'", (late,))
    conn.execute("UPDATE source_loads SET filter_version = 'older parser'")
    assert load().earlier_ignored == 1
    assert conn.execute("SELECT available_at FROM evidence").fetchall() == [(late,)]


def test_a_new_rule_that_moves_a_bulletin_later_never_leaves_the_early_time(conn):
    """Only the OLD day is reloaded. The row must not stay visible at its too-early time."""
    old_day, new_day = date(2025, 8, 16), date(2025, 8, 17)

    def load(day):
        nhc.load(conn, day, day, now=LATER, fetcher=lambda a, b: bulletin())
        return [r[0] for r in conn.execute("SELECT available_at FROM evidence")]

    load(new_day)
    conn.execute(
        "UPDATE evidence SET available_at = %s, period_start = %s, period_end = %s",
        (utc(2025, 8, 16, 21), old_day, old_day),
    )
    conn.execute(
        "INSERT INTO source_loads (source, utc_day, rows_kept, filter_version)"
        " VALUES ('nhc', %s, 1, 'older parser')", (old_day,),
    )  # fmt: skip
    assert load(old_day) == []
    assert load(new_day) == [utc(2025, 8, 17, 21)]


def test_bulletin_outside_the_markers_is_reported_not_dropped():
    rows, refused = nhc.parse(bulletin()[1:] + bulletin(sent="172338"))
    assert (len(rows), len(refused)) == (1, 1)


def test_rows_a_newer_parser_refuses_are_removed_on_reload(conn):
    day = date(2025, 8, 17)

    def load(text):
        nhc.load(conn, day, day, now=LATER, fetcher=lambda a, b: text)
        return conn.execute("SELECT count(*) FROM evidence WHERE source = 'nhc'").fetchone()[0]

    assert load(bulletin() + bulletin(sent="172345", correction=" CCA")) == 2
    # The day is marked with the parser's rule, or status would never count it as loaded.
    assert db.news_day_loaded(conn, "nhc", day, nhc.LOAD_RULE)
    assert load(bulletin()) == 2  # same parser: a short answer never deletes anything
    conn.execute("UPDATE source_loads SET filter_version = 'older parser'")
    assert load(bulletin()) == 1


def test_unknown_header_is_refused_not_glued_to_the_previous_bulletin():
    odd = bulletin(sent="172338", correction=" COR1").replace("TURNS TOWARD", "HITS")
    rows, refused = nhc.parse(bulletin() + odd)
    assert (len(rows), len(refused)) == (1, 1)
    assert "HITS" not in rows[0].payload["text"]


def test_two_printed_times_that_disagree_are_refused():
    rows, refused = nhc.parse(bulletin(printed="900 PM AST Sun Aug 17 2025"))
    assert (rows, len(refused)) == ([], 1)


def test_archive_down_falls_back_to_gdelt_and_says_so(conn, monkeypatch, capsys):
    def down(*a, **kw):
        raise RuntimeError("GET ... failed: HTTP 503")

    monkeypatch.setattr(nhc, "get_text", down)
    monkeypatch.setattr(cli, "load_gdelt", lambda *a: print("gdelt ok"))
    day = date(2025, 8, 17)
    assert cli.cmd_load_news(conn, "news", day, day) == 0  # carries on
    assert cli.cmd_load_news(conn, "nhc", day, day) == 1  # asked for alone: a failure
    out = capsys.readouterr().out
    assert "gdelt ok" in out
    assert "NOT LOADED" in out and "GDELT news only" in out
    assert not db.news_day_loaded(conn, "nhc", day)


def test_error_page_is_not_mistaken_for_a_quiet_week(monkeypatch):
    monkeypatch.setattr(nhc, "get_text", lambda *a: "<html>Service busy</html>")
    with pytest.raises(nhc.ArchiveUnavailable):
        nhc.fetch(date(2025, 8, 1), date(2025, 8, 3))
    monkeypatch.setattr(nhc, "get_text", lambda *a: "ERROR: Could not Find: TCPAT1")
    assert nhc.parse(nhc.fetch(date(2025, 2, 1), date(2025, 2, 3))) == ([], [])


def test_status_says_what_is_missing(conn):
    from ingest.timeutil import window_for

    w = window_for(date(2025, 8, 6), date(2025, 8, 5))
    db.replace_news_day(conn, "gdelt", date(2025, 8, 5), [], batches_seen=90,
                        filter_version=oil_filter.version())  # fmt: skip
    text = "\n".join(cli.news_lines(conn, w))
    assert "gdelt  0 articles in the window  <-- NOT LOADED for 2025-08-06 (UTC)" in text
    assert "partly down: 2025-08-05 (90/96)" in text
    assert "NOT LOADED for 2025-08-05, 2025-08-06" in text  # nhc
