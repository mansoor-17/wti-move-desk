# ADR-001: Portfolio-first, portable by default (Docker Compose)

- **Status:** Proposed
- **Date:** 2026-12-17
- **Phase:** 0

## Context
I wanted to learn how agentic systems work, so I built this project to learn while doing it.
I might deploy it to a server later, and anyone who clones the public repo should be able to run it.

## Options considered
1. **Install everything directly on the machine** (Python, Postgres 16, pgvector; run the main Python file).
   - Pro: lighter on the machine and no Docker to learn.
   - Con: every service has to be set up and started by hand.
2. **Hosted (managed) database** (a cloud provider runs Postgres; the code connects to it).
   - Pro: data persists, it stays available, and it scales as needed.
   - Con: it costs money, and the bill can get out of hand if you're not careful.
3. **Docker Compose** (each service in a container; one command starts everything).
   - Pro: the database and services start together, with the same versions everywhere.
   - Con: uses more system resources than running services directly.

## Decision
Docker Compose. It should run on other hardware the same way it runs on my laptop, and adding it now is simpler than containerizing a finished project later (migrating the database, setting up Docker after the fact).

## Consequences
- Nothing breaks if portability is never used; it's a cheap hedge, not a requirement. Containerizing now cost one compose file; adding it later would mean fixing hard-coded localhost paths, local-only Postgres/pgvector versions, and model names in code.
- CI and my laptop use the same Postgres image.
- Harder: Docker uses system resources, but on a lightweight Linux setup that cost is small.
- Risk accepted: an over-building habit — spending effort on "what ifs" instead of the core system.

## Revisit when
A containerization technology clearly superior to Docker comes along. Until then, this stands.
