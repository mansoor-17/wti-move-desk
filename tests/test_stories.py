"""Stories: the 14:30 ET cutoff, no leak through grouping, copies, merge rules. All headlines are
invented. CI uses a small stand-in for the embedding model: shared words -> similar vectors."""

import hashlib
import importlib.util
import re
from datetime import UTC, date, datetime, timedelta

import numpy as np
import psycopg
import pytest

from ingest import config, db
from ingest.cli import news_lines, window_from_db
from ingest.models import EvidenceRow, PriceRow
from ingest.news import embed, stories
from ingest.news import filter as oil_filter
from ingest.timeutil import NY, et_to_utc

SUMMER, WINTER = date(2025, 8, 6), date(2026, 1, 14)  # Wednesdays; UTC-4 and UTC-5


def stand_in(texts):
    out = np.zeros((len(texts), embed.DIM), dtype=np.float32)
    for row, text in zip(out, texts, strict=True):
        for w in re.findall(r"[a-z0-9]+", text.lower()):
            row[int(hashlib.md5(w.encode()).hexdigest(), 16) % embed.DIM] += 1
        row /= np.linalg.norm(row)
    return out


def article(n, title, at, outlet="example.com"):
    day = at.astimezone(NY).date()
    return EvidenceRow(
        evidence_id=f"gdelt:{n:06}", source="gdelt", series_id="gkg", period_start=day,
        period_end=day, value=None, available_at=at, available_at_basis="gdelt_first_seen",
        title=title, url=f"https://{outlet}/{n}", payload={"outlet": outlet},
    )  # fmt: skip


def add_price(conn, *days):
    db.insert_prices(conn, [
        PriceRow(series_id="DCOILWTICO", date=d, value=60, market_time=et_to_utc(d, "14:30"),
                 available_at=et_to_utc(d, "14:30"), available_at_basis="market_close_rule")
        for d in days
    ])  # fmt: skip


def prepare(conn, day, skip=()):
    """Weekday prices and "loaded" marks for the days a build of `day` needs."""
    days = [day - timedelta(days=i) for i in range(14)]
    add_price(conn, *(d for d in days if d.weekday() < 5))
    for d in days:
        if d not in skip:
            db.replace_news_day(conn, "gdelt", d, [], batches_seen=96,
                                filter_version=oil_filter.version())  # fmt: skip


def build(conn, day, encode=stand_in):
    stories.build_day(conn, day, encode)
    return stories.candidates(conn, et_to_utc(day, "14:30"))


# --- the cutoff -----------------------------------------------------------------------------


@pytest.mark.parametrize("day", [SUMMER, WINTER])
def test_1430_is_in_and_1431_is_out(conn, day):
    prepare(conn, day)
    db.insert_evidence(conn, [
        article(1, "Refinery fire shuts Gulf plant", et_to_utc(day, "14:30")),
        article(2, "Pipeline blast halts northern exports", et_to_utc(day, "14:31")),
    ])  # fmt: skip
    assert [s["title"] for s in build(conn, day)] == ["Refinery fire shuts Gulf plant"]
    stored = conn.execute("SELECT evidence_id FROM news_story_articles").fetchall()
    assert stored == [("gdelt:000001",)]  # the late one is nowhere, not even as background


def test_window_opens_just_after_the_previous_settlement(conn):
    prepare(conn, SUMMER)
    db.insert_evidence(conn, [
        article(1, "Tanker seized near strait", et_to_utc(date(2025, 8, 5), "14:30")),
        article(2, "Ministers call emergency meeting", et_to_utc(date(2025, 8, 5), "14:45")),
    ])  # fmt: skip
    assert [s["title"] for s in build(conn, SUMMER)] == ["Ministers call emergency meeting"]


def test_monday_covers_the_weekend(conn):
    monday = date(2025, 8, 4)
    prepare(conn, monday)
    db.insert_evidence(conn, [article(1, "Producers meet", et_to_utc(date(2025, 8, 3), "09:00"))])
    assert len(build(conn, monday)) == 1


# --- no leak through grouping -----------------------------------------------------------------


def _snapshot(conn):
    return (
        conn.execute("SELECT * FROM news_stories ORDER BY story_id").fetchall(),
        conn.execute("SELECT * FROM news_story_articles ORDER BY evidence_id").fetchall(),
    )


