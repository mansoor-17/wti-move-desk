"""Hurricane bulletins (NHC public advisories) from Iowa State's archive (DESIGN.md §3).

NHC's own site refuses programs. The Iowa Environmental Mesonet keeps the same official text.

Each bulletin has two times: the one printed in it ("500 PM EDT", 2100 UTC) and the one when it was
sent (in the header, day + UTC time). It is usually sent about 15 minutes before the printed time,
but some are reissued long after it: one 2025 bulletin went out 158 minutes later. available_at is
therefore the LATER of the two. The sent time has no seconds, so "2036" can mean 20:36:59; it counts
as one minute later. A reissue is its own row and never replaces the original.

A load works in four steps: read each bulletin on its own (_read), put the texts we already stored
in place of the archive's (_prefer_stored), compare the bulletins with each other (_judge), store.
A bulletin whose time can't be trusted is refused, never guessed. Its text is kept and takes part in
every later load, so a reload that happens to lack one of two conflicting bulletins can't make the
other look fine. A bulletin the archive later repairs therefore stays refused as well: nothing says
whether it is a repair or a later replacement. If someone has checked it, they can delete its row
from refused_bulletins and load the day again.

Two things this can't see. A gap in the text that starts and ends inside the same section of two
bulletins. And a bulletin whose header and text agree on a day while the archive files it under
another: that shows only when the other day is loaded by itself. The 559 real bulletins of Aug-Sep
2024, 2025 and 2026 show no sign of either.
"""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from functools import cached_property

from ingest import db
from ingest.models import EvidenceRow
from ingest.sources._http import get_text
from ingest.sources.gdelt import SETTLE
from ingest.timeutil import NY

URL = "https://mesonet.agron.iastate.edu/cgi-bin/afos/retrieve.py"
PAGE = "https://mesonet.agron.iastate.edu/wx/afos/p.php?pil={pil}&e={sent:%Y%m%d%H%M}"
PRODUCTS = [f"TCPAT{i}" for i in range(1, 6)]  # Atlantic public advisories, one per active storm
LIMIT = 9999
# Raise this when the way bulletins are read changes. Days loaded with an older rule then count as
# not loaded, and a reload reads their stored texts again with the new rule.
LOAD_RULE = "r4"
# A header gives the day of the month only. With the three extra days a load fetches, this many days
# never hold the same day number twice, so "the 17th" always means one day.
MAX_DAYS = 25
MAX_GAP = timedelta(hours=12)  # sent vs printed; anything wider means we misread one of them

# Each bulletin sits between two control characters, so an odd one can't run into the next.
BULLETIN = re.compile(r"(?s)\x01(.*?)\x03")
# Put on top of each piece of a block that held several bulletins, so it is never trusted later.
CUT = "(cut from a block with several headers)"
OUTSIDE = "bulletin outside the start and end markers"
HEADER = re.compile(r"(?m)^WT[A-Z]{2}\d{2} ([A-Z]{4}) (\d{2})(\d{2})(\d{2})(?: ([A-Z]{3}))?\s*$")
SENT_KEY = re.compile(r"(?m)^(WT[A-Z]{2}\d{2} [A-Z]{4} \d{6})\b")  # product, office, time
PIL = re.compile(r"(?m)^(TCPAT\d)\s*$")
NUMBER = re.compile(r"(?mi)^(.+?)\s+((?:Special |Intermediate )?Advisory) Number\s+(\w+)")
STORM = re.compile(r"\b(AL\d{6})\b")
PRINTED_DATE = re.compile(  # 500 PM EDT Fri Jul 04 2025
    r"(?m)^(\d{1,4} (?:AM|PM) [A-Z]{3,4}) (\w{3}) (\w{3} \d{2} \d{4})\s*$"
)
PRINTED_UTC = re.compile(r"SUMMARY OF ((\d{1,4}) (AM|PM) \w+)\.\.\.(\d{2})(\d{2}) UTC")
CORRECTED = re.compile(r"(?i)\bcorrected\b")
WIND = re.compile(r"MAXIMUM SUSTAINED WINDS\.\.\.(\d+) MPH")
# A bulletin has each of these exactly once. Two, or none, means that text was lost and parts of two
# bulletins may have become one: the later one's news would then be served at the earlier one's
# time. Checked on 712 real bulletins (Aug-Oct 2024, Aug-Sep 2025 and 2026): no exception.
ONCE = {
    "headers": SENT_KEY,
    "bulletins": PIL,
    "title lines": re.compile(r"(?m)^BULLETIN"),
    "places": re.compile(r"(?m)^LOCATION\.\.\."),
    "wind lines": re.compile(r"(?m)^MAXIMUM SUSTAINED WINDS\.\.\."),
    "outlooks": re.compile(r"(?m)^DISCUSSION AND OUTLOOK"),
    "hazard sections": re.compile(r"(?m)^HAZARDS AFFECTING LAND"),
    "next-advisory sections": re.compile(r"(?m)^NEXT ADVISORY"),
    "end lines": re.compile(r"(?m)^\$\$"),
}
# Also once each, but a missing one gets its own message from parse_one.
AT_MOST_ONCE = {"advisory numbers": NUMBER, "printed dates": PRINTED_DATE, "summaries": PRINTED_UTC}


