# ADR-004: Bitemporal evidence (available_at)

- **Status:** Accepted
- **Date:** 2026-12-21, updated 2026-12-31 after we found a leak
- **Phase:** 1, updated in 3

## Context
Agents could use info that wasn't public yet. A report has two times: the period it describes and
the moment it came out. Inventories for the week ending Friday only come out the next Wednesday.

Every check in the app trusts the second time. If it is wrong, the checks all pass and the future
still gets in.

## Options considered
1. **Store only the data's own date:** simple, but it leaks. Friday's inventories would look public
   on Friday.
2. **Stamp every row with available_at, and trust the published schedule:** one simple filter, but
   schedules change. This is what we did first, and it leaked once.
3. **Stamp every row, and make the time earn that trust:** more work for each source, but a wrong
   time gets noticed.

## Decision
Option 3. We can't build the app without trusting this timestamp, so this is where the checks go:

- Every row has `available_at` and a label that says how we know it. A row without them is refused.
- If we aren't sure, we take the later time. A stored time only ever moves later.
- Where the source gives us something to compare with, we compare. If the two disagree, the new row
  isn't stored, and an old one loses its trusted label.
- A release time nobody could confirm counts only after 90 days.

## What went wrong
- **A leak:** the traders' positions report for 23 December 2025 was planned for the 29th, and we
  stored that. It came out on the 31st. A run for 30 December would have seen it too early. No test
  failed, because the tests check that the gate obeys the time, not that the time is true. Now each
  load compares our date with the day the regulator created the row.
- **Not a leak, but the wrong day:** the Fed cut rates on 17 September 2025, and our source dated the
  new rate the 18th, when it took effect. We now store each decision at the time printed on the
  Fed's statement. The rate still has to match the source, or nothing is stored.

## Consequences
- **Easier:** the gate is one filter, the same for every source.
- **Harder:** every source needs its own rule for when things came out. After each Fed meeting
  someone has to add a line by hand.
- **Risk:** choosing the later time can hide a real cause. We accept it, because missing a cause is
  better than cheating. Some sources, such as news, have nothing to compare with.

## Revisit when
- We find another wrong time, above all in a source we can't compare with anything.
- We get a paid feed with exact release times.
