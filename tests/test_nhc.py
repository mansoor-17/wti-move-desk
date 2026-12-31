"""Hurricane bulletins: which time counts, reissues, and what happens when the archive is down.
The bulletins are invented, in the official layout."""

from datetime import UTC, date, datetime

import pytest

from ingest import cli, db
from ingest.news import filter as oil_filter
from ingest.sources import nhc

LATER = datetime(2025, 12, 1, tzinfo=UTC)
DAY = date(2025, 8, 17)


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
LOCATION...25.0N 75.0W
MAXIMUM SUSTAINED WINDS...125 MPH...205 KM/H

DISCUSSION AND OUTLOOK
HAZARDS AFFECTING LAND
NEXT ADVISORY
$$
Forecaster Example
\x03"""  # noqa: W291, W293


def utc(*a):
    return datetime(*a, tzinfo=UTC)


def load(conn, text, first=DAY, last=DAY):
    """Load made-up archive text; returns the stored IDs."""
    nhc.load(conn, first, last, now=LATER, fetcher=lambda a, b: text)
    return [r[0] for r in conn.execute("SELECT evidence_id FROM evidence ORDER BY 1")]


def refusals(conn):
    return conn.execute(
        "SELECT utc_day, possible_from, reason FROM refused_bulletins ORDER BY 1, 2, 3"
    ).fetchall()


def test_usually_sent_early_so_the_printed_time_counts():
    row = nhc.parse_one(bulletin())
    assert row.available_at == utc(2025, 8, 17, 21, 0)
    assert row.payload["sent_time"].startswith("2025-08-17T20:36")
    assert (row.series_id, row.value, row.unit) == ("AL992025", 125.0, "mph")
    assert row.title == "Hurricane Example Advisory 26: EXAMPLE TURNS TOWARD THE COAST"


def test_reissued_later_so_the_sent_time_counts():
    """Plus a minute, because the header has no seconds. The ID and the link keep the raw time."""
    row = nhc.parse_one(bulletin(sent="172338"))
    assert row.available_at == utc(2025, 8, 17, 23, 39)
    assert row.evidence_id.endswith(":20250817T2338Z") and row.url.endswith("&e=202508172338")
    # Sent in the very minute it is printed with: it can be up to 59 seconds late.
    assert nhc.parse_one(bulletin(sent="172100")).available_at == utc(2025, 8, 17, 21, 1)


def test_reissue_is_its_own_row_and_the_original_is_unchanged(conn):
    both = bulletin() + bulletin(sent="172338") + bulletin(sent="172345", correction=" CCA")
    nhc.load(conn, date(2025, 8, 17), date(2025, 8, 17), now=LATER, fetcher=lambda a, b: both)
    rows = conn.execute(
        "SELECT evidence_id, available_at FROM evidence ORDER BY evidence_id"
    ).fetchall()
    assert rows == [
        ("nhc:AL992025:26:20250817T2036Z", utc(2025, 8, 17, 21, 0)),
        ("nhc:AL992025:26:20250817T2338Z", utc(2025, 8, 17, 23, 39)),
        ("nhc:AL992025:26:20250817T2345Z:CCA", utc(2025, 8, 17, 23, 46)),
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
        bulletin(sent="172338", printed="time to be announced"),
        bulletin(sent="172338", utc="????"),
        bulletin(sent="172338", printed="500 PM AST Mon Aug 17 2025"),  # a Sunday
    ],
)
def test_unreadable_time_is_refused_not_guessed(broken):
    rows, refused = nhc.parse(bulletin() + broken)
    assert (len(rows), len(refused)) == (1, 1)


def test_correction_that_reuses_the_original_time_is_refused():
    """It was really sent later, and the text doesn't say when."""
    rows, refused = nhc.parse(bulletin() + bulletin(correction=" CCA"))
    assert [r.payload["correction"] for r in rows] == [None]
    assert "reuses the original's sent time" in refused[0].reason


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
        assert "without the version before it" in refused[0].reason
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
    """Only the OLD day is reloaded. The row must not stay visible at its too-early time, and must
    not get lost either."""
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
    assert load(old_day) == [utc(2025, 8, 17, 21)]
    assert conn.execute("SELECT period_end FROM evidence").fetchone()[0] == new_day
    assert load(new_day) == [utc(2025, 8, 17, 21)]