class ArchiveUnavailable(RuntimeError):
    """The archive didn't answer usably. Storms are then covered by GDELT news only."""


def _clean(text: str) -> str:
    # Texts stored by the first parser run past the end marker into the next bulletin's first line.
    text = text.partition("\x03")[0]
    return "\n".join(line.rstrip() for line in text.splitlines()).strip()


def _need(pattern: re.Pattern, text: str, what: str) -> re.Match:
    if not (m := pattern.search(text)):
        raise ValueError(f"no {what}")
    return m


def _count(pattern: re.Pattern, text: str) -> int:
    return sum(1 for _ in pattern.finditer(text))


def _holds_more(text: str) -> bool:
    """Part of a second bulletin is in here."""
    return "\x01" in text or any(_count(p, text) > 1 for p in (ONCE | AT_MOST_ONCE).values())


def _check_whole(text: str) -> None:
    """Exactly one bulletin, with nothing missing."""
    for what, p in ONCE.items():
        if (n := _count(p, text)) != 1:
            raise ValueError(f"{n} {what} between one pair of markers")
    if _holds_more(text):
        raise ValueError("part of a second bulletin between one pair of markers")


def _is_whole(text: str) -> bool:
    try:
        _check_whole(text)
    except ValueError:
        return False
    return True


def _printed_time(text: str) -> datetime:
    top, weekday, day = _need(PRINTED_DATE, text, "printed date").groups()
    summary, clock, half, hh, mm = _need(PRINTED_UTC, text, "printed UTC time").groups()
    if top != summary:
        raise ValueError(f"two different printed times: {top} and {summary}")
    local_day = datetime.strptime(day, "%b %d %Y")
    # A cheap check on a mistyped date. Both are local, so it is done before converting to UTC.
    if weekday != f"{local_day:%a}":
        raise ValueError(f"{day} is not a {weekday}")
    utc = local_day.replace(hour=int(hh), minute=int(mm), tzinfo=UTC)
    # Local evening in the Atlantic is already the next day in UTC (800 PM AST = 0000 UTC).
    local_hour = int(clock) // 100 % 12 if len(clock) > 2 else int(clock) % 12
    local_hour += 12 if half == "PM" else 0
    return utc + timedelta(days=1) if int(hh) < 12 <= local_hour else utc


def _sent_time(header: re.Match, printed: datetime) -> datetime:
    """The header has no month, so take the matching day nearest the printed time."""
    day, hh, mm = (int(x) for x in header.group(2, 3, 4))
    for shift in (0, -1, 1):
        d = printed + timedelta(days=shift)
        if d.day == day:
            sent = d.replace(hour=hh, minute=mm)
            if abs(sent - printed) <= MAX_GAP:
                return sent
    raise ValueError(f"sent time {day:02}{hh:02}{mm:02} doesn't fit printed time {printed}")


