"""Group copies of one report into a story, and score how new each story is (ADR-005).

The leak this file must avoid is subtle. Clustering all articles at once would let a 16:00 article
change how the 14:00 ones are grouped, counted or titled, although every row passes the gate. So:
  1. only articles with available_at <= as_of are read, and
  2. they are handled in time order, each compared with EARLIER stories only. The first article
     fixes the story's title and first-seen time for good.
Every comparison is exact (no approximate index), so the same rows always give the same stories.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from functools import cache

import numpy as np
from psycopg.types.json import Jsonb

from ingest import config, missing
from ingest.news import embed
from ingest.news import filter as oil_filter
from ingest.timeutil import NY, WINDOW_CLOSE, Window, et_to_utc, window_for

WORD_LISTS = ("up", "down", "flat", "threat", "act", "market")
GROUP_RULE = 2  # raise when the grouping code changes, so stories built by the old code are refused
# Embeddings are rounded to whole multiples of 1/2^20 before they are compared. Sums of whole
# numbers this size are exact, so a similarity is the same to the last digit on any machine.
# Ordinary decimals differ in the 7th place, depending on how the CPU splits the work.
STEPS = 2.0**20


class NewsNotReady(RuntimeError):
    """Something the day needs was never loaded. "Not loaded" must not look like "no news"."""


@dataclass(frozen=True)
class Article:
    evidence_id: str
    title: str
    outlet: str
    available_at: datetime


@dataclass
class Story:
    first: Article
    members: list[Article] = field(default_factory=list)
    novelty: float = 1.0
    nearest: Story | None = None

    @property
    def outlets(self) -> int:
        return len({a.outlet for a in self.members})


@dataclass(frozen=True)
class Facts:
    """What embeddings are bad at. Two headlines that disagree on any of these are different
    events, however alike they look (examples in docs/notes/news-limits.md)."""

    numbers: frozenset[float]
    direction: str | None  # which way things moved: "up" | "down"
    stage: str | None  # "threat" | "act"
    market_move: bool  # describes a market's move, i.e. a reaction rather than an event

    @classmethod
    def of(cls, text: str) -> Facts:
        lists = _word_lists()
        # 547,000 and 547K are equal, and so are 3.0 and 3. "Q2" isn't an amount.
        plain = re.sub(r"(?<=\d),(?=\d{3})", "", text)
        found = re.findall(r"(?<![\w.])(\d+(?:\.\d+)?)([Kk]\b)?", plain)
        words = re.findall(r"[a-z]+", text.lower())
        stages = [s for s in ("threat", "act") if not lists[s].isdisjoint(words)]
        moves = lists["up"] | lists["down"] | lists["flat"]
        return cls(
            numbers=frozenset(float(n) * (1000 if k else 1) for n, k in found),
            direction=next((s for w in words for s in ("up", "down") if w in lists[s]), None),
            stage=stages[0] if len(stages) == 1 else None,  # both or neither: can't tell
            market_move=any(
                w in lists["market"] and not moves.isdisjoint(words[i + 1 : i + 3])
                for i, w in enumerate(words)
            ),
        )

    def conflicts(self, other: Facts) -> bool:
        return bool(
            (self.direction and other.direction and self.direction != other.direction)
            or (self.stage and other.stage and self.stage != other.stage)
            or self.market_move != other.market_move
            # One headline may simply give more detail; each having a number the other lacks
            # means they report different things.
            or (self.numbers - other.numbers and other.numbers - self.numbers)
        )


@cache
def _word_lists() -> dict[str, frozenset[str]]:
    cfg = config.load("news.yaml")["stories"]
    return {k: frozenset(cfg[k]) for k in WORD_LISTS}


def _closest_first(sims: np.ndarray, floor: float):
    """Positions above `floor`, most similar first; ties go to the earlier story. Works in chunks,
    because almost always one of the first few is the answer and a full sort is wasted."""
    pool = np.flatnonzero((sims >= floor) & (sims > 0))
    size = 32
    while len(pool):
        if len(pool) > size:
            cutoff = np.partition(sims[pool], -size)[-size]
            top, pool = pool[sims[pool] >= cutoff], pool[sims[pool] < cutoff]
        else:
            top, pool = pool, pool[:0]
        yield from top[np.argsort(-sims[top], kind="stable")]
        size *= 4


def group(articles: list[Article], vectors: np.ndarray, window_start: datetime) -> list[Story]:
    cfg = config.load("news.yaml")["stories"]
    old_limit = cfg["old_story_similarity"]
    limit, max_age = cfg["same_story_similarity"], timedelta(hours=cfg["same_story_hours"])
    order = sorted(
        range(len(articles)), key=lambda i: (articles[i].available_at, articles[i].evidence_id)
    )
    stories: list[Story] = []
    facts: list[Facts] = []
    whole = np.round(vectors.astype(np.float64) * STEPS)
    firsts = np.empty_like(whole)
    facts_of: dict[str, Facts] = {}

    for i in order:
        a, v = articles[i], whole[i]
        text = embed.headline(a.title, a.outlet)
        mine = facts_of.get(text) or facts_of.setdefault(text, Facts.of(text))
        sims = (firsts[: len(stories)] @ v) / STEPS**2

        home = None
        for j in _closest_first(sims, limit):
            began = stories[j].first.available_at
            if began <= window_start < a.available_at and sims[j] < old_limit:
                continue
            if a.available_at - began <= max_age and not mine.conflicts(facts[j]):
                home = stories[j]
                break
        if home:
            home.members.append(a)
            continue

        new = Story(first=a, members=[a])
        # Novelty: distance to the closest story that was already out. A conflicting headline is a
        # different event, not an older version of this one, so it doesn't count.
        for j in _closest_first(sims, 0.0):
            if stories[j].first.available_at < a.available_at and not mine.conflicts(facts[j]):
                new.novelty, new.nearest = max(0.0, 1.0 - float(sims[j])), stories[j]
                break
        firsts[len(stories)] = v
        stories.append(new)
        facts.append(mine)
    return stories


# --- one day --------------------------------------------------------------------------------


def lookback_start(conn, window: Window) -> datetime:
    """14:30 ET on the Nth trading day before the window opens. Trading days come from prices."""
    n = config.load("news.yaml")["stories"]["lookback_trading_days"]
    days = [
        r[0]
        for r in conn.execute(
            "SELECT date FROM prices WHERE series_id = 'DCOILWTICO' AND date < %s"
            " ORDER BY date DESC LIMIT %s",
            (window.prev_trading_day, n),
        )
    ]
    if len(days) < n:
        raise NewsNotReady(f"fewer than {n} WTI trading days are loaded before {window.day}")
    return et_to_utc(days[-1], WINDOW_CLOSE)


def _check_loaded(conn, start: datetime, end: datetime) -> None:
    need = {start.date() + timedelta(days=i) for i in range((end.date() - start.date()).days + 1)}
    have = {
        r[0]
        for r in conn.execute(
            "SELECT utc_day FROM source_loads WHERE source = 'gdelt' AND filter_version = %s",
            (oil_filter.version(),),
        )
    }
    if absent := sorted(need - have):
        raise NewsNotReady(
            "GDELT news is not loaded (or was loaded with an older oil filter) for: "
            + ", ".join(map(str, absent))
        )


def day_window(conn, day: date) -> tuple[Window, datetime]:
    """The day's window and the start of its lookback, always worked out from the stored prices.
    Refuses when a price day is missing: the window or the lookback would open too early."""
    if not conn.execute(
        "SELECT 1 FROM prices WHERE series_id = 'DCOILWTICO' AND date = %s", (day,)
    ).fetchone():
        raise NewsNotReady(f"{day} is not a trading day, or its WTI price isn't loaded")
    prev = missing.previous_price_day(conn, day)
    if not prev:
        raise NewsNotReady(f"no WTI price is loaded before {day}")
    window = window_for(day, prev)
    since = lookback_start(conn, window)
    if holes := missing.wti_prices(conn, since.astimezone(NY).date(), day):
        raise NewsNotReady("WTI price missing for: " + ", ".join(map(str, holes)))
    return window, since


def build_day(conn, day: date, encode: embed.Encoder | None = None) -> list[Story]:
    """Build and store the stories visible at the day's as_of. Replaces an earlier build."""
    window, since = day_window(conn, day)
    as_of = window.end
    _check_loaded(conn, since, as_of)
    embed.embed_missing(conn, encode)
    rows = conn.execute(
        "SELECT evidence_id, title, payload_json->>'outlet', available_at, embedding::text"
        " FROM evidence WHERE source = 'gdelt' AND available_at > %s AND available_at <= %s"
        " ORDER BY available_at, evidence_id",
        (since, as_of),
    ).fetchall()
    articles = [Article(r[0], r[1], r[2] or "", r[3]) for r in rows]
    stories = group(articles, embed.from_sql([r[4] for r in rows]), window.start)
    _store(conn, window, since, len(articles), stories)
    return stories