def test_a_row_stored_too_early_moves_when_only_its_new_day_is_reloaded(conn):
    load(conn, bulletin())
    conn.execute(
        "UPDATE evidence SET available_at = '2025-08-10 21:00Z', period_start = '2025-08-10',"
        " period_end = '2025-08-10'"
    )
    # Its stored text counts too, although the row lies outside the days being loaded.
    load(conn, bulletin().replace("TURNS TOWARD", "HITS"))
    assert "HITS" not in conn.execute("SELECT payload_json->>'text' FROM evidence").fetchone()[0]
    assert conn.execute("SELECT available_at FROM evidence").fetchall() == [(utc(2025, 8, 17, 21),)]


def test_bulletin_outside_the_markers_is_reported_not_dropped():
    rows, refused = nhc.parse(bulletin()[1:] + bulletin(sent="172338"))
    assert (len(rows), len(refused)) == (1, 1)


def test_a_short_answer_never_deletes_anything(conn):
    fix = bulletin(sent="172345", correction=" CCA")
    ids = load(conn, bulletin() + fix)
    assert len(ids) == 2
    # The day is marked with the parser's rule, or status would never count it as loaded.
    assert db.news_day_loaded(conn, "nhc", DAY, nhc.LOAD_RULE)
    for text in (bulletin(), fix, bulletin(number="25", sent="171436")):
        # Without the stored original, the correction alone would look unprovable and be removed.
        assert set(ids) <= set(load(conn, text))
    conn.execute("UPDATE source_loads SET filter_version = 'older parser'")
    assert set(ids) <= set(load(conn, bulletin()))  # not after a rule change either


def test_a_stored_row_the_new_rule_refuses_is_removed_even_if_the_download_lacks_it(conn):
    """Its own stored text is enough to refuse it."""
    load(conn, bulletin() + bulletin(sent="172338"))
    conn.execute(
        "UPDATE evidence SET payload_json = jsonb_set(payload_json, '{text}',"
        " to_jsonb(replace(payload_json->>'text', 'Sun Aug 17', 'Mon Aug 17')))"
        " WHERE evidence_id LIKE '%T2338Z'"
    )
    conn.execute("UPDATE source_loads SET filter_version = 'older parser'")
    assert load(conn, bulletin()) == ["nhc:AL992025:26:20250817T2036Z"]
    assert len(refusals(conn)) == 1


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


# --- Rule r3: stored texts, uncoded corrections, misread headers, refusals on record ----------


def test_rule_change_reads_the_stored_text_again_not_the_new_download(conn):
    load(conn, bulletin())
    conn.execute(
        "UPDATE evidence SET title = 'old title', payload_json = payload_json - 'headlines'"
    )
    conn.execute("UPDATE source_loads SET filter_version = 'older parser'")
    load(conn, bulletin().replace("TURNS TOWARD", "HITS"))
    title, payload = conn.execute("SELECT title, payload_json FROM evidence").fetchone()
    assert title.endswith("EXAMPLE TURNS TOWARD THE COAST")
    assert payload["headlines"] == ["EXAMPLE TURNS TOWARD THE COAST"]
    assert "HITS" not in payload["text"]


def test_text_the_archive_changed_is_logged_once_and_never_stored(conn):
    load(conn, bulletin())
    for _ in range(2):  # same rule, so this doesn't depend on a rule change
        load(conn, bulletin().replace("TURNS TOWARD", "HITS"))
    log = conn.execute("SELECT kind, row_key, seen_text FROM revisions_seen").fetchall()
    assert [r[:2] for r in log] == [("text", "nhc:AL992025:26:20250817T2036Z")]
    assert "EXAMPLE HITS THE COAST" in log[0][2]
    text = conn.execute("SELECT payload_json->>'text' FROM evidence").fetchone()[0]
    assert "TURNS TOWARD" in text and "HITS" not in text


def test_text_stored_by_the_first_parser_is_not_a_changed_text(conn):
    """It has no counter line on top, and runs into the next bulletin's markers. Same bulletin."""
    load(conn, bulletin())
    conn.execute(
        "UPDATE evidence SET payload_json = jsonb_set(payload_json, '{text}', to_jsonb("
        " replace(payload_json->>'text', E'925\\n', '') || E'\\n\\x03\\n\\x01\\n926'))"
    )
    load(conn, bulletin())
    text = conn.execute("SELECT payload_json->>'text' FROM evidence").fetchone()[0]
    assert text.startswith("WTNT35") and text.endswith("Forecaster Example")
    assert conn.execute("SELECT count(*) FROM revisions_seen").fetchone()[0] == 0


