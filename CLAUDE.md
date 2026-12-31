# CLAUDE.md — WTI Move Desk

Multi-agent system that explains a day's WTI oil price move using only evidence that was public before the move. **DESIGN.md is the source of truth.** Read it before planning any work.

## How the owner works (read this first)
- The owner does **not** write code. You write all code and tests. The owner's goal is to **understand the design well enough to defend it in an architect interview.**
- **Always start in plan mode.** Propose a plan, wait for approval, then build.
- Explain at **design level** (problem, how it works, rejected alternative, failure it prevents), not line by line.
- Define any jargon briefly the first time you use it.
- If code would contradict DESIGN.md, or a decision isn't covered there, **stop and ask**. Don't improvise.
- Never write the owner's ADRs or interview answers for them. Ask questions; tighten wording only when asked.

## Hard rules (never break)
1. Every evidence row has `available_at` (UTC) and `available_at_basis`. Reject rows without them.
2. `as_of` comes **only** from the signed run token. Never accept it as a tool argument or from LLM output.
3. Gateway tools return only rows with `available_at <= as_of`. The gate is not configurable.
4. Macro values come from ALFRED **first releases**, never revised values.
5. Agents never touch the database directly; they use the MCP evidence gateway.
6. The writer only sees auditor-approved claims. Every memo sentence cites approved evidence IDs.
7. All LLM outputs are typed (Pydantic) and validated. Invalid → one retry → fallback.
8. Respect `config/budget.yaml` caps. Eval runs use the pinned `eval` model profile only.
9. Never tune prompts on test days. Only the 5-day dev set.
10. No raw data and no secrets in git. Keys live in `.env` (git-ignored).

## Definition of done (every change)
- Tests written and passing (`make check`).
- The phase's "done when" checks in DESIGN.md §10.4 pass (`/phase-check`).
- `pit-reviewer` subagent run on changes to `ingest/`, `gateway/`, `agents/`, `evals/`.
- If a design decision was made, tell the owner which ADR it belongs to.
- At the end of a phase: its chapter is added to `docs/notes/build-story.md` (DESIGN.md §10.2, step 9).

## Stack
Python 3.12 · uv · ruff · pytest · Pydantic · LangGraph (Postgres checkpointer) · Postgres 16 + pgvector · MCP gateway (Python, JWT run token) · LangChain chat models via `config/models.yaml` · sentence-transformers (local) · BigQuery (GDELT) · Langfuse Cloud · FastAPI · Next.js · Docker Compose · GitHub Actions.

## Commands
- `make up` / `make down` — start/stop containers (Postgres 16 + pgvector; needs `.env` from `.env.example`)
- `make check` — lint (`ruff check` + `ruff format --check`) + tests; no Docker needed; CI runs this
- `make test` — tests only
- `make gate` — leak tests (gate + canary); fails if Postgres is down; CI runs this as its own job
- `make gateway-setup` — once: makes run-token keys and the gateway's password, writes them to `.env`
- `make gateway-up` — start the evidence gateway on 127.0.0.1:8765
- `uv run fingerprint show --date <day>` — the day's price pattern
- `uv run ingest load news --start <day> --end <day>` — GDELT + hurricane bulletins (needs `uv sync --extra news`)
- `uv run ingest news --date <day>` — build and show that day's stories, as of 14:30 ET
- `make fmt` — auto-fix lint and format
- `uv sync` — install/refresh the environment from `uv.lock`

## Time and data conventions
- Store timestamps in UTC; convert from `America/New_York` with daylight saving handled.
- Day T's window: settlement(T−1) 14:30 ET → settlement(T) 14:30 ET. Monday's window spans the weekend.
- Prices for the fingerprint use market time, not FRED's posting time.

## Lessons
Add one line here every time the owner has to correct you, so it doesn't happen again.
-
