# ADR-010: Fingerprint method

- **Status:** Accepted
- **Date:** 2027-01-01
- **Phase:** 3

## Context
We only have one price per day (ADR-002), so we can't see when in the day oil moved. Two events on the
same day could both contribute. But WTI tracks the US market more closely than Brent, the world price.
So if WTI falls much more than Brent, the cause is probably in the US. If both fall together, it is
probably a world event.

First we have to know if a move is big at all.

## Options considered
1. **Let the model judge the prices:** flexible, and it may get better as models improve. But it can get
   things wrong, and the same question can get a different answer each time.
2. **A fixed rule, such as "above 3% is big":** simple, but when the market is volatile, during major
   global events, 3% is nothing. It could just be the price settling after a threat has passed.
3. **Compare the move with the last 20 changes (z-score):** works in normal times and during a conflict,
   because it adapts. But just after a wild month, a big move can look normal.

## Decision
Option 3, because what counts as a big move depends on how volatile the market is.

z = the day's move ÷ the usual move (the standard deviation of the last 20 changes). Above 1 is
noticeable, above 2 is big. Code does this calculation. Models only use the result.

**Example:** on 5 March 2026, WTI rose 8.4%. Its usual move was about 2.4%, so z was about 3.6: big.
Brent rose 8.6%, so it looks like a world event, not a US one.

- The day itself doesn't count as "usual", or a big move would make itself look smaller.
- We chose the limits 1 and 2 before looking at any test day, and never tuned them.
- Every flag says yes, no or **unknown**. A missing price must not turn into "no".
- Stocks and the fear index (VIX) are left out. They close at 16:00 or later, after our 14:30 cutoff.
  Yesterday's close would be allowed, but it describes another day.

## Consequences
- **Easier:** the same day always gives the same answer, it costs nothing to run, and anyone can check it
  by hand.
- **Harder:** without stocks, it's harder to spot days when the whole economy moved the oil price. The
  `risk_off` flag is always unknown.
- **Risk:** it's a clue, not proof. A high z says the move is unusual, not what caused it. The prices are
  also taken at different times of day, so we trust the direction more than the exact size.

## Revisit when
- We get prices during the day.
- The evals show that the flags often point to the wrong kind of cause.
- Models get good enough that letting them judge the pattern beats our fixed flags in the evals.