def test_two_texts_for_one_id_in_one_answer_remove_the_stored_row(conn):
    """Not a changed archive: two bulletins, and nothing says which one is ours."""
    load(conn, bulletin())
    assert load(conn, bulletin() + bulletin().replace("TURNS TOWARD", "HITS")) == []


@pytest.mark.parametrize(
    "other",
    [
        bulletin(number="27"),  # readable, so its ID differs too
        bulletin(printed="900 PM AST Sun Aug 17 2025"),  # unreadable
        bulletin()[1:].replace("TURNS TOWARD", "HITS"),  # outside the markers
    ],
)
@pytest.mark.parametrize("first", [True, False])
def test_uncoded_bulletin_sharing_its_sent_time_is_refused(other, first):
    """One of the two replaces the other and really went out later. Which one, nobody knows."""
    blob = bulletin() + other if first else other + bulletin()
    rows, refused = nhc.parse(blob)
    assert (rows, len(refused)) == ([], 2)


def test_same_header_a_month_apart_is_not_the_same_sent_time():
    september = bulletin(printed="500 PM AST Wed Sep 17 2025").replace("AL992025", "AL982025")
    rows, refused = nhc.parse(bulletin() + september)
    assert (len(rows), refused) == (2, [])


def corrected(sent):
    return bulletin(sent=sent).replace("Number  26", "Number  26...Corrected")


def test_correction_named_only_in_the_title_needs_its_original():
    rows, refused = nhc.parse(corrected("172338"))
    assert rows == [] and "without the version before it" in refused[0].reason
    rows, refused = nhc.parse(bulletin() + corrected("172338"))
    assert [r.payload["correction"] for r in rows] == [None, "Corrected"] and refused == []
    # Another corrected version is not the original.
    assert len(nhc.parse(corrected("172200") + corrected("172338"))[1]) == 2
    # The word further down is not about the bulletin itself.
    body = bulletin().replace("...125 MPH", "...125 MPH\nA CORRECTED TRACK IS SHOWN ONLINE")
    assert nhc.parse(body)[0][0].payload["correction"] is None


def test_printed_weekday_is_checked_against_the_local_date():
    """In UTC, 8 PM Sunday is already Monday. The weekday belongs to the local date."""
    late = dict(sent="312352", utc="0000", clock="800 PM AST")
    assert len(nhc.parse(bulletin(printed="800 PM AST Sun Aug 31 2025", **late))[0]) == 1
    rows, refused = nhc.parse(bulletin(printed="800 PM AST Mon Aug 31 2025", **late))
    assert rows == [] and "is not a Mon" in refused[0].reason


def test_sent_time_outside_the_days_asked_for_is_refused(conn):
    """The archive searches by sent time, so an answer from another week was misread."""
    week_before = bulletin(sent="102036", printed="500 PM AST Sun Aug 10 2025")
    assert load(conn, week_before, date(2025, 8, 17), date(2025, 8, 18)) == []
    # Its real time is unknown, so it could belong to either loaded day.
    assert {utc(2025, 8, 17), utc(2025, 8, 18)} <= {r[1] for r in refusals(conn)}
    before = refusals(conn)
    load(conn, "", date(2025, 8, 17), date(2025, 8, 18))  # read again, without the archive's hint
    assert [r[:2] for r in refusals(conn)] == [r[:2] for r in before]


def test_sent_before_midnight_and_printed_after_it_still_loads(conn):
    text = bulletin(sent="162350", printed="800 PM AST Sat Aug 16 2025", utc="0000",
                    clock="800 PM AST")  # fmt: skip
    assert load(conn, text) == ["nhc:AL992025:26:20250816T2350Z"]
    assert conn.execute("SELECT available_at FROM evidence").fetchone()[0] == utc(2025, 8, 17)


def test_block_with_a_second_header_is_refused():
    """The first one lost its end marker and its product line, so only the header gives it away."""
    cut = "\x01\n924 \nWTNT35 KNHC 171436\nBULLETIN\n"
    rows, refused = nhc.parse(cut + bulletin())
    assert rows == [] and "several headers" in refused[0].reason


def test_refusal_is_recorded_from_its_raw_sent_time(conn):
    """Not from the printed time or a day total: a run that ends 18:30 UTC must not see this one."""
    broken = bulletin(sent="171831", utc="????")
    load(conn, broken)
    ((day, possible_from, reason),) = refusals(conn)
    assert (day, possible_from) == (DAY, utc(2025, 8, 17, 18, 31))
    assert "no printed UTC time" in reason


