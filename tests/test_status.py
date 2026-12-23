"""`ingest status` on seeded synthetic rows: window, and BEFORE / IN / AFTER labelling."""

from datetime import date

import pytest

from ingest import calendar, db
from ingest.cli import status_report
from ingest.sources import eia, fred

pytestmark = pytest.mark.db


def test_status_labels_rows_relative_to_window(conn):
    obs = [{"date": d, "value": v} for d, v in
           [("2026-03-03", "70.0"), ("2026-03-04", "67.2"), ("2026-03-05", "68.0")]]  # fmt: skip
    db.insert_prices(conn, fred.parse("DCOILWTICO", {"observations": obs}))
    data = [
        {"period": "2026-02-20", "value": "1"},  # public Wed 2026-02-25: BEFORE
        {"period": "2026-02-27", "value": "2"},  # public Wed 2026-03-04 10:30: IN
        {"period": "2026-03-06", "value": "3"},  # public Wed 2026-03-11: AFTER
    ]
    db.insert_evidence(conn, eia.parse("WCESTUS1", data))
    # Only one of the three weeks has a stored calendar entry: the check must say so.
    db.upsert_calendar(conn, [calendar.entry("eia_wpsr", date(2026, 2, 27))])

    out = status_report(conn, date(2026, 3, 4))
    assert "previous WTI trading day from prices (2026-03-03)" in out
    assert "as_of = 2026-03-04 19:30Z" in out
    lines = {line.split()[1]: line for line in out.splitlines() if "WCESTUS1" in line}
    assert "2026-02-20" in lines["BEFORE"]
    assert "2026-02-27" in lines["IN"] and "2026-03-04 15:30Z" in lines["IN"]
    assert "2026-03-06" in lines["AFTER"]
    wti = [line for line in out.splitlines() if line.strip().startswith("DCOILWTICO")]
    assert any(" IN " in w and "2026-03-04" in w for w in wti)
    assert "2 rows with no stored calendar entry" in out
    db.restamp(conn)
    assert "calendar check: OK" in status_report(conn, date(2026, 3, 4))
