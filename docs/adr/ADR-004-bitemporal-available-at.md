# ADR-004: Bitemporal evidence (available_at)

- **Status:** Accepted
- **Date:** 2026-12-21
- **Phase:** 1

## Context
Agents could use info that wasn't public yet.

## Options considered
1. **Store only the data's own date:** leaks.
2. **Stamp every row with available_at:** safe.

## Decision
Stamping available_at, because it prevents leaks.

## Consequences
Gate becomes one filter; calendars are harder; later-only rule.

## Revisit when
We find a leak.