def test_refusal_found_by_comparison_is_recorded_from_its_sent_time(conn):
    load(conn, bulletin() + bulletin(correction=" CCA"))
    assert [r[:2] for r in refusals(conn)] == [(DAY, utc(2025, 8, 17, 20, 36))]


def test_undatable_refusal_counts_for_the_day_the_archive_has_it_on(conn):
    """Not for the days before: on a calm day that would hint at a storm still to come."""
    unreadable = bulletin(sent="052036")

    def archive(a, b):
        return unreadable if a <= date(2025, 8, 18) < b else ""

    nhc.load(conn, date(2025, 8, 15), date(2025, 8, 19), now=LATER, fetcher=archive)
    assert [r[0] for r in refusals(conn)] == [date(2025, 8, 18)]


def test_refusal_without_a_readable_time_counts_for_every_loaded_day(conn):
    unreadable = bulletin(sent="052036")  # the header and the printed date disagree
    whole = (date(2025, 8, 15), date(2025, 8, 20))  # asked day by day, the archive has nothing
    nhc.load(conn, date(2025, 8, 16), date(2025, 8, 18), now=LATER,
             fetcher=lambda *days: unreadable if days == whole else "")  # fmt: skip
    assert [r[:2] for r in refusals(conn)] == [
        (date(2025, 8, d), utc(2025, 8, d)) for d in (16, 17, 18)
    ]


def test_block_holding_an_unknown_bulletin_has_no_readable_time(conn):
    """The second one's header is damaged. It was sent after the first, maybe past midnight, so the
    next day isn't complete either. A mark from before the first was sent would hint at both."""
    glued = bulletin()[:-1] + bulletin().replace("WTNT35 KNHC 172036", "WTNT35 KN")[1:]
    nhc.load(conn, DAY, DAY, now=LATER, fetcher=lambda a, b: glued if a <= DAY < b else "")
    marks = [utc(2025, 8, 17, 20, 36), utc(2025, 8, 18)]
    assert [r[1] for r in refusals(conn)] == marks
    # Loading more days doesn't move the second mark on.
    for fetcher in (lambda a, b: glued if a <= DAY < b else "", lambda a, b: ""):
        nhc.load(conn, DAY, date(2025, 8, 20), now=LATER, fetcher=fetcher)
        assert [r[1] for r in refusals(conn)] == marks


def test_refusal_survives_every_reload_that_does_not_settle_it(conn):
    broken = bulletin(sent="171831", utc="????")
    load(conn, broken)
    before = refusals(conn)
    assert len(before) == 1
    load(conn, broken)
    load(conn, "")  # the archive having a bad day is not proof that all is well
    load(conn, "", date(2025, 8, 18), date(2025, 8, 18))
    assert refusals(conn) == before
    # A readable text with the same header: repaired, or a replacement that went out later?
    assert load(conn, bulletin(sent="171831")) == []
    assert len(refusals(conn)) == 2


def test_reload_never_trusts_one_of_two_conflicting_bulletins(conn):
    """The later text really went out after the cutoff. Alone, nothing about it looks wrong."""
    later = bulletin().replace("TURNS TOWARD", "HITS")
    load(conn, bulletin() + later)
    before = refusals(conn)
    assert len(before) == 2
    for rule in (nhc.LOAD_RULE, "older parser"):  # not after a change of rule either
        conn.execute("UPDATE source_loads SET filter_version = %s", (rule,))
        assert load(conn, later) == []
        assert refusals(conn) == before


def test_correction_is_accepted_once_its_original_turns_up(conn):
    fix = bulletin(sent="172338", correction=" CCA")
    assert load(conn, fix) == [] and len(refusals(conn)) == 1
    assert len(load(conn, bulletin())) == 2
    assert refusals(conn) == []


def test_refused_correction_survives_a_load_that_only_looks_past_it(conn):
    load(conn, bulletin(sent="172338", correction=" CCA"))
    before = refusals(conn)
    load(conn, "", date(2025, 8, 18), date(2025, 8, 18))
    assert refusals(conn) == before and len(before) == 1


def gaps(conn):
    return [r[0] for r in conn.execute("SELECT leaves_gap FROM refused_bulletins ORDER BY text")]


