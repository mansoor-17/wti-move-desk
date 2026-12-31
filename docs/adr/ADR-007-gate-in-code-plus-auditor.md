# ADR-007: Gate in code + auditor (defence in depth)

- **Status:** Accepted
- **Date:** 2027-01-01
- **Phase:** 3 (gate), 5 (auditor)

## Context
Agents must only see what was public before the cutoff. One forgotten filter is enough to break that:
someone adds a new tool, leaves out the cutoff, and the future gets in without any error.

Being public is also not enough. "Oil falls 4%" can be published before the cutoff, but it describes
the move. It didn't cause it.

So there are two questions: **was it public?** and **does it explain the move?**

## Options considered
1. **Tell the model in the prompt not to look ahead:** free, but it's a request, not a rule.
2. **One filter in each query:** simple, but everyone has to remember it every time.
3. **Several checks in code, then an auditor:** one mistake alone can't leak, but there is more to build,
   and the rule lives in several places.

## Decision
Option 3. Code answers the first question, because it's a fact: a time is before the cutoff or it isn't.
An auditor answers the second, because it needs judgment.

- **The gate (built in Phase 3)** checks every row three times: the query filters it, Postgres hides it
  from the gateway's login, and the gateway checks it again before answering. No setting can loosen it.
- **The auditor (Phase 5, not built yet)** looks at each claim that passed. Code checks run first, then
  a model judges the rest.

## Consequences
- **Easier:** a new tool that forgets the filter still can't leak, because Postgres hides the rows. If no
  cutoff is set, it returns nothing. We tested each check with the others switched off.
- **Harder:** the rule is in three places, and they have to stay the same.
- **Risks we accept:**
  - The gate trusts the timestamp. If that is wrong, all three checks pass (ADR-004).
  - The gateway tells Postgres the cutoff. Whoever can run their own SQL there can change it. So the
    agents get six narrow tools, and none of them accepts SQL.
  - Until Phase 5, nothing checks whether public news really explains the move.

## Revisit when
- Someone wants a tool that runs free queries.
- Other apps start using the gateway.
- The auditor misses too many of the bad claims we plant to test it (Phase 6).
