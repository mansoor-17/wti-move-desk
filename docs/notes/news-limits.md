# How the news limits were chosen

- **Date:** 2026-12-23 · **Phase:** 2 · **Input for:** ADR-005 · Settings: `config/news.yaml`
- **Data used:** the five dev days only (30 Jul, 1, 4, 6, 13 Aug 2025), 4,006 different headlines.

## Similarity limit: 0.90

For each headline, the closest earlier one within 48 hours was found, and pairs were read by hand:
are they the same report?

| Similarity | Wrong pairs, model alone | Wrong pairs, with the "never merge" rules |
|---|---|---|
| 0.80-0.825 | about 19 of 40 | not re-read |
| 0.825-0.85 | about 13 of 40 | not re-read |
| 0.85-0.875 | about 10 of 40 | about 5 of 40 |
| 0.875-0.90 | about 6 of 40 | about 4 of 40 |
| **0.90-0.925** | not read | **1 or 2 of 40** |
| above 0.925 | not read | 0 of 40 |

The two mistakes are not equally bad. Splitting one report in two shows a duplicate line. Merging
two events can hide a cause. So the limit sits where wrong merges become rare.

## Why the model alone is not enough

It scores these as nearly the same. Each now has a rule that keeps them apart:

| Pair (invented examples of real cases) | Rule |
|---|---|
| "Oil prices rise 2%..." / "Oil prices fall 2%..." (0.92) | Opposite directions |
| "...up 3.0 million barrels" / "...up 4.1 million barrels" | Different numbers |
| "Leader threatens tariffs" / "Leader imposes tariffs" | Threat against act. Merged, the act would inherit the threat's date and look old |
| "New sanctions" / "Oil rises on new sanctions" | Event against market reaction |

## Joining a story from before the window: 0.95

On 6 Aug, a report that tariffs had been raised to 50% was absorbed into an earlier story about the
threat. That made it background instead of a candidate. Now an article joins a story from before the
window only if the wording is almost identical. Otherwise it is a candidate, with low novelty and
the earlier story named.

## Known weaknesses

- **Novelty can be low for the day's biggest news.** The 6 Aug tariff on India scores 0.09, because a
  different 25% tariff on India was announced a week earlier. Novelty must stay a hint. It must
  never remove a story.
- **One event is often several stories.** The same tariff appears as "additional 25%", "to 50%" and
  others. The news desk has to read them together.
- **Copy counts measure reprints, not importance.** The EIA crude report on 13 Aug appears as many
  small stories and ranks low. The inventories desk gets it from EIA directly.
- **One reader, small samples.** The pairs were judged once, by the coding assistant, not by the
  owner. The rules were written after reading some of these pairs, so expect slightly worse results
  on other days.
- **The filter is broad.** Words like "tariff" with a GDELT oil theme keep geopolitics in, and some
  noise (a yacht auction, locusts). It keeps 134 to 2,916 articles a day in July-August 2025.