def test_refused_correction_leaves_no_gap_when_its_original_is_served(conn):
    """Saying "something is missing" would reveal a correction that may have come much later."""
    assert len(load(conn, bulletin() + bulletin(correction=" CCA"))) == 1
    assert gaps(conn) == [False]


def test_refused_correction_leaves_a_gap_without_its_original(conn):
    assert load(conn, bulletin(correction=" CCA") + bulletin(correction=" CCB")) == []
    assert gaps(conn) == [True, True]


MIDNIGHT = dict(sent="172350", printed="800 PM AST Sun Aug 17 2025", utc="0000",
                clock="800 PM AST")  # fmt: skip


@pytest.mark.parametrize("day", [date(2025, 8, 17), date(2025, 8, 18)])
def test_row_refused_across_midnight_is_removed_and_on_record(conn, day):
    """Sent on the 17th, public on the 18th. Loading either day alone must do both halves."""
    late = bulletin(**MIDNIGHT)
    assert len(load(conn, late, date(2025, 8, 17), date(2025, 8, 18))) == 1
    assert load(conn, late + late.replace("TURNS TOWARD", "HITS"), day, day) == []
    assert [r[1] for r in refusals(conn)] == [utc(2025, 8, 17, 23, 50)] * 2


def test_row_stored_under_a_much_earlier_day_goes_when_it_is_refused(conn):
    load(conn, bulletin())
    conn.execute(
        "UPDATE evidence SET available_at = '2025-08-10 21:00+00',"
        " period_start = '2025-08-10', period_end = '2025-08-10'"
    )
    assert load(conn, bulletin() + bulletin().replace("TURNS TOWARD", "HITS")) == []


def test_refused_row_also_goes_when_only_its_wrong_day_is_loaded(conn):
    load(conn, bulletin())
    conn.execute(
        "UPDATE evidence SET evidence_id = 'nhc:AL992025:26:20250810T2036Z',"
        " available_at = '2025-08-10 21:00+00', period_start = '2025-08-10',"
        " period_end = '2025-08-10'"
    )
    assert load(conn, "", date(2025, 8, 10), date(2025, 8, 10)) == []
    assert [r[1] for r in refusals(conn)] == [utc(2025, 8, 17, 20, 36)]


def test_edge_days_are_only_compared_never_judged(conn):
    """This correction's original came out a day earlier than this load looks."""
    original = bulletin(sent="152340", printed="800 PM AST Fri Aug 15 2025", utc="0000",
                        clock="800 PM AST")  # fmt: skip
    fix = bulletin(sent="160010", printed="800 PM AST Fri Aug 15 2025", utc="0000",
                   clock="800 PM AST", correction=" CCA")  # fmt: skip
    stored = load(conn, original + fix, date(2025, 8, 15), date(2025, 8, 16))
    assert len(stored) == 2
    conn.execute("UPDATE evidence SET available_at = '2025-08-14', period_start = '2025-08-13',"
        " period_end = '2025-08-13' WHERE evidence_id = %s",
                 (stored[0],))  # fmt: skip
    assert load(conn, fix) == stored and refusals(conn) == []


@pytest.mark.parametrize(
    "damaged",
    [
        bulletin(utc="????"),
        bulletin()[1:],  # start marker lost
        bulletin()[:-1],  # end marker lost
    ],
)
def test_damaged_copy_in_the_archive_never_removes_a_good_row(conn, damaged):
    stored = load(conn, bulletin())
    assert load(conn, damaged) == stored
    assert refusals(conn) == []
    assert conn.execute("SELECT kind FROM revisions_seen").fetchall() == [("text",)]


def test_stored_row_that_now_reads_as_another_bulletin_is_refused(conn):
    load(conn, bulletin())
    conn.execute("UPDATE evidence SET evidence_id = 'nhc:AL992025:26:20250817T2000Z'")
    load(conn, "")
    assert conn.execute("SELECT count(*) FROM evidence").fetchone()[0] == 0
    assert "now reads as" in refusals(conn)[0][2]


def test_day_that_is_not_over_yet_is_not_loaded(conn):
    with pytest.raises(ValueError, match="isn't over yet"):
        nhc.load(conn, DAY, DAY, now=utc(2025, 8, 18), fetcher=lambda a, b: "")


