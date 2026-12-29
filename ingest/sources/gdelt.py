"""GDELT article metadata from BigQuery (DESIGN.md §3; docs/notes/gdelt-spike.md).

available_at is GDELT's own batch stamp, always. The publisher's page time is not even fetched:
it is often in the wrong timezone, and live pages keep their old time while the headline changes.

The filtering runs on Google's side; only matching rows are downloaded. Every query is priced
first (a dry run is free), checked against config/budget.yaml, and logged with its bytes.
"""

from __future__ import annotations

import html
import os
from datetime import UTC, date, datetime, timedelta
from typing import Any

from ingest import config, db
from ingest.models import EvidenceRow
from ingest.news import filter as oil_filter
from ingest.timeutil import NY

TABLE = "`gdelt-bq.gdeltv2.gkg_partitioned`"
FULL_DAY = 96  # 15-minute batches in a day
SETTLE = timedelta(hours=2)  # wait this long after midnight UTC before calling a day complete

# _PARTITIONTIME picks one day's slice, so BigQuery reads (and counts) only that day. The spike
# confirmed that a slice holds exactly the articles stamped on that UTC day.
BATCHES_SQL = f"SELECT COUNT(DISTINCT DATE) AS batches FROM {TABLE} WHERE _PARTITIONTIME = @day"
ARTICLES_SQL = f"""
SELECT GKGRECORDID AS id, DATE AS stamp, SourceCommonName AS outlet, DocumentIdentifier AS url,
       title, V2Themes AS themes, V2Tone AS tone
FROM (SELECT *, REGEXP_EXTRACT(Extras, r'<PAGE_TITLE>(.*?)</PAGE_TITLE>') AS title
      FROM {TABLE} WHERE _PARTITIONTIME = @day)
WHERE STRPOS(GKGRECORDID, '-T') = 0  -- '-T' marks a machine-translated article
  AND (REGEXP_CONTAINS(title, @phrase)
       OR (REGEXP_CONTAINS(title, @word) AND REGEXP_CONTAINS(V2Themes, @theme)))
ORDER BY id
"""


class BudgetExceeded(RuntimeError):
    """The query would pass a cap in config/budget.yaml, so it was not run."""


def make_client():
    from google.cloud import bigquery  # optional install: uv sync --extra news

    db.load_dotenv()
    project = os.environ.get("GOOGLE_CLOUD_PROJECT", "").strip()
    if not project:
        raise RuntimeError("GOOGLE_CLOUD_PROJECT is not set in .env")
    return bigquery.Client(project=project)


def _job_config(params: dict[str, Any], **kw):
    from google.cloud import bigquery

    def param(k, v):
        kind = "TIMESTAMP" if isinstance(v, datetime) else "STRING"
        return bigquery.ScalarQueryParameter(k, kind, v)

    return bigquery.QueryJobConfig(
        query_parameters=[param(k, v) for k, v in params.items()], use_query_cache=False, **kw
    )


def run_query(conn, client, purpose: str, sql: str, params: dict, job_config=_job_config) -> list:
    """Price, check the caps, run, log. The log row is committed even when the query is refused."""
    caps = config.load("budget.yaml")["bigquery_gb"]
    per_query, per_month = (int(caps[k] * 1e9) for k in ("per_query", "per_month"))
    estimate = client.query(sql, job_config=job_config(params, dry_run=True)).total_bytes_processed
    used = db.bigquery_bytes_this_month(conn)

    problem = None
    if estimate > per_query:
        problem = f"needs {estimate / 1e9:.2f} GB, over the {caps['per_query']} GB cap per query"
    elif used + estimate > per_month:
        problem = (
            f"needs {estimate / 1e9:.2f} GB with {used / 1e9:.1f} GB already used this month,"
            f" over the {caps['per_month']} GB monthly cap"
        )
    if problem:
        db.log_bigquery(conn, purpose, "refused", estimate, 0, problem)
        raise BudgetExceeded(f"{purpose}: {problem}")

    job = None
    try:
        # BigQuery enforces the cap too, in case the estimate was wrong.
        job = client.query(sql, job_config=job_config(params, maximum_bytes_billed=per_query))
        rows = [dict(r.items()) for r in job.result()]
    except Exception as e:
        billed = getattr(job, "total_bytes_billed", None) or 0
        db.log_bigquery(conn, purpose, "failed", estimate, billed, type(e).__name__)
        raise
    db.log_bigquery(conn, purpose, "done", estimate, job.total_bytes_billed or 0)
    return rows


def _stamp(value: int) -> datetime:
    return datetime.strptime(str(value), "%Y%m%d%H%M%S").replace(tzinfo=UTC)


def parse(records: list[dict[str, Any]], utc_day: date) -> list[EvidenceRow]:
    rows = []
    for r in records:
        title = " ".join(html.unescape(r["title"]).split())
        themes = sorted({t.split(",")[0] for t in (r["themes"] or "").split(";") if t})
        why = oil_filter.matched_by(title, themes)
        if why is None:
            continue
        seen = _stamp(r["stamp"])
        if seen.date() != utc_day:
            raise ValueError(f"GDELT row {r['id']} is stamped {seen}, not on {utc_day}")
        ny_day = seen.astimezone(NY).date()
        rows.append(
            EvidenceRow(
                evidence_id=f"gdelt:{r['id']}",
                source="gdelt",
                series_id="gkg",
                period_start=ny_day,
                period_end=ny_day,
                value=None,
                available_at=seen,
                available_at_basis="gdelt_first_seen",
                title=title,
                url=r["url"],
                payload={
                    "outlet": r["outlet"],
                    "themes": themes,
                    "tone": float(r["tone"].split(",")[0]) if r["tone"] else None,
                    "matched_by": why,
                },
            )
        )
    return rows


def load_day(conn, client, utc_day: date, *, now: datetime | None = None, job_config=_job_config):
    """Load one complete UTC day. Rows and the "loaded" mark are committed together."""
    start = datetime(utc_day.year, utc_day.month, utc_day.day, tzinfo=UTC)
    if (now or datetime.now(UTC)) < start + timedelta(days=1) + SETTLE:
        raise ValueError(f"{utc_day} (UTC) isn't complete in GDELT yet; load it later")
    phrase, word, themes = oil_filter.patterns()
    batches = run_query(
        conn, client, f"gdelt batches {utc_day}", BATCHES_SQL, {"day": start}, job_config
    )[0]["batches"]
    records = run_query(
        conn, client, f"gdelt articles {utc_day}", ARTICLES_SQL,
        {"day": start, "phrase": phrase, "word": word,
         "theme": "(^|;)(" + "|".join(sorted(themes)) + "),"},
        job_config,
    )  # fmt: skip
    rows = parse(records, utc_day)
    stats = db.replace_news_day(
        conn, "gdelt", utc_day, rows, batches_seen=batches, filter_version=oil_filter.version()
    )
    return stats, batches