def parse_one(text: str) -> EvidenceRow:
    text = _clean(text)
    header = _need(HEADER, text, "header")
    pil = _need(PIL, text, "product id")[1]
    name, kind, number = _need(NUMBER, text, "advisory number").groups()
    storm = _need(STORM, text, "storm id")[1]
    printed = _printed_time(text)
    sent = _sent_time(header, printed)
    available_at = max(printed, sent + timedelta(minutes=1))
    ny_day = available_at.astimezone(NY).date()
    code = header[5]
    # Some corrections have no code and say so only in the title ("...Corrected"), which stands
    # above the printed date.
    title_says = CORRECTED.search(text[: PRINTED_DATE.search(text).start()])
    # Lines like "...HURRICANE WATCH ISSUED FOR THE UPPER TEXAS COAST..." above the summary.
    top = text[: text.index("SUMMARY OF")]
    headlines = [" ".join(h.split()) for h in re.findall(r"(?s)\.\.\.(.+?)\.\.\.(?=\s|$)", top)]
    wind = WIND.search(text)
    title = f"{name.strip()} {kind} {number}" + (f": {headlines[0]}" if headlines else "")
    return EvidenceRow(
        evidence_id=f"nhc:{storm}:{number}:{sent:%Y%m%dT%H%MZ}" + (f":{code}" if code else ""),
        source="nhc",
        series_id=storm,
        period_start=ny_day,
        period_end=ny_day,
        value=float(wind[1]) if wind else None,
        unit="mph" if wind else None,
        available_at=available_at,
        available_at_basis="nhc_issue_time",
        title=title,
        url=PAGE.format(pil=pil, sent=sent),
        payload={
            "advisory": number,
            "office": header[1],
            "printed_time": printed.isoformat(),
            "sent_time": sent.isoformat(),
            "correction": code or ("Corrected" if title_says else None),
            "headlines": headlines,
            "text": text,
        },
    )


@dataclass(frozen=True)
class _Block:
    """One bulletin's text, and either the row read from it or why that failed."""

    text: str
    row: EvidenceRow | None = None
    error: str | None = None
    stored_id: str | None = None  # set when the text comes from a row we stored
    # The earliest moment it can have become public. None = unreadable, so it could be any day.
    possible_from: datetime | None = None

    @property
    def evidence_id(self) -> str | None:
        return self.stored_id or (self.row.evidence_id if self.row else None)

    @cached_property
    def keys(self) -> list[str]:
        return SENT_KEY.findall(self.text)

    @cached_property
    def body(self) -> str:
        """What is compared: from the header on. Above it is only a sending counter, which differs
        between copies and which the first parser didn't store."""
        return self.text[m.start() :] if (m := SENT_KEY.search(self.text)) else self.text

    @cached_property
    def coded(self) -> bool:
        return bool((h := HEADER.search(self.text)) and h[5])


@dataclass(frozen=True)
class Refusal:
    reason: str
    block: _Block
    leaves_gap: bool = True  # False: a correction whose original is served, so nothing is missing
    needs_earlier: bool = False  # True: an earlier bulletin, maybe not fetched, would settle it

    @property
    def possible_from(self) -> datetime | None:
        return self.block.possible_from


