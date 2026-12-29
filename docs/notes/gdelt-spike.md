# Spike: can GDELT's timestamp be our `available_at`?

- **Date:** 2026-12-22 · **Phase:** 2 (DESIGN.md §3, §9, §10.4) · **Input for:** ADR-006
- **Question:** is GDELT's time ever *earlier* than the moment the public could read the article? If so, the gate would let future news in.
- **Recommendation: GO, no correction needed.** One part of the go rule needs the owner's judgment (see "Against the rule").
- **Decision:** GO, no correction (owner, 2026-12-23)

## What the timestamp is

GDELT collects news in 15-minute batches. `DATE` is the batch's time, shared by every article in it. The codebook doesn't say whether that marks the start or the end of the 15 minutes. A *start* label would be a leak: an article from 14:40 ET could be stamped 14:30 and pass the cutoff.

Everything below uses July-August 2025 (before the test window opens on 1 Sep 2025), plus totals only for 2026-03-04.

## 1. Five known headlines

Publisher times were read from the article pages, not from GDELT. All times UTC; the 14:30 ET cutoff is 18:30 UTC on these dates.

| Story | Outlet | Published | GDELT stamp | Delay |
|---|---|---|---|---|
| OPEC+ raises September output (Sun 3 Aug) | Euronews | 11:48 | 12:15 | 27 min |
| | AP via BNN Bloomberg | 18:58 | 23:00 | 4 h 02 |
| Extra US tariff on India over Russian oil (Wed 6 Aug) | AP via KSAT ¹ | 14:35 | 15:15 | 40 min |
| EIA crude build (Wed 13 Aug) | RTTNews | 14:43 | 16:00 | 1 h 17 |
| Fed holds rates, 14:00 ET (Wed 30 Jul) | Fortune | 18:11 | 19:00 | 49 min |
| | Fox Business | 18:00 | 22:00 | 4 h |
| Just after the cutoff: India's Russian oil imports (30 Jul, 14:34 ET) | Rediff | 18:34 | 19:30 | 56 min |
| Just after the cutoff: India-US oil dispute (6 Aug, 14:43 ET) | Yahoo | 18:43 | 19:15 | 32 min |

**5 of 5 stories are stamped after publication**, and both just-after-cutoff articles land on the next day, as they should.

¹ The page shows 9:35 AM with no timezone; read as San Antonio local time (CDT).

**Swapped:** FXEmpire (EIA) and MNI (after the cutoff) were the first choices, but those articles aren't in GDELT. The planned settlement story (Morningstar) is in GDELT, but its page blocks automated reading, so its time couldn't be confirmed.

## 2. News that could not exist before its release

The strongest test, because it doesn't trust any publisher's clock.

| Release | Headlines checked | Stamped before release | First stamp |
|---|---|---|---|
| Fed decision, 30 Jul 14:00 ET | 472 "Fed holds rates" titles | 1, a preview written on 28 Jul (not a leak) | **14:30 ET** |
| July jobs report, 1 Aug 08:30 ET | 97 titles quoting the 73,000 figure | **0** | 09:00 ET |
| US producer prices, 14 Aug 08:30 ET | 15 titles quoting 0.9% | 3, all about *Swiss* prices (not a leak) | 09:30 ET |
| EIA crude build, 13 Aug 10:30 ET | 4 titles quoting 3 million barrels | **0** | 11:15 ET |

A start label would put some of these in the batch labelled with the release time itself (14:00 or 08:30 ET). There are none. **The label is not a start label, so no 15-minute correction is needed.**

The last two have few headlines, so they only support the first two. (A first run reported almost no matches for them; that was a mistake in the search pattern, fixed on 2026-12-23.)

## 3. Thousands of articles against their own page times

Some articles carry the publisher's own timestamp. Oil-themed articles only:

| | 2025-08-13 | 2026-03-04 |
|---|---|---|
| Oil articles / with a publisher time | 8,505 / 3,565 | 25,045 / 11,572 |
| Look stamped early, all outlets | 215 (**6.0%**) | 525 (**4.5%**) |
| Look stamped early, without wrong-clock outlets ² | 18 of 3,251 (**0.55%**) | 83 of 10,906 (**0.76%**) |
| Median delay (90th percentile) | 85 min (4 h 38) | 78 min (4 h 28) |

² Dropped: outlets whose *typical* article looks early, and outlets with fewer than 5 timed articles that day.

**The early ones are wrong publisher clocks, not early stamps:**

- GDELT can't read a page before it exists. A page time hours after GDELT read it means the page time was converted wrongly.
- It is always the same few outlets. 94% of outlets in August and 97% in March had no early article at all.
- The error moves with daylight saving: finanznachrichten.de is off by 96 minutes in August and 36 in March; dostor.org by 157 and 95. That is a timezone mistake.
- One checked by hand: finanznachrichten.de prints "17:00" (German time, 15:00 UTC) on the EIA story. GDELT read it as 17:00 UTC, and stamped the article 15:15.
- Reuters, CNBC, BBC, Bloomberg, Fox News, Yahoo, NYT, Al Jazeera, Fortune and Benzinga: **0 early out of 9,209 articles** (all topics, both days).

## Against the rule agreed before the spike

| Rule | Result |
|---|---|
| All 5 headlines stamped at or after publication | Met |
| At most 1% of bulk articles stamped earlier, with those explained | **Met only after removing wrong-clock outlets** (0.55% and 0.76%). The raw figures are 6.0% and 4.5% |