def _settings() -> dict:
    """What a build depends on. Word lists are saved as a short fingerprint; order in a list
    doesn't matter."""
    lists = json.dumps({k: sorted(v) for k, v in _word_lists().items()}, sort_keys=True)
    return {
        "grouping": f"{hashlib.sha256(lists.encode()).hexdigest()[:12]}.r{GROUP_RULE}",
        "embedding": embed.model_id(),
        "filter": oil_filter.version(),
        **{k: v for k, v in config.load("news.yaml")["stories"].items() if k not in WORD_LISTS},
    }


def _store(conn, window: Window, since: datetime, n: int, stories: list[Story]) -> None:
    day, as_of = window.day, window.end
    conn.execute("DELETE FROM news_builds WHERE day = %s", (day,))
    conn.execute(
        "INSERT INTO news_builds (day, window_start, as_of, lookback_start, articles, settings)"
        " VALUES (%s, %s, %s, %s, %s, %s)",
        (day, window.start, as_of, since, n, Jsonb(_settings())),
    )
    with conn.cursor() as cur:
        cur.executemany(
            "INSERT INTO news_stories (day, as_of, story_id, title, available_at,"
            " available_at_basis, in_window, articles, outlets, novelty, nearest_story_id)"
            " VALUES (%s, %s, %s, %s, %s, 'gdelt_first_seen', %s, %s, %s, %s, %s)",
            [
                (day, as_of, s.first.evidence_id, s.first.title, s.first.available_at,
                 s.first.available_at > window.start, len(s.members), s.outlets, s.novelty,
                 s.nearest.first.evidence_id if s.nearest else None)
                for s in stories
            ],
        )  # fmt: skip
        cur.executemany(
            "INSERT INTO news_story_articles (day, as_of, story_id, evidence_id, available_at)"
            " VALUES (%s, %s, %s, %s, %s)",
            [
                (day, as_of, s.first.evidence_id, a.evidence_id, a.available_at)
                for s in stories
                for a in s.members
            ],
        )
    conn.commit()