def test_later_articles_change_nothing(conn):
    prepare(conn, SUMMER)
    t = et_to_utc(SUMMER, "10:00")
    db.insert_evidence(conn, [
        article(1, "Ministers agree surprise output deal", t),
        article(2, "Ministers agree surprise output deal today", t + timedelta(hours=1)),
        article(3, "Storm shuts offshore platforms", t + timedelta(hours=2)),
    ])  # fmt: skip
    build(conn, SUMMER)
    before = _snapshot(conn)
    late = et_to_utc(SUMMER, "14:45")
    db.insert_evidence(conn, [
        article(10 + i, title, late)
        for i, title in enumerate([
            "Ministers agree surprise output deal", "Storm shuts offshore platforms",
            "Storm shuts offshore platforms as ministers agree surprise output deal"])
    ])  # fmt: skip
    build(conn, SUMMER)
    assert _snapshot(conn) == before


def test_later_articles_never_change_earlier_groups():
    """Same property on the grouping code alone: every prefix in time groups the same way."""
    words = ["output", "deal", "storm", "strike", "tanker", "export"]
    rng = np.random.default_rng(3)
    t0 = datetime(2025, 8, 6, 12, tzinfo=UTC)
    arts = [
        stories.Article(f"g{i:03}", " ".join(rng.choice(words, 4)), "x.com",
                        t0 + timedelta(minutes=15 * (i // 3)))
        for i in range(90)
    ]  # fmt: skip
    vecs = stand_in([a.title for a in arts])

    def groups(n):
        return [
            (s.first.evidence_id, [m.evidence_id for m in s.members], s.novelty)
            for s in stories.group(arts[:n], vecs[:n], t0)
        ]

    full = groups(90)
    assert 5 < len(full) < 80  # the data really does produce both merges and splits
    for n in (30, 60):
        ids = {a.evidence_id for a in arts[:n]}
        cut = [(f, [m for m in ms if m in ids], nov) for f, ms, nov in full if f in ids]
        assert groups(n) == cut


def test_database_refuses_a_story_or_article_after_as_of(conn):
    prepare(conn, SUMMER)
    db.insert_evidence(conn, [
        article(1, "Refinery fire", et_to_utc(SUMMER, "10:00")),
        article(2, "Late refinery news", et_to_utc(SUMMER, "14:31")),
    ])  # fmt: skip
    build(conn, SUMMER)
    as_of, late = et_to_utc(SUMMER, "14:30"), et_to_utc(SUMMER, "14:31")
    with pytest.raises(psycopg.errors.CheckViolation), conn.transaction():
        conn.execute(
            "INSERT INTO news_stories VALUES (%s, %s, 'gdelt:000002', 't', %s, 'gdelt_first_seen',"
            " true, 1, 1, 1, NULL)", (SUMMER, as_of, late),
        )  # fmt: skip
    with pytest.raises(psycopg.errors.CheckViolation), conn.transaction():
        conn.execute(
            "INSERT INTO news_story_articles VALUES (%s, %s, 'gdelt:000001', 'gdelt:000002', %s)",
            (SUMMER, as_of, late),
        )
    # Claiming a later as_of doesn't help: it must match the build's.
    with pytest.raises(psycopg.errors.ForeignKeyViolation), conn.transaction():
        conn.execute(
            "INSERT INTO news_story_articles VALUES (%s, %s, 'gdelt:000001', 'gdelt:000002', %s)",
            (SUMMER, late, late),
        )


def test_a_day_never_sees_the_next_days_counts(conn):
    """A story's row says how many copies were out by ITS build's as_of. Filtering stories only by
    available_at would hand day T the counts of day T+1's build."""
    next_day = SUMMER + timedelta(days=1)
    prepare(conn, next_day)
    title, t = "Ministers agree surprise output deal", et_to_utc(SUMMER, "10:00")
    db.insert_evidence(conn, [article(1, title, t), article(2, title, t + timedelta(hours=20))])
    build(conn, SUMMER)
    build(conn, next_day)
    (seen,) = stories.candidates(conn, et_to_utc(SUMMER, "14:30"))
    assert seen["articles"] == 1
    # And day T's candidate is only background on T+1, so T's build must not show through there.
    assert stories.candidates(conn, et_to_utc(next_day, "14:30")) == []
    with pytest.raises(stories.NewsNotReady, match="no stories were built"):
        stories.candidates(conn, et_to_utc(SUMMER, "14:31"))  # only a real build's as_of works


def test_database_refuses_a_false_first_seen_time(conn):
    """The article's real stamp is 15:00 ET; claiming 14:00 in the story tables must fail."""
    prepare(conn, SUMMER)
    db.insert_evidence(conn, [
        article(1, "Refinery fire", et_to_utc(SUMMER, "10:00")),
        article(2, "Late refinery news", et_to_utc(SUMMER, "15:00")),
    ])  # fmt: skip
    build(conn, SUMMER)
    as_of, false_time = et_to_utc(SUMMER, "14:30"), et_to_utc(SUMMER, "14:00")
    with pytest.raises(psycopg.errors.ForeignKeyViolation), conn.transaction():
        conn.execute(
            "INSERT INTO news_story_articles VALUES (%s, %s, 'gdelt:000001', 'gdelt:000002', %s)",
            (SUMMER, as_of, false_time),
        )
    with pytest.raises(psycopg.errors.ForeignKeyViolation), conn.transaction():
        conn.execute(
            "INSERT INTO news_stories VALUES (%s, %s, 'gdelt:000002', 't', %s, 'gdelt_first_seen',"
            " true, 1, 1, 1, NULL)", (SUMMER, as_of, false_time),
        )  # fmt: skip


def test_database_refuses_a_build_that_does_not_end_at_1430(conn, monkeypatch):
    import dataclasses

    prepare(conn, SUMMER)
    w, since = stories.day_window(conn, SUMMER)
    late = dataclasses.replace(w, end=w.end + timedelta(minutes=90))
    monkeypatch.setattr(stories, "day_window", lambda *a: (late, since))
    with pytest.raises(psycopg.errors.CheckViolation):
        stories.build_day(conn, SUMMER, stand_in)
    conn.rollback()


def test_a_time_corrected_later_removes_the_stale_build(conn):
    prepare(conn, SUMMER)
    db.insert_evidence(conn, [article(1, "Refinery fire", et_to_utc(SUMMER, "14:20"))])
    assert len(build(conn, SUMMER)) == 1
    stats = db.insert_evidence(conn, [article(1, "Refinery fire", et_to_utc(SUMMER, "14:35"))])
    assert stats.times_moved_later == 1
    with pytest.raises(stories.NewsNotReady):
        stories.candidates(conn, et_to_utc(SUMMER, "14:30"))
    assert build(conn, SUMMER) == []


# --- copies -----------------------------------------------------------------------------------

SITES = ["Harbor Times", "KXYZ", "Valley Post", "Metro Daily"]


def wire_copies(n=200):
    t = et_to_utc(SUMMER, "09:00")
    base = "Producers group agrees to raise oil output by 300,000 barrels a day"
    rows = []
    for i in range(n):
        site = f"{SITES[i % 4]} {i}"
        ending = ["", f" | {site}", f" - {site}", f" – {site}"][i % 4]
        outlet = re.sub(r"\W", "", site.lower()) + ".com"
        # Stored in reverse order, so "first" must come from the time, not from insertion.
        rows.append(article(i, base + ending, t + timedelta(minutes=15 * ((n - i) // 20)), outlet))
    return rows


def check_200_copies(conn, encode):
    prepare(conn, SUMMER)
    rows = wire_copies()
    db.insert_evidence(conn, rows)
    (story,) = build(conn, SUMMER, encode)
    assert (story["articles"], story["outlets"]) == (200, 200)
    assert story["available_at"] == min(r.available_at for r in rows)
    assert story["novelty"] == 1.0


def test_200_copies_are_one_story(conn):
    check_200_copies(conn, stand_in)


# --- what is never merged ---------------------------------------------------------------------


@pytest.mark.parametrize(
    ("a", "b", "conflict"),
    [
        ("Oil rises 2%", "Oil falls 2%", True),
        ("Stocks of crude up 3.0 million barrels", "Stocks of crude up 4.1 million barrels", True),
        ("Group adds 547,000 barrels a day", "Group adds 547K barrels a day", False),
        ("Extra 25% tariff, total 50%", "Tariff now 50%", False),  # more detail, no contradiction
        ("Leader threatens tariffs on buyers", "Leader imposes tariffs on buyers", True),
        ("Sanctions on shipper", "Oil prices rise on sanctions on shipper", True),
        ("Ministers meet in Vienna", "Vienna hosts ministers", False),
        ("Q2 profit beats forecasts", "Profit beats forecasts", False),
    ],
)
def test_facts_that_embeddings_miss(a, b, conflict):
    fa, fb = stories.Facts.of(a), stories.Facts.of(b)
    assert fa.conflicts(fb) is conflict
    assert fb.conflicts(fa) is conflict


def _group(pairs, sims, window_start=datetime(2025, 8, 1, tzinfo=UTC)):
    """Two articles with an exact similarity."""
    arts = [stories.Article(f"g{i}", t, "x.com", at) for i, (t, at) in enumerate(pairs)]
    v = np.zeros((2, embed.DIM), dtype=np.float32)
    v[0, 0] = 1
    v[1, :2] = sims, np.sqrt(1 - sims**2)
    return stories.group(arts, v, window_start)


T = datetime(2025, 8, 6, 12, tzinfo=UTC)


def test_similarity_limit():
    assert len(_group([("a b", T), ("c d", T + timedelta(hours=1))], 0.91)) == 1
    two = _group([("a b", T), ("c d", T + timedelta(hours=1))], 0.89)
    assert len(two) == 2
    assert two[1].novelty == pytest.approx(0.11, abs=1e-5)
    assert two[1].nearest is two[0]


def test_a_copy_after_48_hours_is_a_new_story_with_no_novelty():
    assert len(_group([("a", T), ("a", T + timedelta(hours=48))], 1.0)) == 1
    two = _group([("a", T), ("a", T + timedelta(hours=48, minutes=15))], 1.0)
    assert len(two) == 2
    assert two[1].novelty == pytest.approx(0, abs=1e-6)


def test_joining_a_story_from_before_the_window_needs_near_identical_wording():
    """Otherwise a real event could vanish into an older story and never be a candidate."""
    pairs = [("a", T - timedelta(hours=1)), ("b", T + timedelta(hours=1))]
    assert len(_group(pairs, 0.93, window_start=T)) == 2
    assert len(_group(pairs, 0.96, window_start=T)) == 1
    assert len(_group(pairs, 0.93)) == 1  # both inside the window: the normal limit


def test_reports_in_the_same_batch_do_not_make_each_other_old():
    """GDELT's stamp can't say which of two articles in one 15-minute batch came first."""
    assert [s.novelty for s in _group([("a", T), ("b", T)], 0.85)] == [1.0, 1.0]


def test_novelty_ignores_a_conflicting_headline():
    two = _group([("Oil rises 2%", T), ("Oil falls 2%", T + timedelta(hours=1))], 0.97)
    assert (len(two), two[1].novelty, two[1].nearest) == (2, 1.0, None)


# --- refusing to guess ------------------------------------------------------------------------


def test_missing_lookback_day_stops_the_build(conn):
    prepare(conn, SUMMER, skip=[date(2025, 7, 31)])
    with pytest.raises(stories.NewsNotReady, match="2025-07-31"):
        build(conn, SUMMER)


def test_day_loaded_with_an_older_filter_stops_the_build(conn):
    prepare(conn, SUMMER)
    db.replace_news_day(conn, "gdelt", SUMMER, [], batches_seen=96, filter_version="old")
    with pytest.raises(stories.NewsNotReady, match="2025-08-06"):
        build(conn, SUMMER)


@pytest.mark.parametrize("key", ["filter", "same_story_similarity"])
def test_stories_built_with_other_settings_are_not_served(conn, key):
    """After a rule changes, an old build may hold wrong times or groups."""
    prepare(conn, SUMMER)
    db.insert_evidence(conn, [article(1, "Refinery fire", et_to_utc(SUMMER, "10:00"))])
    build(conn, SUMMER)
    conn.execute(
        "UPDATE news_builds SET settings = settings || jsonb_build_object(%s::text, 0)", (key,)
    )
    with pytest.raises(stories.NewsNotReady, match="other settings"):
        stories.candidates(conn, et_to_utc(SUMMER, "14:30"))


def test_reloading_hurricane_bulletins_keeps_the_stories(conn):
    prepare(conn, SUMMER)
    build(conn, SUMMER)
    for rule in ("old", "new"):
        db.replace_news_day(conn, "nhc", SUMMER, [], filter_version=rule)
    assert stories.candidates(conn, et_to_utc(SUMMER, "14:30")) == []  # built, no news


def test_status_does_not_count_a_day_loaded_with_an_older_filter(conn):
    prepare(conn, SUMMER)
    window = window_from_db(conn, SUMMER)[0]
    assert "gdelt  0 articles in the window  <--" not in "\n".join(news_lines(conn, window))
    conn.execute("UPDATE source_loads SET filter_version = 'old'")
    assert "gdelt  0 articles in the window  <-- NOT LOADED" in "\n".join(news_lines(conn, window))


def test_scores_do_not_depend_on_the_order_of_the_sums():
    """The CPU may add the 384 products in any order. Shuffling them must not change a digit."""
    rng = np.random.default_rng(0)
    v = rng.normal(size=(300, embed.DIM)).astype(np.float32) + 0.5
    v /= np.linalg.norm(v, axis=1, keepdims=True)
    start = et_to_utc(date(2025, 8, 5), "14:30")
    found = [
        stories.Article(f"{i:03}", "Refinery fire", "", start + timedelta(minutes=i + 1))
        for i in range(len(v))
    ]
    a = stories.group(found, v, start)
    b = stories.group(found, v[:, rng.permutation(embed.DIM)], start)
    assert len(a) > 100
    assert [s.novelty for s in a] == [s.novelty for s in b]


@pytest.mark.parametrize("name", stories.WORD_LISTS)
def test_changing_a_word_list_makes_old_stories_unusable(conn, monkeypatch, name):
    prepare(conn, SUMMER)
    build(conn, SUMMER)
    lists = stories._word_lists()
    monkeypatch.setattr(stories, "_word_lists", lambda: {**lists, name: lists[name] | {"zigzag"}})
    with pytest.raises(stories.NewsNotReady, match="other settings"):
        stories.candidates(conn, et_to_utc(SUMMER, "14:30"))


def test_changing_the_grouping_code_makes_old_stories_unusable(conn, monkeypatch):
    prepare(conn, SUMMER)
    build(conn, SUMMER)
    monkeypatch.setattr(stories, "GROUP_RULE", stories.GROUP_RULE + 1)
    with pytest.raises(stories.NewsNotReady, match="other settings"):
        stories.candidates(conn, et_to_utc(SUMMER, "14:30"))


@pytest.mark.parametrize("lost", [date(2025, 8, 5), date(2025, 7, 31)])  # T-1; in the lookback
def test_a_missing_price_day_stops_the_build(conn, lost):
    """Without 5 August's price, the 6 August window would open on the 4th."""
    prepare(conn, SUMMER)
    conn.execute("DELETE FROM prices WHERE date = %s", (lost,))
    with pytest.raises(stories.NewsNotReady, match=f"WTI price missing for: {lost}"):
        build(conn, SUMMER)


def test_a_day_without_a_price_is_refused(conn):
    prepare(conn, SUMMER)
    with pytest.raises(stories.NewsNotReady, match="not a trading day"):
        build(conn, SUMMER + timedelta(days=1))


@pytest.mark.parametrize("lost", [date(2025, 8, 5), date(2025, 7, 31)])  # T-1; in the lookback
def test_a_build_is_refused_once_a_late_price_changes_its_window(conn, monkeypatch, lost):
    """A price day is wrongly listed as blank, the day is built, then the price turns up."""
    prepare(conn, SUMMER)
    db.insert_evidence(conn, [article(1, "Refinery fire", et_to_utc(date(2025, 8, 5), "10:00"))])
    price = conn.execute("DELETE FROM prices WHERE date = %s RETURNING value", (lost,)).fetchone()
    assert price
    with monkeypatch.context() as m:
        blank = {**config.sources(), "wti_blank_days": [lost]}
        m.setattr(config, "sources", lambda: blank)
        build(conn, SUMMER)
    add_price(conn, lost)
    with pytest.raises(stories.NewsNotReady, match="another window"):
        stories.candidates(conn, et_to_utc(SUMMER, "14:30"))
    assert build(conn, SUMMER) == []  # Tuesday 10:00 was before the real window


@pytest.mark.parametrize("column", ["window_start", "lookback_start"])
def test_a_build_with_another_window_is_refused(conn, column):
    prepare(conn, SUMMER)
    build(conn, SUMMER)
    conn.execute(f"UPDATE news_builds SET {column} = {column} - interval '1 day'")
    with pytest.raises(stories.NewsNotReady, match="another window"):
        stories.candidates(conn, et_to_utc(SUMMER, "14:30"))


def test_a_build_is_refused_when_a_price_it_relied_on_is_gone(conn):
    prepare(conn, SUMMER)
    build(conn, SUMMER)
    conn.execute("DELETE FROM prices WHERE date = '2025-08-01'")
    with pytest.raises(stories.NewsNotReady, match="WTI price missing"):
        stories.candidates(conn, et_to_utc(SUMMER, "14:30"))


def test_status_does_not_count_stories_it_would_not_serve(conn, monkeypatch):
    prepare(conn, SUMMER)
    db.insert_evidence(conn, [article(1, "Refinery fire", et_to_utc(SUMMER, "10:00"))])
    build(conn, SUMMER)
    window = window_from_db(conn, SUMMER)[0]
    assert "stories 1 candidates" in "\n".join(news_lines(conn, window))
    monkeypatch.setattr(stories, "GROUP_RULE", 0)
    assert "stories NOT READY" in "\n".join(news_lines(conn, window))


def test_changing_the_headline_rule_makes_embeddings_again(conn, monkeypatch):
    db.insert_evidence(conn, [article(1, "Refinery fire", et_to_utc(SUMMER, "10:00"))])
    assert (embed.embed_missing(conn, stand_in), embed.embed_missing(conn, stand_in)) == (1, 0)
    monkeypatch.setattr(embed, "HEADLINE_RULE", embed.HEADLINE_RULE + 1)
    assert embed.embed_missing(conn, stand_in) == 1


# --- headline clean-up and storage ------------------------------------------------------------


@pytest.mark.parametrize(
    ("title", "outlet", "expected"),
    [
        ("Ministers agree new output deal | Valley Post", "vp.com",
         "Ministers agree new output deal"),
        ("Ministers agree new output deal - Valley Post", "valleypost.com",
         "Ministers agree new output deal"),
        ("Oil slips again on Monday - Brent at $66", "valleypost.com",
         "Oil slips again on Monday - Brent at $66"),
        ("Oil slips | KXYZ", "kxyz.com", "Oil slips | KXYZ"),  # too short to cut safely
    ],
)  # fmt: skip
def test_site_name_is_removed(title, outlet, expected):
    assert embed.headline(title, outlet) == expected


def test_vectors_survive_the_database_exactly(conn):
    prepare(conn, SUMMER)
    db.insert_evidence(conn, [article(1, "Refinery fire shuts plant", et_to_utc(SUMMER, "10:00"))])
    assert embed.embed_missing(conn, stand_in) == 1
    assert embed.embed_missing(conn, stand_in) == 0  # done once
    text = conn.execute("SELECT embedding::text FROM evidence").fetchone()[0]
    assert np.array_equal(embed.from_sql([text]), stand_in(["Refinery fire shuts plant"]))


# --- the real model (runs where `uv sync --extra news` was done) ------------------------------

real_model = pytest.mark.skipif(
    importlib.util.find_spec("sentence_transformers") is None,
    reason="real model not installed (uv sync --extra news)",
)


@pytest.fixture(scope="module")
def model():
    return embed.local_encoder()


@real_model
def test_200_copies_are_one_story_with_the_real_model(conn, model):
    check_200_copies(conn, model)


@real_model
def test_real_model_sees_the_same_event_and_the_guards_are_needed(model):
    a, b, c, d = model([
        "Producers group agrees to raise oil output by 300,000 barrels a day",
        "Producers group agrees to increase oil output by 300,000 barrels per day",
        "Oil prices rise 2% on supply worries", "Oil prices fall 2% on supply worries",
    ])  # fmt: skip
    assert a @ b > 0.90
    assert c @ d > 0.90  # over the merge limit: only Facts tells rise from fall