def _raw_sent(text: str, fetched: tuple[datetime, datetime] | None) -> datetime | None:
    """When a refused bulletin was sent, if its header can still be placed on ONE day of the fetched
    range. With several headers in the block, the earliest. Without a header, the printed time: it
    was public no earlier than that. Something without a header behind this one doesn't
    make it earlier: the archive answers in order of time, give or take an hour or so. None when in
    doubt."""
    if not fetched:
        return None
    try:
        printed = _printed_time(text)
    except ValueError:
        printed = None
    keys = SENT_KEY.findall(text)
    if not keys and printed and not _holds_more(text):
        return printed if fetched[0] <= printed <= fetched[1] else None
    found = []
    for key in keys:
        day, hh, mm = (int(key[-6:][i : i + 2]) for i in (0, 2, 4))
        fits = []
        for i in range((fetched[1] - fetched[0]).days + 1):
            d = fetched[0] + timedelta(days=i)
            if d.day != day or hh > 23 or mm > 59:
                continue
            at = d.replace(hour=hh, minute=mm)
            near = printed is None or len(keys) > 1 or abs(at - printed) <= MAX_GAP
            if at <= fetched[1] and near:
                fits.append(at)
        if len(fits) != 1:
            return None
        found += fits
    return min(found, default=None)


def _read(text: str, fetched=None, stored_id: str | None = None) -> _Block:
    text = _clean(text)
    try:
        if text.startswith(CUT):
            raise ValueError("several headers between one pair of markers")
        _check_whole(text)
        row = parse_one(text)
        sent = datetime.fromisoformat(row.payload["sent_time"])
        # The archive searches by sent time. Outside the days we asked for, we misread it.
        if fetched and not stored_id and not fetched[0] <= sent <= fetched[1]:
            raise ValueError(f"sent time {sent:%Y-%m-%d %H:%MZ} is outside the days asked for")
        if stored_id and stored_id != row.evidence_id:  # stored under what an older rule read
            return _Block(text, None, f"now reads as {row.evidence_id}", stored_id, sent)
    except ValueError as e:
        return _Block(text, None, str(e), stored_id, _raw_sent(text, fetched))
    return _Block(text, row, None, stored_id, sent)


def _read_refused(text: str, possible_from: datetime) -> _Block:
    """A bulletin refused by an earlier load. It keeps its recorded time unless it can be read."""
    b = _read(text)
    # Recorded either at the moment it was sent or, if that was unclear, at the start of the day the
    # archive had it on. A text that says it is older than that is still in doubt.
    if b.row and timedelta(0) <= b.possible_from - possible_from < timedelta(days=1):
        return b
    return _Block(b.text, None, b.error or "sent time is outside the days asked for", None,
                  possible_from)  # fmt: skip


def _split(text: str) -> list[str]:
    """One piece per header, and one for a bulletin above the first header that lost its own. When
    an end marker is lost, two bulletins arrive as one block. Each is refused on its own, so that a
    new one can't disappear as part of an old one."""
    at = [m.start() for m in SENT_KEY.finditer(text)]
    above = text[: at[0]] if at else ""
    lost_header = "\x01" in above or any(p.search(above) for p in (ONCE | AT_MOST_ONCE).values())
    if len(at) < 2 and not lost_header:
        return [text]
    pieces = [text[i:j] for i, j in zip(at, [*at[1:], len(text)], strict=True)]
    pieces = [above] * lost_header + pieces
    # The next bulletin starts with a marker and a counter line, which don't belong to this one.
    return [f"{CUT}\n" + re.sub(r"\s*(\x01\s*)?(\d{3})?\s*$", "", p) for p in pieces]


def _read_all(blob: str, fetched=None) -> list[_Block]:
    found = [_read(t, fetched) for whole in BULLETIN.findall(blob) for t in _split(whole)]
    blocks = list({(b.body, b.error): b for b in found}.values())  # the same text twice is one
    rest = BULLETIN.sub("\n", blob)
    keys = SENT_KEY.findall(rest)
    blocks += [_Block(k, None, OUTSIDE, None, _raw_sent(k, fetched)) for k in keys]
    marks = rest.count("\x01") + rest.count("\x03")  # one alone: the rest of its bulletin is lost
    most = max(marks, *(_count(p, rest) for p in (ONCE | AT_MOST_ONCE).values()))
    blocks += [_Block("", None, OUTSIDE)] * (most - len(keys))  # those without a header
    return blocks