RANGE = (utc(2025, 8, 1), utc(2025, 9, 10))


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        # The 5th fits twice in this range, and nothing else in the text helps.
        (bulletin(sent="052036", printed="?"), None),
        # Here the printed date settles which month, although the text is unreadable.
        (bulletin(sent="052036", printed="500 PM AST Fri Sep 05 2025").replace("Number", "No"),
         utc(2025, 9, 5, 20, 36)),
        # More than 12 hours from the printed time: one of the two was misread.
        (bulletin(sent="162036"), None),
    ],
)  # fmt: skip
def test_when_a_refused_bulletin_can_first_have_been_public(text, expected):
    _, (refusal,) = nhc.parse(text, RANGE)
    assert refusal.possible_from == expected


def test_lost_end_marker_never_hides_the_next_bulletin(conn):
    """26 is stored. It arrives again, glued to the new 27: that is more than a damaged copy."""
    new = bulletin(sent="181740", printed="200 PM AST Mon Aug 18 2025", utc="1800", number="27",
                   clock="200 PM AST")  # fmt: skip
    stored = load(conn, bulletin())
    glued = bulletin()[:-1] + new
    monday = date(2025, 8, 18)
    for text in (glued, "", glued):  # and the pieces are never trusted later on
        assert load(conn, text, monday, monday) == stored
        assert [r[1] for r in refusals(conn)] == [utc(2025, 8, 18, 17, 40)]
    # Whole again, word for word: nothing is missing any more.
    assert len(load(conn, bulletin() + new, monday, monday)) == 2
    assert refusals(conn) == []


def test_glued_bulletin_without_a_header_is_not_a_damaged_copy(conn):
    load(conn, bulletin())
    glued = bulletin()[:-1] + bulletin().replace("WTNT35 KNHC 172036", "WTNT35 KN")[1:]
    load(conn, glued)
    assert any("2 bulletins" in r[2] for r in refusals(conn))


@pytest.mark.parametrize("day", [date(2025, 8, 16), date(2025, 8, 18)])
def test_conflict_seen_on_an_edge_day_is_acted_on(conn, day):
    later = bulletin().replace("TURNS TOWARD", "HITS")
    load(conn, later)
    assert load(conn, bulletin() + later, day, day) == []
    assert len(refusals(conn)) == 2


def test_long_load_never_confuses_two_months(conn):
    """17 August and 17 September, same header. The second can't be read."""
    september = bulletin(printed="?")
    asked = []

    def archive(a, b):
        asked.append((a, b))
        return "".join(t for d, t in ((DAY, bulletin()), (date(2025, 9, 17), september))
                       if a <= d < b)  # fmt: skip

    stats, refused = nhc.load(conn, date(2025, 8, 1), date(2025, 9, 30), now=LATER,
                              fetcher=archive)  # fmt: skip
    assert conn.execute("SELECT count(*) FROM evidence").fetchone()[0] == 1
    assert [r[1] for r in refusals(conn)] == [utc(2025, 9, 17, 20, 36)]  # not from midnight
    assert (stats.inserted, len(refused)) == (1, 1)
    assert all((b - a).days <= 27 for a, b in asked)
    days = conn.execute("SELECT count(*) FROM source_loads").fetchone()[0]
    assert days == 61  # no day skipped between two parts


@pytest.mark.parametrize(
    "original",
    [bulletin(utc="????"), bulletin(number="27")],  # unreadable; another advisory's
)
def test_correction_leaves_a_gap_unless_its_own_original_is_served(original):
    _, refused = nhc.parse(original + bulletin(correction=" CCA"))
    assert [r.leaves_gap for r in refused if "correction reuses" in r.reason] == [True]


@pytest.mark.parametrize(
    ("answer", "removed"),
    [
        (bulletin(correction=" CCA", utc="????"), False),  # a broken correction, not a copy
        (bulletin(utc="????") + bulletin(printed="?"), True),  # two of them: no longer clear
    ],
)
def test_what_does_not_count_as_a_damaged_copy(conn, answer, removed):
    load(conn, bulletin())
    assert (load(conn, answer) == []) is removed
    assert len(refusals(conn)) == (3 if removed else 1)


def test_misplaced_bulletin_stays_refused_when_its_own_day_is_loaded(conn):
    week_before = bulletin(sent="102036", printed="500 PM AST Sun Aug 10 2025")
    load(conn, week_before)
    assert load(conn, "", date(2025, 8, 10), DAY) == [] and refusals(conn) != []


