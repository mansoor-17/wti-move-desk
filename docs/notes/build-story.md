# Build story: what we assumed, and what we found

- **Covers:** Phases 0 to 3 (17 to 31 December 2026). Each later phase adds a chapter.
- **Where the facts come from:** this repo only: the first version of the
  [design](https://github.com/mansoor-17/wti-move-desk/blob/50fea6f/DESIGN.md), the decision records, notes,
  code and commits. Struggles that never reached the repo are not here.
- **"We assumed"** means the first design or the first version of the code relied on it. Where neither says so,
  the story uses other words.

The app explains why the oil price moved on a given day, using only what was public before 14:30 New York
time, when the day's price is set. So most of this story is about one question: **when did the world really
know this?** It was harder to answer than we expected.

---

## Phase 0: Setup

**The goal:** an empty project where one command starts the database and one command runs the checks.

### GitHub couldn't open our repo
- **We assumed** the standard GitHub setup would just work.
- **We found** that every run failed before a single test started. Our repo uses a newer, longer kind of commit
  ID (SHA-256). GitHub's checkout step prepared a folder for the older kind and couldn't find our commit.
- **We changed** one setting. That came on 22 December, during Phase 1.
- Source: [commit 48c2de2](https://github.com/mansoor-17/wti-move-desk/commit/48c2de2)

**What we took away:** a check that has never passed isn't protecting anything yet.

---

## Phase 1: Data

**The goal:** load prices and official reports, and stamp each row with the moment it became public.

### Free prices don't say when oil moved
- **We knew from the start** that there is no free and legitimate source of minute-by-minute prices.
- **So we decided** to use daily prices, and to look at which other prices moved along with oil.
- **What it costs:** we can't see whether oil fell before or after a report came out.
- Source: [ADR-002](../adr/ADR-002-free-daily-data-only.md)

### "Tuesday's data comes out on Friday" wasn't always true
- **We assumed** the traders' positions report follows a simple rule: Tuesday's numbers come out on Friday, with
  small shifts for holidays.
- **We found** two exceptions. In the 2025 government shutdown, reports came out up to almost seven weeks late.
  And from 14 December 2026 the report comes out twice a week.
- **We changed** the rule into a calendar: the normal rule, plus a list of exceptions checked against the
  agency's notices. A date that no rule covers is refused, not guessed.
- **What it costs:** we checked the rules only from 2025 on. Older dates carry an "unverified" label.
- Source: [calendar.py](../../ingest/calendar.py), [the exceptions](../../config/calendars/cftc_cot.yaml)

### A typing mistake could do quiet damage
- **The first version** marked a row as less trusted when the calendar couldn't time it, and carried on.
- **We found** that a typo in the calendar file had the same effect: good rows would lose their trusted label, and
  nothing would stop.
- **We changed** it so that a broken file stops the run and nothing is saved.
- Source: [commit 9f12672](https://github.com/mansoor-17/wti-move-desk/commit/9f12672)

**What we took away:** the date in the data and the date it became public are two different things. Finding the
second one takes separate work for each source ([ADR-004](../adr/ADR-004-bitemporal-available-at.md)).

---

## Phase 2: News

**The goal:** collect the day's oil news, group the copies, and score how new each story is.

### We feared news times were too early. They were late.
- **Our biggest worry** was GDELT, the free news index. If its time was earlier than the real publishing time,
  tomorrow's news would leak into today. The design even listed changing the whole project as a way out.
- **We found** no sign of that. Some articles looked early, but the ones we could explain came from websites with
  wrong clocks. The best test used news that can't exist early: of 97 headlines quoting a jobs number, none was
  stamped before the number came out. The real problem was the opposite. Articles usually get
  their stamp about 80 minutes after they are published.
- **We decided** to use GDELT's time and not correct it.
- **What it costs:** 10 to 12% of the articles published before the cutoff on the two days we measured count for
  the next day instead.
- **Our own mistake on the way:** the first run found almost no headlines for two of the releases. The search
  pattern was wrong, not the data.
- Source: [the GDELT test](gdelt-spike.md), [ADR-006](../adr/ADR-006-gdelt-first-seen-available-at.md)

### A website's own clock can't be trusted
- **It looked** more exact to use the time printed on the article itself.
- **We found** that fewer than half of the oil articles have one, and some are hours off because of time zone mistakes. Live
  pages are worse: one kept its 08:12 time while its headline changed to a result announced at 14:00.
- **We decided** never to use the page's time. We don't even download it.
- Source: [the GDELT test](gdelt-spike.md)

### The hurricane centre doesn't let programs in
- **We assumed** we could read storm bulletins from the hurricane centre, and that each had one clear time.
- **We found** that its site blocks programs. Each bulletin also has two times, the one printed in it and the
  one when it was sent. One bulletin was sent 158 minutes after its printed time.
- **We changed** the source to a university archive that keeps the same official text, and we use the later of
  the two times.
- Source: [nhc.py](../../ingest/sources/nhc.py)

### To the model, "oil rises" and "oil falls" were nearly the same
- **We expected** a language model to recognise copies of the same story.
- **We found** that it compares wording, not facts. "Oil rises 2%" and "oil falls 2%" scored 0.92 out of 1. A
  threat of tariffs also looked like the tariffs themselves. That is dangerous, because the real event would
  then look like old news.
- **We changed** two things. We set a strict limit (0.90), and we added rules that keep opposite directions,
  different numbers, and threats and acts apart.
- **What it costs:** one event often appears as several stories. We prefer that to hiding a cause.
- Source: [how the limits were chosen](news-limits.md)

### The day's biggest news can score as "not new"
- **You would expect** important news to look new.
- **We found** that the tariff on India on 6 August 2025 scored only 0.09 for newness, because a different
  tariff on India had been announced a week earlier.
- **We decided** that the score is only a hint. It must never remove a story.
- Source: [how the limits were chosen](news-limits.md)

### One missing price makes old news look new
- **The danger:** a day's news starts at the previous stored price. If one price is missing, the period starts
  too early, and old news counts as today's.
- **We changed** it so that missing prices and reports are named, and the app refuses to build that day.
- Source: [missing.py](../../ingest/missing.py)

**What we took away:** "nothing happened" and "we never loaded it" look the same unless the app tells them apart.

---

## Phase 3: Price pattern and evidence gateway

**The goal:** describe how unusual the day's prices were, and build the only door through which agents reach the
data.

### Stocks close too late for us
- **We assumed** we could compare oil with the stock market and the "fear index" (VIX) on the same day. Our own
  example memo said "stocks were calm".
- **We found** that they close at 16:00 or later, after our 14:30 cutoff. Using them would mean looking ahead.
- **We changed** the price pattern to leave them out, and fixed the example. The `risk_off` flag now always says
  "unknown".
- **What it costs:** it is harder to spot days when the whole economy moved the oil price.
- Source: [DESIGN.md §2.3](../../DESIGN.md)

### On Christmas Eve, the price is set an hour early
- **We assumed** the price is always set at 14:30.
- **We found** that on 24 December it is set at 13:30. A 14:30 cutoff could let in an hour of later news.
- **We changed** it so that the app refuses 24 December in every year. It also refuses 31 December 2025, because
  we couldn't confirm the time.
- Source: [early_close.yaml](../../config/calendars/early_close.yaml)

### One future report really did get through
- **We assumed** that an official schedule tells us when a report came out.
- **We found** that the traders' report for 23 December 2025 was planned for the 29th, and we had stored that
  date. It came out on the 31st. A run for the 30th would have seen it too early. **No test failed.** The tests
  check that the app obeys the time, not that the time is true.
- **We changed** each load to compare our date with the day the agency's own system created the row.
- **What it costs:** some sources, such as news, have nothing to compare with.
- Source: [ADR-004](../adr/ADR-004-bitemporal-available-at.md), [cot.py](../../ingest/sources/cot.py)

### The Fed's decisions landed on the wrong day
- **We assumed** the interest rate data would show a decision on the day it was made.
- **We found** that it shows a new rate on the day it takes effect. The cut of 17 September 2025 looked like news
  of the 18th. Meetings that changed nothing left no trace, although "no change" can be news too.
- **We changed** it to store one row per meeting, at the time printed on the Fed's statement. The rate must match
  the data source, and the time must match the Fed's page. Otherwise nothing is stored.
- **What it costs:** someone has to add each new meeting by hand.
- Source: [fomc.py](../../ingest/sources/fomc.py), [ADR-004](../adr/ADR-004-bitemporal-available-at.md)

### Two storm bulletins could become one
- **We assumed** one bulletin can't run into the next, because the archive puts a marker around each.
- **We found** a way for that to go wrong. If text goes missing, marker included, parts of two bulletins can join,
  and the later one's news then gets the earlier one's time.
- **We changed** the loader to refuse a bulletin with missing or repeated parts, and to keep a record of it.
- **What we still can't see:** a gap that starts and ends inside the same section of two bulletins. The 559 real
  bulletins we checked show no sign of one.
- Source: [nhc.py](../../ingest/sources/nhc.py)

### The second lock has a limit
- **The idea:** the gateway hides later rows, and the database hides them again, in case a tool forgets.
- **We found** where this stops. The gateway itself tells the database which date to use. So the second lock
  catches mistakes, but not someone who takes over the gateway.
- **We kept** the lock and wrote the limit down. The agents get six narrow tools, and none has an argument for
  the cutoff.
- Source: [DESIGN.md §4.1](../../DESIGN.md), [the leak tests](../../tests/gate/test_leaks.py)

**What we took away:** a strong gate isn't enough. It is only as good as the times it checks.

---

## What kept repeating

1. **Plans are not facts.** Schedules, printed times and page times all turned out wrong at least once. When we
   aren't sure, we take the later time. We may miss a cause, but we don't cheat.
2. **Passing tests can miss a wrong fact.** The December report was found by comparing with an outside source.
3. **Quiet failures are the worst ones.** A typo, a missing price or a lost bulletin raised no alarm by itself.
   Now each one stops the work or gets reported.
4. **Every protection costs something.** Late news, stock prices and some days are lost on purpose.

## What we still assume

These haven't been proven yet:

- **The oil price we use is set at 14:30.** The source doesn't say what time of day it uses.
- **The twice-weekly report started on 14 December 2026.** We worked that out from the agency's schedule and data,
  not from an announcement.
- **The news limits work on other days.** They come from five days, and the coding assistant judged the pairs
  once.
- **Weekly oil numbers are almost never corrected.** The source gives today's value, which may differ from the
  first one published.
- **The price pattern points to the right kind of cause.** Phase 4 is the first time agents will use it.
- **The AI models won't simply remember famous days.** The evals in Phase 6 have to show that.
- **The cost estimates are right.** Phase 4 gives the first real numbers.