def _prefer_stored(
    blocks: list[_Block], stored: dict[str, str], fetched=None
) -> tuple[list[_Block], dict[str, str]]:
    """Use our stored texts where we have them, also for bulletins this download lacks.

    What we stored first is what counts, and an original that is missing from today's answer still
    vouches for its correction. Also returns evidence ID -> text for each bulletin the archive now
    words differently, or now has only as a damaged copy. Two different texts for one bulletin in
    the SAME answer is not that case: they stay in, and _judge refuses them.
    """
    fresh: dict[str, dict[str, str]] = defaultdict(dict)  # evidence ID -> body -> text
    for b in blocks:
        if b.row:
            fresh[b.row.evidence_id][b.body] = b.text
    ours = [_read(text, fetched, stored_id=i) for i, text in stored.items()]
    changed, damaged = {}, []
    for b in ours:
        if not b.row:
            continue
        copies = [o for o in blocks if b.keys[0] in o.keys]
        # Otherwise another bulletin may hide in there: _judge then puts it on record.
        one = len(copies) == 1 and (copies[0].error == OUTSIDE or _is_whole(copies[0].text))
        if one and not copies[0].row and not copies[0].coded:
            damaged += copies
            changed[b.stored_id] = copies[0].text
            continue
        texts = fresh.get(b.stored_id, {})
        if len(texts) == 1 and b.body not in texts:
            changed[b.stored_id] = next(iter(texts.values()))
    same = {(b.body, b.error) for b in ours}
    rest = [
        b
        for b in blocks
        if (b.body, b.error) not in same
        and b not in damaged
        and not (b.row and b.row.evidence_id in changed)
    ]
    return ours + rest, changed


def _judge(blocks: list[_Block]) -> tuple[list[EvidenceRow], list[Refusal]]:
    """Refuse what only shows up when bulletins are compared.

    A correction may carry the original's sent time although it went out later. Its own time is
    trusted only when the original (and for a second correction, the first) is here too, with an
    earlier one.
    """
    by_key, by_id, by_advisory = defaultdict(list), defaultdict(list), defaultdict(list)
    for b in blocks:
        for k in set(b.keys):
            by_key[k].append(b)
        if r := b.row:
            by_id[r.evidence_id].append(b)
            by_advisory[r.series_id, r.payload["advisory"]].append(r)

    def judge(b: _Block) -> Refusal | None:
        if b.error:
            return Refusal(b.error, b)
        r = b.row
        # Other texts sent at the same minute. The header has no month, so one we couldn't read
        # counts as well: a correction may exist exactly because the original was broken.
        rivals = [
            o
            for o in by_key[b.keys[0]]
            if o.body != b.body and (not o.row or o.possible_from == b.possible_from)
        ]
        # One mangled text next to an original we stored: a hole in the day, but no reason to doubt
        # the original. (A correction it would make doubtful: its original may be the broken one.)
        if b.stored_id and not b.coded and len({o.body for o in rivals}) == 1:
            rivals = [o for o in rivals if o.row or o.coded or _is_whole(o.text)]
        # In both cases one of them was really sent later, and the text doesn't say when.
        if b.coded and rivals:
            original = any(
                o.row and not o.coded and o.row.series_id == r.series_id
                and o.row.payload["advisory"] == r.payload["advisory"] for o in rivals
            )  # fmt: skip
            why = "correction reuses the original's sent time"
            return Refusal(why, b, leaves_gap=not original)
        if any(not o.coded for o in rivals):
            why = "another bulletin has the same sent time, and nothing says which came first"
            return Refusal(why, b)
        if code := r.payload["correction"]:
            sent_at = r.payload["sent_time"]  # ISO text in UTC, so it sorts by time
            before = {
                o.payload["correction"]
                for o in by_advisory[r.series_id, r.payload["advisory"]]
                if o.payload["sent_time"] < sent_at
            }
            needed = {None}
            if b.coded and code[2] != "A":
                needed.add(code[:2] + chr(ord(code[2]) - 1))
            if not needed <= before:
                why = "correction without the version before it, so its time can't be checked"
                return Refusal(why, b, needs_earlier=True)
        if any(o.body != b.body for o in by_id[r.evidence_id]):
            return Refusal("two different bulletins with the same sent time", b)
        return None

    rows, refused = [], []
    for b in blocks:
        if no := judge(b):
            name = b.evidence_id or " ".join(b.text.split())[:40]
            refused.append(replace(no, reason=f"{name}: {no.reason}"))
        else:
            rows.append(b.row)
    # A piece or misplaced copy of a bulletin that is also here whole and sound is not missing. One
    # that is a row we stored stays on the list: the row itself has to go (_load).
    sound = {b.body for b in blocks} - {r.block.body for r in refused if r.block.row}
    whole = {b.body for b in blocks if b.row and b.body in sound}
    return rows, [r for r in refused if r.block.stored_id or r.block.body not in whole]