def test_correction_sent_in_the_same_minute_does_not_vouch_for_itself():
    """Another office, so the headers differ, but nothing shows which of the two came first."""
    fix = bulletin(correction=" CCA").replace("KNHC", "KWNH")
    rows, refused = nhc.parse(bulletin() + fix)
    assert len(rows) == 1 and "without the version before it" in refused[0].reason


def test_refusals_rows_and_loaded_mark_are_saved_together(conn, monkeypatch):
    def crash(*a):
        raise RuntimeError("crash halfway")

    monkeypatch.setattr(db, "_mark_loaded", crash)
    with pytest.raises(RuntimeError):
        load(conn, bulletin() + bulletin(sent="171831", utc="????"))
    conn.rollback()
    assert refusals(conn) == []
    assert conn.execute("SELECT count(*) FROM evidence").fetchone()[0] == 0


# --- Parts of two bulletins that look like one, and rows that have to move ---------------------

NEXT = bulletin(sent="180236", printed="1100 PM AST Sun Aug 17 2025", utc="0300", number="27",
                clock="1100 PM AST").replace("125 MPH", "150 MPH")  # fmt: skip


@pytest.mark.parametrize(
    "lost_from",
    ["\x01", "WTNT35", "TCPAT5", "BULLETIN", "11"],
)  # how far the gap reaches into the next bulletin
@pytest.mark.parametrize("cut_at", ["\x03", "$$", "HAZARDS", "DISCUSSION", "MAXIMUM", "LOCATION"])
def test_later_text_is_never_served_at_the_earlier_time(conn, cut_at, lost_from):
    """The archive lost a stretch of text: the end of 26 and the start of 27, which came out six
    hours later. What is left can look like one bulletin with 26's header."""
    first, second = bulletin(), NEXT
    glued = first[: first.index(cut_at)] + second[second.index(lost_from) :]
    assert load(conn, glued) == [] and refusals(conn) != []


@pytest.mark.parametrize("resume", ["HAZARDS", "NEXT ADVISORY", "$$"])
def test_later_ending_on_an_earlier_bulletin_is_refused(conn, resume):
    """Nothing is there twice, but a section in between is gone."""
    glued = bulletin()[: bulletin().index("DISCUSSION")] + NEXT[NEXT.index(resume) :]
    rows, refused = nhc.parse(glued)
    assert rows == [] and "0 outlooks" in refused[0].reason


def test_stored_row_moves_when_its_text_reads_as_a_later_bulletin(conn):
    """The archive still has it, so it is served again under the right time. The old row must go."""
    late = bulletin(sent="172338")
    (right,) = load(conn, late)
    conn.execute("UPDATE evidence SET evidence_id = 'nhc:AL992025:26:20250817T1700Z',"
                 " available_at = '2025-08-17 17:01Z'")  # fmt: skip
    assert load(conn, late) == [right] and refusals(conn) == []
    (at,) = conn.execute("SELECT available_at FROM evidence").fetchone()
    assert at == utc(2025, 8, 17, 23, 39)


def test_wrongly_timed_row_goes_even_if_its_right_day_is_not_loaded(conn):
    late = bulletin(sent="172338")
    load(conn, late)
    conn.execute("UPDATE evidence SET evidence_id = 'nhc:AL992025:26:20250816T1700Z',"
                 " available_at = '2025-08-16 17:01Z', period_start = '2025-08-16',"
                 " period_end = '2025-08-16'")  # fmt: skip
    day = date(2025, 8, 16)
    assert load(conn, late, day, day) == []
    assert [r[1] for r in refusals(conn)] == [utc(2025, 8, 17, 23, 38)]  # not lost silently
    assert len(load(conn, late)) == 1 and refusals(conn) == []


def misfiled(text, on):
    """An archive that has this bulletin on one day only, whatever its text says."""
    return lambda a, b: text if a <= on < b else ""


@pytest.mark.parametrize(
    ("text", "first"),
    [
        (bulletin(sent="102036", printed="500 PM AST Sun Aug 10 2025"), date(2025, 8, 10)),
        # Only minutes before the day the archive has it on.
        (bulletin(sent="162338", printed="500 PM AST Sat Aug 16 2025"), date(2025, 8, 16)),
    ],
)
def test_misfiled_bulletin_is_not_believed_in_a_wider_load(conn, text, first):
    on_18th = misfiled(text, DAY)
    edge = DAY if first.day == 10 else date(2025, 8, 18)
    nhc.load(conn, edge, edge, now=LATER, fetcher=on_18th)
    before = refusals(conn)
    assert before and before[0][1] >= utc(2025, 8, 17)
    for fetcher in (on_18th, lambda a, b: ""):
        nhc.load(conn, first, DAY, now=LATER, fetcher=fetcher)
        assert conn.execute("SELECT count(*) FROM evidence").fetchone()[0] == 0
        assert [r[:2] for r in refusals(conn)] == [r[:2] for r in before]


