# ADR-003: Settlement-to-settlement window

- **Status:** Accepted
- **Date:** 2026-12-21
- **Phase:** 1

## Context
Oil trades around the clock, so "today" needs a precise window.

## Options considered
1. **Calendar day** (midnight to midnight).
2. **Futures session** (18:00 to 17:00 ET).
3. **Settlement to settlement** (14:30 ET to 14:30 ET): matches the official daily price; the others don't.

## Decision
Settlement to settlement, because it matches the official price.

## Consequences
The clear 14:30 cutoff is easier; weekends and DST are harder.

## Revisit when
We get intraday data.
