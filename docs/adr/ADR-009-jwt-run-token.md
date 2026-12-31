# ADR-009: JWT run token carries `as_of`

- **Status:** Accepted
- **Date:** 2027-01-01
- **Phase:** 3

## Context
The gateway has to know the cutoff (`as_of`) of the day being explained. If the agent sends it, the
agent can ask for the wrong date, and there is a chance of prompt injection: a headline could tell it
to ask for a later one. Either way, it would see news from after the price was set.

## Options considered
1. **The agent sends the date as a tool argument:** simple, but it can be wrong, or changed by prompt
   injection.
2. **Our app sends it in a plain header:** the agent can't touch it, but any program that can reach the
   gateway can write any date. We need to know the claim came from a known entity.
3. **A token signed with one shared secret:** a good option when the same server issues and checks. When
   the two are separate, both need the secret, so the gateway could issue tokens too.
4. **A token signed with a private key and checked with a public one:** one key only issues, the other
   only verifies. But there are two keys to look after, and losing the private one means replacing both.

## Decision
Option 4, because it fits our architecture: the gateway and the agent code are separate, so each side
gets only the key it needs.

## Consequences
- **Easier:** the app signs the date once per run. The agents never see it or send it, and a new agent
  needs no extra code for the cutoff.
- **Harder:** two matching keys to create and store, and tokens that expire after 30 minutes.
- **Risks we accept:**
  - A stolen token works until it expires, but it only shows what that one run could see.
  - A signature proves who sent the date, not that the date is right. So the signing code takes only a
    day, and always sets the time to 14:30 New York.
  - For now the private key is on the same computer as the gateway, though the gateway isn't given it.

## Revisit when
- The gateway runs on another machine or is opened to other apps. The private key must then live
  somewhere the gateway's machine can't read.
- More than one program needs to sign tokens.