def parse(blob: str, fetched=None) -> tuple[list[EvidenceRow], list[Refusal]]:
    """Returns (rows, refused). `fetched` = the first and last sent time that were asked for."""
    return _judge(_read_all(blob, fetched))


def fetch(start: date, end: date) -> str:
    try:
        blob = get_text(
            URL,
            {
                "pil": ",".join(PRODUCTS),
                "fmt": "text",
                "sdate": f"{start}T00:00Z",
                "edate": f"{end}T00:00Z",
                "limit": LIMIT,
                "order": "asc",
            },
        )
    except RuntimeError as e:
        raise ArchiveUnavailable(str(e)) from e
    if blob.count("\x01") >= LIMIT:
        raise ArchiveUnavailable(f"the answer was cut off at {LIMIT} bulletins; load less at once")
    # An error page must not be stored as "no storms that week".
    if not BULLETIN.search(blob) and "could not find" not in blob.lower():
        raise ArchiveUnavailable("the answer has neither bulletins nor the 'none found' message")
    return blob


def load(conn, start: date, end: date, *, now: datetime | None = None, fetcher=fetch):
    last = datetime(end.year, end.month, end.day, tzinfo=UTC)
    if (now or datetime.now(UTC)) < last + timedelta(days=1) + SETTLE:
        raise ValueError(f"{end} (UTC) isn't over yet; load it later")
    stats, refused = db.LoadStats(), []
    while start <= end:
        some, no = _load(conn, start, min(end, start + timedelta(days=MAX_DAYS - 1)), fetcher)
        stats, refused = stats + some, refused + no
        start += timedelta(days=MAX_DAYS)
    return stats, refused


