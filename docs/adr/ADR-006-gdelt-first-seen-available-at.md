# ADR-006: GDELT first-seen time as `available_at`

- **Status:** Accepted
- **Date:** 2026-12-30
- **Phase:** 2

## Context
We need to know when the public could first see an article. A site can rewrite a page and keep its
old time. Trusting that time could associate news with a price that hadn't priced it in yet.

## Options considered
1. **The page's own time:** closest to the real time when it's right, but fewer than half of the
   articles have one, and some clocks are wrong.
2. **GDELT's time minus the usual delay:** loses less news, but there is a chance to mess it up at
   the end of the day, when late news could slip in before the cutoff.
3. **GDELT's first-seen time, left alone:** safe, but some news lands on the next day.

## Decision
Option 3. Leave it alone, because letting in news the market hadn't priced yet is worse than missing
some.

## Consequences
- **Easier:** one rule for every article, with no need to trust a website's clock.
- **Harder:** news from the last half hour mostly counts for the next day.
- **Risk:** some late news is missed on its own day. I accept it because news at the end of the day
  also has ripple effects the next day.

## Revisit when
- We get a paid news feed with exact publishing times.
- Memos keep failing to explain big moves because the news broke late in the day.
