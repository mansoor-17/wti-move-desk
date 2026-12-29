"""Hurricane bulletins (NHC public advisories) from Iowa State's archive (DESIGN.md §3).

NHC's own site refuses programs. The Iowa Environmental Mesonet keeps the same official text.

Each bulletin has two times: the one printed in it ("500 PM EDT", 2100 UTC) and the one when it was
sent (in the header, day + UTC time). It is usually sent about 15 minutes before the printed time,
but some are reissued long after it: one 2025 bulletin went out 158 minutes later. available_at is
therefore the LATER of the two. A reissue is its own row and never replaces the original.
"""

from __future__ import annotations

import re
from collections import Counter
from datetime import UTC, date, datetime, timedelta

from ingest import db
from ingest.models import EvidenceRow
from ingest.sources._http import get_text
from ingest.sources.gdelt import SETTLE
from ingest.timeutil import NY

URL = "https://mesonet.agron.iastate.edu/cgi-bin/afos/retrieve.py"
PAGE = "https://mesonet.agron.iastate.edu/wx/afos/p.php?pil={pil}&e={sent:%Y%m%d%H%M}"
PRODUCTS = [f"TCPAT{i}" for i in range(1, 6)]  # Atlantic public advisories, one per active storm
LIMIT = 9999
# Raise this when the way bulletins are read changes. A reload then also removes stored rows that
# the new rule refuses.
LOAD_RULE = "r2"
MAX_GAP = timedelta(hours=12)  # sent vs printed; anything wider means we misread one of them

# Each bulletin sits between two control characters, so an odd one can't run into the next.
BULLETIN = re.compile(r"(?s)\x01(.*?)\x03")
HEADER = re.compile(r"(?m)^WT[A-Z]{2}\d{2} ([A-Z]{4}) (\d{2})(\d{2})(\d{2})(?: ([A-Z]{3}))?\s*$")
SENT_KEY = re.compile(r"(?m)^(WT[A-Z]{2}\d{2} [A-Z]{4} \d{6})\b")  # product, office, time
PIL = re.compile(r"(?m)^(TCPAT\d)\s*$")
NUMBER = re.compile(r"(?mi)^(.+?)\s+((?:Special |Intermediate )?Advisory) Number\s+(\w+)")
STORM = re.compile(r"\b(AL\d{6})\b")
PRINTED_DATE = re.compile(  # 500 PM EDT Fri Jul 04 2025
    r"(?m)^(\d{1,4} (?:AM|PM) [A-Z]{3,4}) \w{3} (\w{3} \d{2} \d{4})\s*$"
)
PRINTED_UTC = re.compile(r"SUMMARY OF ((\d{1,4}) (AM|PM) \w+)\.\.\.(\d{2})(\d{2}) UTC")
WIND = re.compile(r"MAXIMUM SUSTAINED WINDS\.\.\.(\d+) MPH")


class ArchiveUnavailable(RuntimeError):
    """The archive didn't answer usably. Storms are then covered by GDELT news only."""


def _need(pattern: re.Pattern, text: str, what: str) -> re.Match:
    if not (m := pattern.search(text)):
        raise ValueError(f"no {what}")
    return m


def _printed_time(text: str) -> datetime:
    top, day = _need(PRINTED_DATE, text, "printed date").groups()
    summary, clock, half, hh, mm = _need(PRINTED_UTC, text, "printed UTC time").groups()
    if top != summary:
        raise ValueError(f"two different printed times: {top} and {summary}")
    local_day = datetime.strptime(day, "%b %d %Y")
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
    header = _need(HEADER, text, "header")
    pil = _need(PIL, text, "product id")[1]
    name, kind, number = _need(NUMBER, text, "advisory number").groups()
    storm = _need(STORM, text, "storm id")[1]
    printed = _printed_time(text)
    sent = _sent_time(header, printed)
    available_at = max(printed, sent)
    ny_day = available_at.astimezone(NY).date()
    correction = header[5]
    # Lines like "...HURRICANE WATCH ISSUED FOR THE UPPER TEXAS COAST..." above the summary.
    top = text[: text.index("SUMMARY OF")]
    headlines = [" ".join(h.split()) for h in re.findall(r"(?s)\.\.\.(.+?)\.\.\.(?=\s|$)", top)]
    wind = WIND.search(text)
    title = f"{name.strip()} {kind} {number}" + (f": {headlines[0]}" if headlines else "")
    return EvidenceRow(
        evidence_id=f"nhc:{storm}:{number}:{sent:%Y%m%dT%H%MZ}"
        + (f":{correction}" if correction else ""),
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
            "correction": correction,
            "headlines": headlines,
            "text": "\n".join(line.rstrip() for line in text.splitlines()).strip(),
        },
    )


def parse(blob: str) -> tuple[list[EvidenceRow], list[str]]:
    """Returns (rows, refused): a bulletin whose time can't be read is refused, never guessed.

    A correction may carry the original's sent time although it went out later. Its own time is
    trusted only when the original (and for a second correction, the first) is here too, with an
    earlier one.
    """
    rows, refused = [], []
    texts = BULLETIN.findall(blob)
    # Counted over the whole answer: the original matters even if unreadable, or further down.
    sent = Counter(SENT_KEY.findall(blob))
    for text in texts:
        try:
            if (n := len(PIL.findall(text))) != 1:
                raise ValueError(f"{n} bulletins between one pair of markers")
            row = parse_one(text)
            if row.payload["correction"] and sent[SENT_KEY.search(text)[1]] > 1:
                # Really sent later than that, and the text doesn't say when.
                raise ValueError("correction reuses the original's sent time")
        except ValueError as e:
            refused.append(f"{' '.join(text.split())[:40]}: {e}")
            continue
        rows.append(row)

    def key(r: EvidenceRow) -> tuple[str, str]:
        return r.series_id, r.payload["advisory"]

    def body(r: EvidenceRow) -> str:
        return r.payload["text"].partition("\n")[2]  # the first line is only a sending counter

    def reason(r: EvidenceRow) -> str | None:
        sent_at = r.payload["sent_time"]  # ISO text in UTC, so it sorts by time
        if code := r.payload["correction"]:
            before = {
                o.payload["correction"]
                for o in rows
                if key(o) == key(r) and o.payload["sent_time"] < sent_at
            }
            needed = {None} if code[2] == "A" else {None, code[:2] + chr(ord(code[2]) - 1)}
            if not needed <= before:
                return "correction without the version before it, so its time can't be checked"
        if any(o.evidence_id == r.evidence_id and body(o) != body(r) for o in rows):
            return "two different bulletins with the same sent time"
        return None

    why = [(r, reason(r)) for r in rows]
    refused += [f"{r.evidence_id}: {no}" for r, no in why if no]
    rows = [r for r, no in why if not no]
    if outside := len(PIL.findall(blob)) - sum(len(PIL.findall(t)) for t in texts):
        refused.append(f"{outside} bulletins outside the start and end markers")
    return rows, refused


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
    # One day extra on each side: a bulletin sent at 23:50 can carry the next day's time.
    rows, refused = parse(fetcher(start - timedelta(days=1), end + timedelta(days=2)))
    total = db.LoadStats()
    for i in range((end - start).days + 1):
        day = start + timedelta(days=i)
        mine = [r for r in rows if r.available_at.date() == day]
        # A stored row that the rule now places LATER must go: until its new day is loaded, it would
        # be visible too early. One placed EARLIER stays, at its later stored time.
        keep = [r.evidence_id for r in rows if r.available_at.date() <= day]
        total += db.replace_news_day(conn, "nhc", day, mine, filter_version=LOAD_RULE, keep=keep)
    return total, refused