Removing "outlets that look early" from a count of early articles is partly circular, so section 3 alone would not settle it. Section 2 does, because it needs no publisher clock.

## What it costs us

- **Lost recall, not a leak:** 10% (August) and 12% (March) of articles published before 14:30 ET were stamped after it, so they count for the next day.
- **News after about 14:00 ET mostly moves to the next day.** Only 11 "Fed holds rates" titles made the 14:30 batch, exactly on the cutoff (`<=` lets them in).
- **Coverage gaps:** no articles on either day from AP's own site, OGJ, MarketWatch, S&P Global, BOE Report or MNI. AP stories do arrive through local outlets.
- **June 2025 outage:** no data from 14 June to 2 July 2025. It is before the test window.

## What this means for the build

1. `available_at` = GDELT `DATE`, always. **Never use the page's own time**, even when it is earlier and looks more precise. Live pages keep their old time while the headline changes: a CNN page "published" 08:12 ET carried the Fed result (stamped 14:45 ET). Trusting 08:12 would claim the result was public almost six hours before it was. For news after 14:30 ET, that would be a leak.
2. Take the title from the GDELT row. Never re-read the page later; it may have been rewritten.
3. BigQuery's day slices match `DATE` exactly (UTC days, all 12 checked). A 14:30 ET window crosses UTC days, so filter on the slices to save cost **and** on `DATE` for the exact window.
4. Cost is small: about 0.6 GB per day for the columns we need, so 200 days is about 130 GB of the free 1,000 GB a month.

## Limits

Two days of bulk data and four release events, two of them with few headlines. Publisher times exist for about 42-46% of oil articles. Titles in section 2 are English only.

## Bytes scanned

47 queries, **14.6 GB billed**, largest 1.9 GB. The corrected checks and planning measurements on 2026-12-23 brought the total to 75 queries and 27.0 GB. Agreed limits: 50 GB per query, 200 GB total.

## Queries

Table: `gdelt-bq.gdeltv2.gkg_partitioned`. These are condensed from the 47 queries that were run (same filters, fewer columns). Shorthand:

```sql
STAMP = PARSE_TIMESTAMP('%Y%m%d%H%M%S', CAST(DATE AS STRING))
PUB   = SAFE.PARSE_TIMESTAMP('%Y%m%d%H%M%S', REGEXP_EXTRACT(Extras,
          r'<PAGE_PRECISEPUBTIMESTAMP>(\d{14})</PAGE_PRECISEPUBTIMESTAMP>'))
TITLE = REGEXP_EXTRACT(Extras, r'<PAGE_TITLE>(.*?)</PAGE_TITLE>')
OIL   = REGEXP_CONTAINS(V2Themes, r'ECON_OILPRICE|ENV_OIL')
DAY(x) = _PARTITIONTIME BETWEEN TIMESTAMP(x) AND TIMESTAMP(x)
```

```sql
-- 1. Headlines: find each article by a piece of its URL
SELECT STAMP, PUB, SourceCommonName, DocumentIdentifier FROM t
WHERE DAY(...) AND STRPOS(DocumentIdentifier, '<url fragment>') > 0 ORDER BY 1;

-- 2. Release test (Fed; the jobs test uses '2025-08-01 12:30' and r'73,000|73K')
SELECT COUNT(*), COUNTIF(STAMP < TIMESTAMP('2025-07-30 18:00:00')), MIN(STAMP) FROM t
WHERE DAY('2025-07-30') AND STRPOS(GKGRECORDID, '-T') = 0   -- English originals
  AND REGEXP_CONTAINS(TITLE, r'(?i)(fed|federal reserve).*(holds|leaves|keeps|kept|held|left).*(rate|steady|unchanged)')
  AND NOT REGEXP_CONTAINS(TITLE, r'(?i)(likely|expect|to hold|to keep|to leave|will|ahead|set to|forecast|preview|if |should|poised|seen|awaits?|why|before|may)');

-- 3. Bulk: lag in minutes; negative = looks stamped early. Midnight page times are placeholders.
WITH d AS (SELECT SourceCommonName o, OIL oil, STAMP s, PUB p, TIMESTAMP_DIFF(STAMP, PUB, SECOND)/60 lag
           FROM t WHERE DAY(...) AND PUB IS NOT NULL AND EXTRACT(TIME FROM PUB) != TIME '00:00:00'),
     m AS (SELECT o, COUNT(*) n, COUNTIF(lag < 0) e, APPROX_QUANTILES(lag, 2)[OFFSET(1)] med FROM d GROUP BY o)
SELECT COUNTIF(oil) timed, COUNTIF(oil AND lag < 0) early,
       COUNTIF(oil AND n >= 5 AND med >= 0) timed_good_clock,
       COUNTIF(oil AND n >= 5 AND med >= 0 AND lag < 0) early_good_clock
FROM d JOIN m USING (o);
-- delays: APPROX_QUANTILES(lag, 100) over oil rows. outlets never early: COUNTIF(e = 0) over m, n >= 5.
-- pushed past the cutoff: among rows with p on the stamp's ET date and p <= 14:30 ET, the share with s > 14:30 ET.
-- daylight-saving shift: med per outlet on the two days. named outlets: n and e from m.

-- 4. Slices vs DATE
SELECT _PARTITIONTIME, DIV(DATE, 1000000), COUNT(*), MIN(DATE), MAX(DATE) FROM t
WHERE _PARTITIONTIME BETWEEN ... GROUP BY 1, 2;
```