def candidates(conn, as_of: datetime) -> list[dict]:
    """Stories first seen inside the window that ends at `as_of`, most copied first.

    Takes the run's as_of, not a day, and reads that build only. Counts and novelty belong to the
    build they were made for: `available_at <= as_of` alone would also return later days' builds,
    whose counts include later news. A build made with other settings (say, before a time-stamping
    fix), or with a window that no longer matches the stored prices, is refused, not served.
    """
    build = conn.execute(
        "SELECT day, settings, window_start, lookback_start FROM news_builds WHERE as_of = %s",
        (as_of,),
    ).fetchone()
    if not build:
        raise NewsNotReady(f"no stories were built for as_of {as_of}")
    if build[1] != _settings():
        raise NewsNotReady(f"stories for as_of {as_of} were built with other settings: rebuild")
    window, since = day_window(conn, build[0])
    if (window.start, since) != build[2:]:
        raise NewsNotReady(f"stories for as_of {as_of} were built with another window: rebuild")
    cols = ("story_id", "title", "available_at", "articles", "outlets", "novelty",
            "nearest_story_id", "nearest_title", "nearest_at")  # fmt: skip
    return [
        dict(zip(cols, r, strict=True))
        for r in conn.execute(
            "SELECT s.story_id, s.title, s.available_at, s.articles, s.outlets, s.novelty,"
            " s.nearest_story_id, n.title, n.available_at"
            " FROM news_stories s LEFT JOIN news_stories n"
            " ON n.as_of = s.as_of AND n.story_id = s.nearest_story_id"
            " WHERE s.as_of = %(as_of)s AND s.available_at <= %(as_of)s AND s.in_window"
            " ORDER BY s.articles DESC, s.available_at, s.story_id",
            {"as_of": as_of},
        )
    ]