def test_misfiled_copy_is_harmless_if_the_archive_has_it_on_its_own_day_too(conn):
    text = bulletin(sent="102036", printed="500 PM AST Sun Aug 10 2025")
    week_before = date(2025, 8, 10)
    both = lambda a, b: text * sum(a <= d < b for d in (week_before, DAY))  # noqa: E731
    nhc.load(conn, DAY, DAY, now=LATER, fetcher=both)
    assert refusals(conn) != []
    nhc.load(conn, week_before, DAY, now=LATER, fetcher=both)
    assert conn.execute("SELECT available_at FROM evidence").fetchall() == [
        (utc(2025, 8, 10, 21, 0),)
    ]
    assert refusals(conn) == []


def test_bulletin_above_the_first_header_is_not_dropped(conn):
    """Its own header is damaged, and it is glued in front of a readable one."""
    lost = bulletin().replace("WTNT35 KNHC 172036", "WTNT35 KN")[:-1]
    assert load(conn, lost + NEXT) == []
    assert utc(2025, 8, 17, 21, 0) in [r[1] for r in refusals(conn)]  # from its printed time
    # Also when the readable one is here a second time, whole.
    conn.execute("DELETE FROM refused_bulletins")
    assert len(load(conn, lost + NEXT + NEXT, DAY, date(2025, 8, 18))) == 1
    assert [r[1] for r in refusals(conn)] == [utc(2025, 8, 17, 21, 0)]


@pytest.mark.parametrize("line", ["$$\n", "HAZARDS AFFECTING LAND\n"])
def test_one_mangled_copy_never_costs_a_stored_bulletin(conn, line):
    """But something may hide in it, so the day has a hole, whatever later loads bring."""
    stored = load(conn, bulletin())
    for answer in (bulletin().replace(line, ""), "", bulletin()):
        assert load(conn, answer) == stored
        ((_, at, reason),) = refusals(conn)
        assert at == utc(2025, 8, 17, 20, 36) and "between one pair of markers" in reason


def test_a_mangled_original_still_makes_its_correction_doubtful(conn):
    fix, first = bulletin(correction=" CCA"), bulletin().replace("$$\n", "")
    rows, refused = nhc.parse(first + fix)
    assert rows == [] and len(refused) == 2


@pytest.mark.parametrize("stray", ["\x01\n926 \nWTNT35 KN", "Forecaster Example\n\x03"])
def test_a_marker_without_its_partner_is_a_lost_bulletin(conn, stray):
    assert len(load(conn, bulletin() + stray)) == 1
    assert refusals(conn) != []


def test_a_row_that_gets_another_id_keeps_its_later_time(conn):
    (right,) = load(conn, bulletin())
    conn.execute("UPDATE evidence SET evidence_id = 'nhc:AL992025:26:20250817T2338Z',"
                 " available_at = '2025-08-17 23:39Z'")  # fmt: skip
    assert load(conn, bulletin()) == [right]
    (at,) = conn.execute("SELECT available_at FROM evidence").fetchone()
    assert at == utc(2025, 8, 17, 23, 39)


def test_an_empty_answer_doesnt_settle_a_misfiled_bulletin(conn):
    """Row and refusal both exist, and the archive has neither copy today: both stay."""
    text = bulletin(sent="102036", printed="500 PM AST Sun Aug 10 2025")
    week_before = date(2025, 8, 10)
    nhc.load(conn, week_before, week_before, now=LATER, fetcher=misfiled(text, week_before))
    nhc.load(conn, DAY, DAY, now=LATER, fetcher=misfiled(text, DAY))
    before = refusals(conn)
    assert before != []
    assert len(load(conn, "", week_before, DAY)) == 1 and refusals(conn) == before
    # Now the archive has it on the 17th only: the row can't be trusted.
    nhc.load(conn, week_before, DAY, now=LATER, fetcher=misfiled(text, DAY))
    assert conn.execute("SELECT count(*) FROM evidence").fetchone()[0] == 0
