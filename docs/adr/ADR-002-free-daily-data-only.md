# ADR-002: Free daily data only (no intraday)

- **Status:** Accepted
- **Date:** 2026-12-21
- **Phase:** 1

## Context
We need intraday prices but none are free and legitimate.

## Options considered
1. **Paid vendor:** costs money.
2. **Yahoo:** isn't legitimate.
3. **FRED daily:** free, but can't show when in the day oil moved.

## Decision
FRED daily prices, because they're free and legitimate.

## Consequences
Without intraday prices we can't see when in the day oil moved, so the system has to approximate
the cause from the evidence and the fingerprint (which other prices moved with oil). With intraday
data we could have narrowed down which news or release moved the price.

## Revisit when
Once the project matures, add intraday capability (e.g. by maintaining our own data) if the gap
log shows intraday timing would have changed enough answers to justify the cost.
