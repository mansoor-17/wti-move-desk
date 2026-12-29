# ADR-005: No RAG; embeddings for dedupe/novelty only

- **Status:** Accepted
- **Date:** 2026-12-30
- **Phase:** 2

## Context
News breaks at different times at different outlets. I wanted to not have duplicate news, so that I
could drive decisions better. We want to find which news or event made the oil price go up or down.
The scope is small.

## Options considered
1. **Give the agents all raw articles:** most articles convey the same story, so there is no point.
2. **RAG:** suits a chatbot on a service manual, where the goal is to find the most similar text.
   Here the agent would not have seen the India tariff news, because the vector search would all
   point to OPEC.
3. **Group the copies, then give the day's stories:** narrows down the articles the agent has to go
   through, but there are still a lot of stories.

## Decision
Option 3. We use embeddings only to group and to score novelty, and not to search, because with RAG
the agent would have a narrow window. The novelty of an event matters because once it wears away,
the market has figured it out and priced it in.

## Consequences
- **Easier:** the agent reads the story, not every article that conveys it.
- **Harder:** a lot of stories to read. If it's a busy day, it's a busy day.
- **Risk:** there might be wrong grouping. I accept it because I have enough protection based on
  words and time.

## Revisit when
- I add long documents. I would then consider RAG.
- I have intraday prices, which would narrow down the agents' work. It would be worth comparing
  providers' fees.