def _load(conn, start: date, end: date, fetcher) -> tuple[db.LoadStats, list[Refusal]]:
    # One day extra on each side: a bulletin sent at 23:50 can carry the next day's time.
    since, until = start - timedelta(days=1), end + timedelta(days=2)
    fetched = tuple(_midnight(d) for d in (since, until))
    fresh = _read_all(fetcher(since, until), fetched)
    stored = db.stored_bulletins(conn, *fetched, [b.evidence_id for b in fresh if b.row])
    blocks, changed = _prefer_stored(fresh, {i: text for i, (text, _) in stored.items()}, fetched)
    earlier = [_read_refused(*r) for r in db.refused_bulletins(conn, *fetched)]
    blocks, unsettled = _hold_back(blocks, earlier, {b.body for b in fresh}, fetcher)
    rows, refused = _judge(blocks + earlier)

    def loaded(*days: date | None) -> bool:
        return any(d and start <= d <= end for d in days)

    def stored_day(evidence_id: str | None) -> date | None:
        return stored[evidence_id][1].date() if evidence_id in stored else None

    # A stored row whose time is now a later one moves at once, even if only its old day is loaded.
    mine = {
        r.evidence_id: r for r in rows if loaded(r.available_at.date(), stored_day(r.evidence_id))
    }
    served = {_Block(r.payload["text"]).body: r.evidence_id for r in mine.values()}
    undated = [r for r in refused if not r.possible_from]
    days_of = _days_by_text(undated, since, until, fetcher)
    all_days = [start + timedelta(days=i) for i in range((end - start).days + 1)]
    records, remove, acted_on = [], [], []
    for r in refused:
        b = r.block
        if b.stored_id and b.body in served:  # stored again under its right ID, so only move it
            remove.append(b.stored_id)
            new = mine[served[b.body]]
            late = max(new.available_at, stored[b.stored_id][1])  # a time never gets earlier
            mine[new.evidence_id] = new.model_copy(update={"available_at": late})
            continue
        if not r.possible_from:
            times = [_midnight(d) for d in days_of.get(b.text) or all_days]
        elif r.needs_earlier and not loaded(
            r.possible_from.date(), stored_day(b.stored_id), b.row.available_at.date()
        ):  # an edge day, fetched for comparison only: what it needs may lie beyond it
            continue
        else:  # On an edge day too: forgetting a conflict we saw would leave a doubted row served.
            times = [r.possible_from]
        # What is hidden in there was sent later, maybe past midnight. Not again for one that was
        # already on record, or the mark would move on a day with every load.
        if _holds_more(b.text) and b not in earlier:
            times += {_midnight(t.date() + timedelta(days=1)) for t in times} - {*times}
        acted_on.append(r)
        # Refusal and removal go together, also when one of them belongs to a neighbouring day.
        records += [(t, r.reason, b.text, r.leaves_gap) for t in times]
        remove += [b.stored_id] if b.stored_id else []
    stats = db.store_bulletins(
        conn,
        all_days,
        list(mine.values()),
        rule=LOAD_RULE,
        remove=remove,
        refused=records,
        accepted=[b.text for b in earlier if b.body in served and b.body not in unsettled],
        changed={e: text for e, text in changed.items() if loaded(stored_day(e))},
    )
    return stats, acted_on


def _hold_back(
    blocks: list[_Block], earlier: list[_Block], fresh: set[str], fetcher
) -> tuple[list[_Block], set[str]]:
    """A bulletin that was refused because the archive had it on a later day than its text says
    looks fine again in a wider load. It stays refused, unless the archive has it on its own day.
    Also returns the texts still in doubt although we serve them: an archive that doesn't have them
    at all today proves nothing, so then both the row and the refusal stay."""
    settled = {b.body for b in earlier if b.row}
    doubted = {b.body: b for b in earlier if b.body not in settled and _read(b.text).row}
    out, unsettled = [], set()
    for b in blocks:
        if b.row and b.stored_id and b.body in doubted and b.body not in fresh:
            unsettled.add(b.body)
        elif b.row and (doubt := doubted.get(b.body)):
            day = datetime.fromisoformat(b.row.payload["sent_time"]).date()
            if b.body not in {o.body for o in _read_all(fetcher(day, day + timedelta(days=1)))}:
                if not b.stored_id:  # `earlier` already stands for it
                    continue
                b = _Block(b.text, None, doubt.error, b.stored_id, doubt.possible_from)
        out.append(b)
    return out, unsettled


def _midnight(d: date) -> datetime:
    return datetime(d.year, d.month, d.day, tzinfo=UTC)


def _days_by_text(undated: list[Refusal], since: date, until: date, fetcher) -> dict[str, list]:
    """Bulletins we can't date: ask the archive day by day, to see on which one it has them. Marking
    the whole load instead would hint on a calm day at a storm that came later."""
    found = defaultdict(list)
    if not undated:
        return found
    wanted = {r.block.text for r in undated}
    for i in range((until - since).days):
        day = since + timedelta(days=i)
        for text in {b.text for b in _read_all(fetcher(day, day + timedelta(days=1)))} & wanted:
            found[text].append(day)
    return found
