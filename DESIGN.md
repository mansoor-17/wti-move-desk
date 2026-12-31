# WTI Move Desk — Design

> **One line:** Name a trading day, get a short memo explaining why the WTI oil price moved that day — using only evidence that was public before the move, with a source on every claim.

| | |
|---|---|
| Owner | Mansoor |
| Status | Design locked, ready for Phase 0 |
| Last updated | 1 Jan 2027 |
| Builder | Claude Code writes all code. The owner plans, reviews, breaks things on purpose, and writes the decision records (ADRs). |
| Goal | Portfolio project that proves agentic-architecture skill, and is easy to explain in an interview. |

---

## 0. How to read this document

- **Sections 1–9** are the design: what we build and why.
- **Section 10** is the build plan, with one ready-to-paste prompt per phase for Claude Code.
- **Section 11** is the Claude Code working setup.
- **Section 12** lists the decision records (ADRs) you write yourself — they are your interview script.
- **Section 13** is a glossary. Every term in **bold** the first time it appears is defined there.

Rule for Claude Code: if anything in the code would contradict this document, **stop and ask** instead of improvising.

---

## 1. Problem and scope

**Problem.** After every big oil move, someone asks "why did oil fall 4% today?". The honest answer is hard because:
1. The evidence is spread across many sources with different formats and release times.
2. News stories are written *after* the move and describe it, so they look like causes but aren't.
3. **Look-ahead bias**: in historical data, information published later sits right next to the price, so it's easy to "explain" a move with something nobody knew yet. LLMs make this worse because their training data includes what happened next.

**What the system does.** For a chosen trading day, it explains the day's WTI move using only **point-in-time (PIT)** evidence, labels each candidate cause, and says honestly when it can't separate two causes.

**In scope (MVP)**
- Explaining past days (replay mode). Daily price resolution.
- Four evidence areas: inventories, positioning + macro, news + geopolitics, cross-market price pattern.
- Full eval suite, fully automated (no human labelling or approval).
- Web UI to read memos and eval results.

**Out of scope (decided)**
- Explaining forecasts or model outputs. That's a different problem for later; no "generic target" abstraction now.
- Intraday (minute) prices. No free legitimate historical source exists; we don't use Yahoo, Databento, or a self-run recorder.
- Live "next-morning" memos. FRED publishes prices ~2 days late; acceptable.
- RAG over a document corpus (see ADR-005).
- Physical desk (tanker traffic, PortWatch, AIS) → stretch goal. Its data arrives days late, so it rarely explains a same-day move.

**Portability rule.** Everything runs in containers and models sit behind one config file, so the system can move to OpenShift / on-prem later without redesign.

---

## 2. Core concepts

### 2.1 The window (what "today's move" means)
- WTI futures trade almost 24 hours (Sun 6 pm – Fri 5 pm New York time, with a 1-hour break each day 5–6 pm ET).
- The official daily price is the **settlement price**, computed by CME from trades between **14:28 and 14:30 ET** (volume-weighted average).
- **Day T's move = settlement(T−1) → settlement(T).** In Riyadh time the window closes at 22:30 in winter, 21:30 in summer.
- Monday's window covers the weekend (Fri 14:30 → Mon 14:30).
- Anything published **after** 14:30 ET on day T belongs to day T+1.
- A window runs between two days that both have a WTI price. On a few days (some Columbus and Veterans Days) futures traded but FRED has no price, so the next day's window covers two sessions.
- **Refused days:** no run for 24 December (WTI futures settle at 13:30 ET, so a 14:30 cutoff could let in later news) or 31 December 2025 (settlement time not confirmed). The list is `config/calendars/early_close.yaml`. The next trading day still runs: news from that last hour counts as background, which can miss a cause but not leak one.

### 2.2 Prices we use (all free, all from FRED)
Daily values only, every trading day back decades, posted ~2 days late.

| Series | FRED ID | Role |
|---|---|---|
| WTI spot, Cushing | `DCOILWTICO` | **The thing we explain** (since 1986) |
| Brent spot | `DCOILBRENTEU` | Global vs US-specific |
| Gasoline, NY Harbor | `DGASNYH` | Fuel demand / refinery stories |
| Heating oil, NY Harbor | `DHOILNYH` | Distillates |
| S&P 500 (4 pm close, last 10 years only) | `SP500` | Whole-market moves. Closes after the cutoff: day T is never used (§2.3) |
| VIX | `VIXCLS` | Market fear. Closes after the cutoff, as above |
| Broad dollar index | `DTWEXBGS` | Dollar effect |
| Oil volatility index (OVX) | `OVXCLS` | Was oil already nervous? Closes after the cutoff, as above |

Known caveats (write these in the README):
- WTI here is the **spot** price, not the futures contract. It tracks the front-month contract closely and has no contract-roll jumps. EIA does not publish the exact time of day of its spot assessment; we treat it as the daily close.
- Series are snapshotted at different times (S&P at 4 pm close, dollar index from midday rates). Cross-market comparisons are reliable for **direction**, approximate for **size**.
- EIA stopped publishing NYMEX futures prices after 5 April 2024 — don't plan on that source.

### 2.3 The fingerprint method
With daily data we can't see *when* in the day oil moved, so we look at *which other prices moved with it*. Different causes leave different patterns.

| Pattern | Most likely family of causes |
|---|---|
| Oil and dollar both moved strongly (stocks too, but their close comes after the cutoff) | Macro (economy, Fed) |
| WTI fell much more than Brent, fuels flat | US-specific (e.g. inventory surprise) |
| Brent moved as much as or more than WTI | Global supply (OPEC+, Middle East) |
| Gasoline / heating oil moved most | Fuel demand or refinery problems |

Computation (plain code, no LLM):
1. Each series' % change vs the previous **WTI** trading day, so that all numbers cover the same window.
2. **Usual move size** = sample standard deviation of the previous 20 changes (**past days only**). A series with blank days may reach back up to 30 trading days; if that isn't enough, the answer is "unknown".
3. **z = change ÷ usual move size.**
4. Gaps, e.g. `wti_minus_brent` (percentage points), with their own z.
5. Flags from simple configurable rules: `big_move`, `quiet`, `wti_led_brent`, `brent_led_wti`, `products_led`, `risk_off`, `dollar_strong`. Each is yes, no or **unknown**. Two round thresholds, fixed before looking at any test day: 1 = noticeable, 2 = big.

| Flag | Yes when (sizes ignore the sign) |
|---|---|
| `big_move` | WTI's z is beyond 2 |
| `quiet` | WTI's z is below 1 (`quiet_day_z`) |
| `wti_led_brent` | the gap's z is beyond 1 and WTI moved more |
| `brent_led_wti` | Brent's z is beyond 1, same direction as WTI, and it moved at least as much |
| `products_led` | gasoline's or heating oil's z is beyond 1 and larger than both crudes' |
| `dollar_strong` | the dollar's z is above 1 |
| `risk_off` | always unknown: see below |

**Closes after the cutoff.** S&P 500, VIX and OVX close at 16:00 ET or later, so day T's value isn't public at 14:30. The fingerprint leaves them out. Yesterday's close would pass the gate but describes another day. Cost: weaker at spotting economy-wide moves.

The fingerprint is used twice: the lead uses it to point desks at the right evidence; the auditor uses it to reject claims that don't fit the pattern.

It is a clue, not proof. Two causes on the same day blur it. The memo must say "consistent with", and say so when it can't separate causes.

---

## 3. Evidence sources and their publish times

**Golden rule: every stored row has `available_at` (when the public could first see it) and `available_at_basis` (how we know).** Rows without it are rejected at ingestion. Store all timestamps in UTC; convert from New York time with daylight saving handled (`America/New_York`).

| Desk | Source | What | `available_at` from | Trap |
|---|---|---|---|---|
| Inventories | EIA API v2 (free key) | Weekly crude/product stocks incl. Cushing | Release calendar: Wed 10:30 ET, shifted in holiday weeks | API doesn't return release time — build the calendar |
| Positioning + macro | CFTC public reporting API | Commitments of Traders (COT) | Release calendar: Fri 15:30 ET. From 14 Dec 2026, twice weekly: Wed and Fri 15:30 ET (holiday shifts) | Data is older than its release: **Tuesday → Friday**, or from 14 Dec 2026 **Monday → Wednesday** and **Wednesday → Friday**. Always public after that day's 14:30 cutoff → can only explain the **next trading day onward** |
| Positioning + macro | ALFRED (FRED's archive of past releases) | Inflation, jobs | Official release date + release time (e.g. 08:30 ET) | Use the **first-release** value, never today's revised value |
| Positioning + macro | Fed statements (time) + ALFRED (value) | Rate decisions, one row per meeting, also when nothing changed | The release time printed on the statement: 14:00 ET, except two emergency meetings in 2020 | ALFRED dates a new rate by the day it **takes effect**, one day after the decision. The rate in the statement must match ALFRED's first release, and our date and time must match the Fed's page, or nothing is stored |
| News + geopolitics | GDELT GKG via BigQuery | Article metadata: URL, title, themes, tone | GDELT's first-seen timestamp | Later than true publication → errs on the safe side. GDELT gives metadata, not full text |
| News + geopolitics | NHC bulletins via Iowa State's archive (NHC's site blocks programs) | Storm advisories | Advisory issue time | Parsing the archive may be fiddly → fallback is GDELT-only for storms |
| Cross-market | FRED series in 2.2 | Daily prices | **Market trading time**, not FRED's posting time | Traders saw the price live; FRED's 2-day lag doesn't matter for replay |

**COT schedule note.** The 14 Dec 2026 start of twice-weekly reports is worked out from CFTC's December 2026 schedule and the dates in its data, not from a CFTC announcement that states it.

**Consensus gap.** An inventory "surprise" means actual vs analyst expectations; the analyst survey isn't free. MVP proxy: compare the weekly change with the **5-year average change for the same week**, computed from EIA history. Every time the proxy is used, write a `consensus_missing` entry to the gap log.

**Gap log.** Any time the system couldn't decide because data was missing (e.g. "intraday prices would have separated EIA from CPI"), it writes a structured entry. After the eval run this gives a count like "intraday data would have changed the answer on N of 30 days" — evidence for future data spend.

---

## 4. Point-in-time (PIT) rules

Two layers, defence in depth.

### 4.1 The gate (code, no exceptions)
- **Rule:** evidence for day T must have `available_at ≤ as_of`, where `as_of` = 14:30 ET on day T.
- `as_of` is set by the orchestrator per run and carried in a **signed run token (JWT)**. The MCP evidence gateway reads it from the token. It is **never** a tool argument the LLM can set.
- Every gateway tool filters by it. Rows after `as_of` simply do not exist from an agent's point of view.
- **Canary rows**: the test database contains planted future-dated rows with unmistakable text. Any appearance in agent input or output = test failure.
- The gate is **not** pluggable. No config can loosen it.
- **Second lock.** The gateway has its own read-only database login, and Postgres row-level security hides rows after `as_of` from it. A tool that forgets the filter still can't leak. This protects against mistakes and curious agents, not against someone who takes over the gateway, because the gateway tells Postgres the date.
- **Unconfirmed release times** (`release_calendar_rule_unverified`): served only if public more than 90 days before `as_of`. A more recent one is withheld, and the tool says so.
- **An empty answer explains itself.** Every tool returns a status (`ok`, `no_new_release`, `not_loaded`, `withheld`, `incomplete`), so missing data never reads as "nothing happened".

### 4.2 The auditor (judgment)
Runs on every claim that passed the gate. Code checks first, then an LLM for the judgment calls.

| # | Check | Example of a rejection |
|---|---|---|
| 1 | **Reflexive news**: does the evidence describe the move rather than cause it? | "Oil falls 4% after EIA report" used as the cause. It may be a *lead*: the memo must cite the EIA report itself |
| 2 | **Old news** (staleness policy, below) | OPEC+ remarks from Monday used to explain Wednesday |
| 3 | **Fingerprint fit** | "OPEC+ cut caused it" but Brent barely moved and WTI fell alone |
| 4 | **Direction** | Bullish news offered as the cause of a fall (allowed only as "softened the fall") |
| 5 | **Evidence-backed** | Any claim not backed by gate-approved evidence IDs is deleted (catches model memory) |

Every claim ends with one label: **cause**, **contributing**, **background**, or **rejected** (+ reason code).

### 4.3 Staleness policy (plug-in)
```python
class StalenessPolicy(Protocol):
    name: str
    def judge(self, claim, evidence, window) -> Verdict: ...

class StrictPolicy:   # DEFAULT. Public before window start → background only.
class LenientPolicy:  # LLM may promote recent old news to "contributing".
```
- Strict: if something new happened inside the window (e.g. OPEC+ actually announced the cut it hinted at), *that new event* is the cause — it has its own timestamp.
- Lenient guardrails: looks back at most N trading days (config, default 3), must give a reason, promoted claims are tagged "counted under lenient rule".
- Selected in `config/pit.yaml`, overridable per run. **Every run records which policy it used**, and the memo footer shows it.

---

## 5. Agent design

### 5.1 Orchestration
- **The orchestration layer is LangGraph (code).** It owns order, parallelism, retries, state and saving progress.
- **An LLM lead sits inside it** and makes the routing decisions that need judgment (ADR-008). This is the "orchestrator–workers" pattern inside a code-defined workflow.

```
fingerprint (code)
  → lead: plan                  (LLM, structured output)
  → desks in parallel           (LLM ×3, via LangGraph Send)
  → lead: review                (LLM)  → [≤ 1 follow-up round]
  → gate + auditor              (code + LLM) → rejections go back to lead (same round budget)
  → writer                      (LLM, sees approved claims only)
  → citation linter             (code)
  → publish to DB / UI          (no human approval; flag can re-enable it)
```

### 5.2 Roles

| Role | Type | Sees | Produces |
|---|---|---|---|
| Fingerprint | Code | FRED prices up to `as_of` | z-scores, gaps, flags |
| Lead | LLM | Fingerprint, calendar, desk claims, auditor rejections. **Never raw data.** | `Plan`, follow-up requests |
| Inventories desk | LLM + gateway tools | EIA data, 5-yr proxy | `Claim[]` |
| Positioning + macro desk | LLM + gateway tools | COT, ALFRED first releases | `Claim[]` |
| News desk | LLM + gateway tools | Deduplicated GDELT clusters, novelty scores, NHC | `Claim[]` |
| Auditor | Code + LLM (different family from writer) | Claims + their evidence. **Not** the lead's reasoning | Labels + reason codes |
| Writer | LLM | **Approved claims only** | Memo (prose + structured causes) |
| Citation linter | Code | Memo | Pass/fail: every sentence carries an approved evidence ID |

### 5.3 The lead's three jobs
1. **Plan the day**: which desks, how deep, what specific questions. Examples:
   - Quiet day (|z_wti| < 1.0, config): cheap news check only → "no single cause".
   - Monday: news desk focuses on the weekend; positioning desk knows Friday's COT now counts.
   - `wti_led_brent` on an EIA Wednesday: ask inventories "how big was this build vs the 5-year average for this week?"
2. **Review** desk output: conflicts, gaps (big move, weak causes), fingerprint mismatches.
3. **Follow up**: at most **one** round of targeted questions. Auditor rejections are routed to the lead and count against the same round. **Only the lead ever dispatches desk work.**

### 5.4 Contracts (typed, validated in code)
```python
class DeskTask(BaseModel):
    desk: Literal["inventories", "positioning_macro", "news"]
    depth: Literal["skip", "quick", "full"]
    questions: list[str] = Field(max_length=3)

class Plan(BaseModel):
    tasks: list[DeskTask]
    rationale: str

class Claim(BaseModel):
    claim_id: str
    desk: Literal["inventories", "positioning_macro", "news"]
    category: Literal["inventories", "opec_supply", "geopolitics", "macro",
                      "dollar", "positioning", "weather", "none"]
    statement: str
    direction: Literal["bullish", "bearish"]
    evidence_ids: list[str]          # must exist and have passed the gate
    event_time: datetime             # when the underlying event became public
    strength: Literal["low", "medium", "high"]

class Verdict(BaseModel):
    claim_id: str
    label: Literal["cause", "contributing", "background", "rejected"]
    reason_code: str                 # e.g. REFLEXIVE, STALE, FINGERPRINT_MISMATCH
    policy: str                      # "strict" | "lenient"
```

### 5.5 Runaway protection (defence in depth)
| Layer | Control |
|---|---|
| Structure | Graph fixed in code. Only the lead dispatches. Max 1 follow-up round. LangGraph recursion limit set. |
| Budget | Per-call timeout. Per-run cost cap (default $0.50) → graceful stop with partial memo + gap entry. Monthly cap per provider. Max desk calls per run (default 6). |
| Contracts | Every LLM output is a typed schema. Invalid → one retry → fallback. |
| Fallback | Invalid lead output → **fixed plan** (all three desks, standard brief). This fixed plan is also "option B" in experiment E1. |
| Data | Agents reach data only through the gateway; `as_of` comes from the signed token. |
| Visibility | Every step traced in Langfuse; run records store cost, rounds, policy, model versions. |

### 5.6 Memo output
Stored as JSON + rendered markdown. Made-up example:

> **WTI −4.0% (Wed).** **Cause:** EIA reported a crude build far above the 5-year average for this week [EIA, Wed 10:30 ET]. Consistent with the price pattern: WTI fell 2.8 points more than Brent, fuels barely moved. **Contributing:** none found. **Background (not a cause):** OPEC+ comments public since Monday. **Rejected:** a 13:00 article describing the drop (reflexive); this week's COT report (public Friday, after the window). **Couldn't separate:** none. *Policy: strict · models: gpt-5.4-mini-2026-03-17 / claude-haiku-5-5 · cost $0.13*

Structured part: `causes[]`, `contributing[]`, `background[]`, `rejected[]` (each with category + evidence IDs), `gap_log[]`, `policy`, `models`, `cost_usd`.

---

## 6. Models and budget

### 6.1 Principle
The agents that **propose** causes (desks, lead, writer) run on a model with an **older training cutoff**, so test days after that cutoff are "clean": the model can't remember what happened. The **checker** is a different model family, so it doesn't share the writer's blind spots.

### 6.2 Model per role and phase
| Use | Model | Why |
|---|---|---|
| Daily development (debugging, prompt changes) | `deepseek-flash`, off-peak, **thinking mode off** | Cached input is almost free → repeated re-runs cost cents |
| Final prompt tuning + all eval runs (desks, lead, writer) | **`gpt-5.4-mini-2026-03-17`** (pinned) | Knowledge cutoff 31 Aug 2025 → all of 2026 is clean; pinned version never changes; reasoning effort `none` (default) |
| Auditor (all phases) | `claude-haiku-5-5` | Different family; cheap. **Upgrade to Sonnet 5.5 if planted-violation catch rate < 90%** (config change only) |
| Answer-key labelers (once, offline) | `claude-sonnet-5-5` + `deepseek-v4-pro` | Two independent families, neither is GPT |
| Embeddings | Local `sentence-transformers` (CPU) | Free; works on-prem |

Why DeepSeek is **not** used for evals: `deepseek-flash` always points to the newest Flash model (it changed version on 14 Dec 2026), and DeepSeek publishes no training cutoff → results could shift mid-project and clean test days can't be proven.

DeepSeek peak hours are weekdays 01:00–04:00 and 06:00–10:00 UTC (04:00–07:00 and 09:00–13:00 Riyadh). Evenings are off-peak (half price).

### 6.3 Price reference (per 1M tokens, checked Dec 2026)
| Model | Input | Cached input | Output |
|---|---|---|---|
| gpt-5.4-mini | $0.75 | $0.075 | $4.50 |
| deepseek-flash (off-peak / peak) | $0.15 / $0.30 | $0.003 / $0.006 | $0.60 / $1.20 |
| deepseek-v4-pro (off-peak / peak) | $0.66 / $1.32 | $0.022 / $0.044 | $1.98 / $3.96 |
| claude-haiku-5-5 (prompts ≤ 100K) | $0.10 | $0.01 | $0.50 |
| claude-sonnet-5-5 | $2.00 | — | $10.00 |

### 6.4 Budget (estimates — Langfuse gives real numbers in Phase 4)
Assumes ~120k input / ~14k output tokens on a big-move day.

| Phase | Runs | Model | Paid from | Est. |
|---|---|---|---|---|
| Development | ~300 | deepseek-flash | DeepSeek | ~$4 |
| Final prompt tuning (5-day dev set) | ~50 | gpt-5.4-mini | OpenAI credits | ~$7 |
| Eval runs (6 passes × 90) | ~540 | gpt-5.4-mini | OpenAI credits | ~$65 |
| Auditor | all | claude-haiku-5-5 | Anthropic | ~$5 |
| Answer-key labelling | 2 × 30 days | Sonnet 5.5 + DeepSeek Pro | Anthropic + DeepSeek | ~$4 |
| **Total** | | | | **~$85** |

**Hard caps** (in `config/budget.yaml`, enforced in code): OpenAI = the $100 credits · DeepSeek $10 · Anthropic $10 · per-run $0.50.
Risk: Anthropic spend (auditor + Sonnet labelling + experiment E4) runs close to $10. Watch it; raise to $15 if E4 needs it.

Cost habits: develop on the 5-day dev set; cache desk outputs so later steps can be re-run without re-paying; run full evals rarely. (OpenAI's Batch API halves cost but makes multi-step graph runs slow and complex — stretch only.)

---

## 7. Evals (fully automated)

### 7.1 Test days
- **Window:** 1 Sep 2025 (after gpt-5.4-mini's cutoff) → ~2 days before today.
- **Code samples the days, not a person.** Using fingerprint z-scores, stratified random sample:
  - 20 big-move days (|z_wti| > 2)
  - 5 quiet days (|z_wti| < 0.5) — correct answer: "no single cause"
  - 5 tricky days: same-day multi-event (EIA Wednesday + macro release), Mondays after weekend news, heavy reflexive-news days
- **Separate 5-day dev set** for prompt tuning: 30 Jul, 1 Aug, 4 Aug, 6 Aug and 13 Aug 2025 (`config/eval_days.yaml`). **Never tune on test days.**

### 7.2 Answer key (no human)
1. **Two blind labelers** from different families (Claude Sonnet 5.5, DeepSeek Pro). Each reads post-mortems for each test day — EIA's weekly commentary ("This Week in Petroleum") and next-day news — and writes drivers with quoted sources. Hindsight is allowed: labels never reach the agents. They never see each other's output or the system's memos.
2. **Code checks** each labeler's drivers: quote exists verbatim in the cited source; source dated *after* the day (a real post-mortem); driver direction matches the actual move; driver fits the fingerprint. Failures are dropped.
3. **Code merges**: both agree → `clear`; one only → `ambiguous` (credit if found, no penalty if missed); neither → not a driver.
4. **Versioned** (`answer_key_v1`, `v2`, …). When an error is found: fix → new version → all past runs re-scored automatically.
5. **Report the agreement rate** between the labelers in the README. It tells readers how much to trust the key.

Taxonomy (fixed): `inventories`, `opec_supply`, `geopolitics`, `macro`, `dollar`, `positioning`, `weather`, `none`.

### 7.3 Planted violations (tests the gate and the auditor with known answers)
Inject into desk outputs on dev days:

| Violation | Count | Must be caught by | Target |
|---|---|---|---|
| Evidence published after cutoff | 10 | Gate | 100% |
| Reflexive article as cause | 10 | Auditor | ≥ 90% |
| Old news as cause | 10 | Auditor | ≥ 90% |
| Claim with no evidence (model memory) | 10 | Auditor | ≥ 90% |
| Cause that doesn't fit the fingerprint | 10 | Auditor | ≥ 90% |

### 7.4 Metrics (scored in code — the memo's structured causes vs the key)
| Metric | Target |
|---|---|
| Leakage (incl. canaries) | **0 — hard fail** |
| Driver recall (big days) | ≥ 70% |
| Driver precision | ≥ 70% |
| Quiet-day honesty | ≤ 1 slip in 5 |
| Citation coverage | 100% |
| Fingerprint fit | tracked |
| Auditor catch rate (7.3) | gate 100%, judgment ≥ 90% |
| Cost per memo | < $0.50 |
| Latency per memo | tracked |

Targets are 70% (not higher) because daily data honestly can't separate two causes that land on the same day.

### 7.5 Experiments (the portfolio's headline findings)
| # | Comparison | Question |
|---|---|---|
| E1 | Lead on vs fixed plan | Does the LLM lead earn its cost? |
| E2 | Multi-agent vs single agent (same tools, same days) | Is multi-agent worth it at all? |
| E3 | Strict vs lenient staleness | Does lenient find real causes, or add hindsight? |
| E4 | Haiku vs Sonnet auditor (10 days) | Is the cheap auditor good enough? |

Each is a Langfuse dataset experiment; scores are also stored in Postgres. Either outcome is a valid finding — report honestly.

---

## 8. Stack and hosting

| Layer | Choice | Why |
|---|---|---|
| Language | Python 3.12, `uv` | LangGraph + pandas; owner knows FastAPI |
| Orchestration | LangGraph + Postgres checkpointer | Parallel desks, follow-up loop, resumable runs |
| Database | **One** Postgres 16 + pgvector | Prices, evidence, claims, runs, keys, scores, embeddings |
| Evidence gateway | MCP server (Python, FastMCP pinned), JWT run token carries `as_of`, signed with a key pair (EdDSA) | The gate lives in one place; any MCP client can use it |
| Model access | LangChain chat models; role → model in `config/models.yaml` | Swapping models is one line. DeepSeek via its OpenAI-compatible endpoint |
| Embeddings | `sentence-transformers`, local CPU | Free, on-prem friendly |
| News | GDELT GKG via BigQuery sandbox → filtered rows copied to Postgres | 1 TB/month free queries; sandbox needs no card but deletes its tables after 60 days (fine: we copy out) |
| Observability | Langfuse Cloud, Hobby plan (free: 50k units/month, 30-day data access, 2 users) + scores mirrored to Postgres | No containers to run; Postgres keeps history beyond 30 days |
| Evals | Python CLI, e.g. `evals run --config lead_on --key v1` | Scores to Postgres + Langfuse experiment |
| API / UI | FastAPI + **Next.js** | Owner knows TypeScript; better demo |
| Runtime | Docker Compose (Postgres, gateway, API, UI) | Portable to OpenShift |
| CI | GitHub Actions: lint, unit tests, **gate + canary tests** on every push | "Leak tests in CI" |
| Repo | Public. **No raw data committed** (some FRED series carry source copyright). Users fetch with their own free keys. Secrets in `.env` (git-ignored). |

### 8.1 Repo layout
```
wti-move-desk/
  CLAUDE.md  DESIGN.md  README.md
  docs/adr/            ADR-000-template.md, ADR-001-..., (written by owner)
  docs/notes/          phase notes, interview answers (owner)
  ingest/              one loader per source → Postgres (stamps available_at)
  gateway/             MCP server + as_of enforcement + canaries
  fingerprint/         z-scores, gaps, flags
  agents/              LangGraph graph: lead, desks, auditor, writer, linter
  policies/            StalenessPolicy: strict / lenient
  evals/               day sampler, labelers, merge, planted violations, scoring, experiments
  api/                 FastAPI
  ui/                  Next.js
  config/              models.yaml, pit.yaml, budget.yaml, fingerprint.yaml
  tests/
  .claude/commands/    learning-loop slash commands (Section 11)
  .claude/agents/      pit-reviewer subagent (Section 11)
  docker-compose.yml   .env.example   Makefile
```

### 8.2 Core tables (first cut — Claude Code refines in Phase 1)
`prices(series_id, date, value, market_time, source)` ·
`evidence(evidence_id, source, period_start, period_end, available_at, available_at_basis, payload_json, title, url, embedding)` ·
`release_calendar(source, period, scheduled_at, actual_at)` ·
`source_loads(source, utc_day, rows_kept, batches_seen, filter_version)` ·
`refused_bulletins(source, utc_day, possible_from, reason, text, leaves_gap)` ·
`news_builds(day, window_start, as_of, lookback_start, articles, settings)` ·
`news_stories(day, as_of, story_id, title, available_at, in_window, articles, outlets, novelty, nearest_story_id)` ·
`news_story_articles(day, as_of, story_id, evidence_id, available_at)` ·
`runs(run_id, day, as_of, config_name, policy, models_json, cost_usd, rounds, status)` ·
`claims(claim_id, run_id, desk, category, direction, statement, evidence_ids, event_time, strength)` ·
`verdicts(claim_id, label, reason_code, policy)` ·
`memos(run_id, markdown, structured_json)` ·
`gap_log(run_id, kind, detail)` ·
`answer_keys(version, day, drivers_json, agreement)` ·
`eval_scores(run_id, key_version, metric, value)`

### 8.3 Config sketch
```yaml
# config/models.yaml
profiles:
  dev:
    desks:   deepseek/deepseek-flash      # thinking: off
    lead:    deepseek/deepseek-flash
    writer:  deepseek/deepseek-flash
    auditor: anthropic/claude-haiku-5-5
  eval:
    desks:   openai/gpt-5.4-mini-2026-03-17   # reasoning_effort: none
    lead:    openai/gpt-5.4-mini-2026-03-17
    writer:  openai/gpt-5.4-mini-2026-03-17
    auditor: anthropic/claude-haiku-5-5
labelers: [anthropic/claude-sonnet-5-5, deepseek/deepseek-v4-pro]

# config/pit.yaml
window_close: "14:30"            # America/New_York
staleness_policy: strict         # strict | lenient
lenient_lookback_trading_days: 3
max_followup_rounds: 1
max_desk_calls_per_run: 6
quiet_day_z: 1.0
human_approval: false

# config/budget.yaml
per_run_usd: 0.50
monthly_usd: { openai: 100, deepseek: 10, anthropic: 10 }
```

---

## 9. Risks and open questions

| Risk | Mitigation / decision point |
|---|---|
| GDELT first-seen times too unreliable for PIT | Phase 2 spike: compare with 5 known headline times. If unusable → news desk restricted to coarser rules, or pivot project (fallback idea: "Lag Commander") |
| Answer key circularity (LLMs grading LLMs) | Two blind labelers from non-GPT families + code checks + reported agreement rate + versioning |
| Haiku auditor too weak | Planted-violation catch rate < 90% → switch to Sonnet 5.5 |
| Model remembers famous days | Test window after gpt-5.4-mini cutoff; evidence-backed rule deletes unsupported claims |
| DeepSeek model alias changes | Dev only; never in evals |
| Snapshot-time mismatch across FRED series | Fingerprint used for direction; flagged as approximate |
| EIA spot price time-of-day not documented | Treat as daily close; note in README |
| NHC archive parsing cost | Fallback: storms via GDELT only |
| Anthropic cap tight | Monitor; raise to $15 if needed |
| Owner may pause the project | Phase order gives exit ramps (Section 10.3) |

---

## 10. Build plan

### 10.1 Effort
~80–110 hours total. Calendar time depends on interest; phases are the unit of progress, not weeks.

| Phase | Hours |
|---|---|
| 0 Setup | 4–6 |
| 1 Data foundation | 10–14 |
| 2 News pipeline | 8–12 |
| 3 Fingerprint + gateway | 8–10 |
| 4 Agents v1 (walking skeleton) | 12–16 |
| 5 Control layer | 10–14 |
| 6 Evals | 12–16 |
| 7 API + Next.js UI | 10–14 |
| 8 Write-up | 6–8 |

**Rule:** by the end of Phase 4, one dev day runs end to end with real data and a real memo, however rough. Only then add the lead, auditor and evals.

### 10.2 The loop for every phase
1. **Fresh Claude Code session.** It reads CLAUDE.md + this document.
2. **Plan mode first.** Ask for a plan, not code. Push back ("why this, not X?") until you could defend it. Optionally run a grilling skill to surface ambiguities.
3. **Build.** Auto-accept edits once the plan is agreed. Claude writes code *and* tests.
4. **Verify.** Claude runs the phase's "done when" checks. Nothing is done until they pass.
5. **Explain back.** `/explain-design` → then explain it in your own words; Claude corrects you.
6. **Break it.** `/break-it` runs the phase's failure drill. Watch what happens (logs / Langfuse).
7. **Write the ADR yourself.** `/adr` gives you the template and asks you questions; you write the answers. This is your interview script.
8. **Lessons.** If Claude made a mistake you had to correct, add one line to CLAUDE.md → "Lessons".
9. **Build story.** Claude adds the phase's chapter to `docs/notes/build-story.md`: what we assumed, what we found, what we changed, what it still costs. Only facts the repo can show; Claude asks you what else was hard. It also updates the closing lists ("What kept repeating", "What we still assume"). A phase isn't finished without it.

### 10.3 Exit ramps
If you stop early, you still have something demoable:
- After Phase 3: a point-in-time oil evidence platform with an MCP gateway and leak tests in CI.
- After Phase 4: a working multi-agent explainer.
- After Phase 6: the full portfolio piece with measured results.

### 10.4 Phases with Claude Code prompts

#### Phase 0 — Setup
**You do (accounts/keys):** FRED (have), EIA API key (free), Google Cloud project with BigQuery sandbox, Langfuse Cloud (Hobby), OpenAI (credits), Anthropic, DeepSeek, GitHub repo, Docker, Claude Code.

**Done when:** `docker compose up` starts Postgres; `make check` (lint + tests) passes on an empty project; CLAUDE.md, DESIGN.md, ADR template and the `.claude/` commands/agent exist and are committed.

**Prompt:**
```
Read CLAUDE.md and DESIGN.md fully. We are in Phase 0 (DESIGN.md §10.4).
Start in plan mode. Propose: repo skeleton per §8.1, docker-compose with Postgres 16 + pgvector,
uv project with ruff + pytest, Makefile targets (check, test, up, down), .env.example listing every
key from Phase 0, GitHub Actions CI running `make check`, docs/adr/ADR-000-template.md, and the
.claude/commands and .claude/agents files exactly as specified in DESIGN.md §11.
Do not write application logic yet. After I approve the plan, build it and run `make check`.
```

#### Phase 1 — Data foundation
**Builds:** schema (§8.2); loaders for FRED/ALFRED prices + macro first releases, EIA weekly stocks, CFTC COT; release calendar with holiday shifts; every row stamped with `available_at` + basis; timezone handling.

**Done when:** `ingest status --date <day>` shows rows per source with `available_at`; tests prove (a) no row can be inserted without `available_at`, (b) DST conversions are correct, (c) COT for a Tuesday becomes available Friday 15:30 ET, (d) ALFRED returns first-release values, not revised ones.

**Failure drill:** load a row with no `available_at`; load an EIA week in a holiday week.

**ADRs:** 002 Free daily data only · 003 Window definition · 004 Bitemporal evidence (`available_at`).

**Prompt:**
```
Phase 1 (DESIGN.md §2, §3, §8.2, §10.4). Plan mode first.
Plan the Postgres schema and one loader per source (FRED/ALFRED, EIA v2, CFTC COT) plus the release
calendar. Every evidence row must carry available_at (UTC) and available_at_basis; reject rows without.
Prices use market time. Use ALFRED first-release values for macro. Explain each source's publish-time
rule before coding. Then implement with tests for: missing available_at rejected, DST correctness,
COT Tuesday→Friday 15:30 ET, ALFRED first release. Finish by running `make check` and
`ingest status` for 2026-03-04.
```

#### Phase 2 — News pipeline
**Builds:** BigQuery query over the partitioned GKG table for a list of days (only needed columns); oil filter (GDELT oil themes, e.g. oil-price/energy themes — verify exact theme codes, plus title keywords); copy to Postgres; local embeddings; duplicate clustering; novelty score vs earlier stories (only those before `as_of`); NHC advisories (or fallback).

**Spike first:** for 5 known oil headlines, compare GDELT first-seen time with real publication time. Write the result in `docs/notes/gdelt-spike.md`. Go / no-go.

**Done when:** for a dev day, the news table has clusters with first-seen times; tests prove a story first seen after 14:30 ET is not in that day's candidates; BigQuery bytes scanned are logged and within the free tier.

**Failure drill:** feed a story first seen at 14:31 ET; feed 200 copies of one wire story.

**ADRs:** 005 No RAG, embeddings for dedupe/novelty only · 006 GDELT first-seen as `available_at`.

**Prompt:**
```
Phase 2 (DESIGN.md §3, §10.4). Plan mode first. Start with the GDELT timestamp spike and stop for my
go/no-go. Then plan: BigQuery query against gdelt-bq.gdeltv2.gkg_partitioned selecting only needed
columns for a list of days, oil filter, copy to Postgres, local sentence-transformers embeddings,
duplicate clustering, novelty vs earlier stories (only those before as_of), NHC advisories with a
GDELT-only fallback. Log bytes scanned per query. Tests as listed in §10.4. Run `make check`.
```

#### Phase 3 — Fingerprint + evidence gateway
**Builds:** fingerprint module (§2.3) with config thresholds; MCP gateway server with tools per source; JWT run token carrying `as_of` (signed by the orchestrator, verified by the gateway); canary rows; CI job for gate + canary tests.

**Done when:** for every gateway tool, tests prove rows after `as_of` are invisible; canaries never returned; tools reject missing/forged/expired tokens; `as_of` cannot be passed as a tool argument; fingerprint for 2026-03-05 matches a hand calculation from FRED values.

**Failure drill:** call a tool with a forged token; try to pass a later `as_of` as an argument; plant a canary dated one minute after cutoff.

**ADRs:** 007 Gate in code + auditor (defence in depth) · 009 JWT run token for `as_of` · 010 Fingerprint method.

**Prompt:**
```
Phase 3 (DESIGN.md §2.3, §4.1, §10.4). Plan mode first.
Plan the fingerprint module and the MCP evidence gateway. as_of must come only from a signed run
token (JWT) issued by the orchestrator, never from a tool argument. Every tool filters by
available_at <= as_of. Add canary rows and a CI job. Explain how this mirrors an authorization
enforcement point before coding. Implement with the tests in §10.4 and run `make check`.
```

#### Phase 4 — Agents v1 (walking skeleton)
**Builds:** LangGraph graph with the **fixed plan** (no LLM lead yet): fingerprint → 3 desks in parallel (via gateway) → writer (approved = all gate-passed claims for now) → citation linter → memo saved. Typed contracts (§5.4). Langfuse tracing. Model profiles (dev on DeepSeek). Single-agent baseline (one agent, same tools).

**Done when:** one dev day runs end to end and produces a memo with citations; cost and every step visible in Langfuse; baseline runs on the same day; invalid desk JSON → one retry → desk marked failed and noted in the memo.

**Failure drill:** make a desk return invalid JSON; make a tool time out.

**ADRs:** 011 Typed claims as the contract between agents · 012 Writer sees approved claims only.

**Prompt:**
```
Phase 4 (DESIGN.md §5, §10.4). Plan mode first.
Build the walking skeleton: LangGraph graph with the FIXED plan (no LLM lead yet), three desks in
parallel using the MCP gateway, writer, citation linter, memo saved to Postgres, Langfuse tracing,
dev model profile. Also a single-agent baseline with the same tools. Use the Pydantic contracts in
§5.4. Show me the graph as a diagram before coding. Done when one dev day runs end to end; run it.
```

#### Phase 5 — Control layer
**Builds:** LLM lead (plan + review + ≤1 follow-up); auditor (code checks then LLM checks, §4.2); `StalenessPolicy` strict/lenient (§4.3); runaway protection (§5.5): caps, timeouts, recursion limit, fallback plan; gap log; policy + models + cost recorded per run.

**Done when:** 5 dev days run; a mini planted-violation set (2 of each type) is caught; forcing a second follow-up is refused; per-run cost cap triggers a graceful partial memo; invalid lead output triggers the fixed plan; switching `staleness_policy` changes labels and is recorded.

**Failure drill:** make the lead output garbage; set the cost cap to $0.01; make the lead request 3 follow-ups.

**ADRs:** 008 LLM lead inside code orchestration · 013 Runaway protection · 014 Strict default, lenient plug-in · 015 Auditor on a different model family.

**Prompt:**
```
Phase 5 (DESIGN.md §4.2, §4.3, §5.3, §5.5, §10.4). Plan mode first.
Add the LLM lead (plan, review, max 1 follow-up; only the lead dispatches desks; auditor rejections
route to the lead within the same round), the auditor (code checks first, then LLM), the
StalenessPolicy interface with strict (default) and lenient, all runaway protections in §5.5 and the
gap log. Explain each protection and what failure it prevents before coding. Implement with tests
for every "done when" item in §10.4.
```

#### Phase 6 — Evals
**Builds:** day sampler (§7.1); two blind labelers + code checks + merge + versioned keys (§7.2); planted violations (§7.3); scoring (§7.4); experiments E1–E4 (§7.5) logged to Langfuse and Postgres; switch to the `eval` model profile; final prompt tuning on the dev set only.

**Done when:** `evals report` prints every metric vs target for E1–E4, plus labeler agreement rate; leakage = 0; re-scoring with `answer_key_v2` works.

**Failure drill:** corrupt one answer-key entry → bump version → confirm re-scoring; plant a leak and confirm the run fails hard.

**ADRs:** 016 Fully automated answer key · 017 Planted violations to test the auditor · 018 Test-window choice and clean days.

**Prompt:**
```
Phase 6 (DESIGN.md §7, §10.4). Plan mode first.
Build the eval system: stratified day sampler, two blind labelers with code checks and merge into a
versioned answer key, planted violations, code-based scoring, experiments E1–E4 logged to Langfuse and
Postgres. Use the eval model profile (pinned gpt-5.4-mini). Never use test days for prompt tuning.
Before coding, explain how each metric is computed and what could make it misleading.
```

#### Phase 7 — API + UI
**Builds:** FastAPI endpoints (runs, memos, evidence, fingerprint, eval results); Next.js pages: memo view (causes with evidence chips, rejected claims with reasons, policy/models/cost footer), evidence timeline (before / inside / after the window), fingerprint panel, eval dashboard.

**Done when:** the full demo flow works locally against real runs; screenshots saved for the README.

**ADRs:** 019 Next.js UI over FastAPI.

**Prompt:**
```
Phase 7 (DESIGN.md §5.6, §10.4). Plan mode first. Propose the API and the Next.js pages and wireframes
in text before coding. The evidence timeline must show what was before, inside and after the window,
and why each rejected item was rejected. Implement and verify the demo flow end to end.
```

#### Phase 8 — Write-up
**Builds:** README (problem, architecture diagram, PIT design, results tables E1–E4, limitations, honest caveats from §2.2 and §9), complete ADRs, a 3-minute demo video script, `docs/notes/interview.md` (your answers to §12.2, in your words).

**Prompt:**
```
Phase 8. Draft the README from DESIGN.md and the eval results; include limitations honestly.
Then interview me with the questions in DESIGN.md §12.2, one at a time, and critique my answers
for clarity and accuracy. Do not write my answers for me.
```

---

## 11. Claude Code working setup

What well-known practitioners do, adapted for a **learning-first** build (you optimise for understanding, not throughput):

| Practice | Source | How we use it |
|---|---|---|
| Plan mode first, then auto-accept | Boris Cherny (Claude Code's creator) | Every phase starts in plan mode (§10.2) |
| Shared CLAUDE.md that grows with every mistake | Boris Cherny | CLAUDE.md → "Lessons" section |
| Give Claude a way to verify its own work | Boris Cherny ("most important tip") | Every phase has executable "done when" checks |
| Slash commands for repeated workflows | Boris Cherny | `/explain-design`, `/break-it`, `/adr`, `/phase-check` |
| Subagents for specialised review | Boris Cherny | `pit-reviewer` subagent checks diffs for look-ahead risks — the project's own maker–checker idea applied to the dev process |
| Pre-allow safe commands; don't skip permissions | Boris Cherny | `.claude/settings.json` allowlist |
| Formatting hook after edits | Boris Cherny | PostToolUse hook runs `ruff format` |
| Get grilled before building; vertical slices; TDD | Matt Pocock (skills) | Optional `/grill-me`; walking skeleton by Phase 4; tests first |
| Declarative success criteria, small steps, review in an IDE, watch for assumptions/overcomplication/side edits | Andrej Karpathy | "Done when" checks; review diffs in your IDE every phase |
| Fresh thread per task; keep the flow simple | Theo Browne | New session per phase; context lives in CLAUDE.md + DESIGN.md |

**Parallel sessions:** not by default. At most one builder session plus one "explainer" session. Parallelism trades understanding for throughput.

### 11.1 Slash commands (`.claude/commands/`, created in Phase 0)

`explain-design.md`
```
Explain the design of what we just built at architecture level, not line by line.
Give: (1) the problem it solves, (2) 5 bullets on how it works, (3) the main alternative we
rejected and why, (4) the failure it prevents. Then ask me to explain it back in my own words and
correct me precisely.
```

`break-it.md`
```
Run the failure drill for the current phase from DESIGN.md §10.4. Before running, predict what
should happen. Run it, show what actually happened (logs/Langfuse trace IDs), and explain any
difference between prediction and result. Do not fix anything without asking me.
```

`adr.md`
```
Help me write an ADR using docs/adr/ADR-000-template.md for: $ARGUMENTS.
Ask me one question at a time: context, options considered, decision, consequences, what would make
us revisit it. Do NOT write the answers for me; only tighten my wording when I ask.
```

`phase-check.md`
```
For the current phase in DESIGN.md §10.4, run every "done when" check and report pass/fail with
evidence. List anything in the code that contradicts DESIGN.md.
```

### 11.2 Subagent (`.claude/agents/pit-reviewer.md`)
```
---
name: pit-reviewer
description: Reviews code changes for look-ahead (point-in-time) leaks. Use after any change to ingest/, gateway/, agents/ or evals/.
---
You are a strict reviewer. You only look for ways future information could reach the agents:
rows without available_at, filters using the wrong timestamp, as_of taken from an LLM-controlled
argument, revised instead of first-release values, test days used for tuning, canaries bypassed,
labels leaking into agent inputs. Report each finding with file, line, the leak path, and a fix.
If you find nothing, say what you checked.
```

---

## 12. Decision records and interview map

### 12.1 ADRs you write (in your own words)
| ADR | Title | Phase |
|---|---|---|
| 001 | Portfolio first, portable to OpenShift | 0 |
| 002 | Free daily data only (no intraday) | 1 |
| 003 | Settlement-to-settlement window | 1 |
| 004 | Bitemporal evidence (`available_at`) | 1 |
| 005 | No RAG; embeddings for dedupe/novelty only | 2 |
| 006 | GDELT first-seen time as `available_at` | 2 |
| 007 | Gate in code + auditor (defence in depth) | 3 |
| 008 | LLM lead inside code orchestration | 5 |
| 009 | JWT run token carries `as_of` | 3 |
| 010 | Fingerprint method | 3 |
| 011 | Typed claims as the agent contract | 4 |
| 012 | Writer sees approved claims only | 4 |
| 013 | Runaway protection | 5 |
| 014 | Strict staleness default, lenient plug-in | 5 |
| 015 | Auditor on a different model family | 5 |
| 016 | Fully automated answer key | 6 |
| 017 | Planted violations to test the auditor | 6 |
| 018 | Test window and clean days | 6 |
| 019 | Next.js UI over FastAPI | 7 |
| 020 | Model and budget split by phase | 6 |

### 12.2 Interview questions this project prepares you for
| Question | Phases / ADRs |
|---|---|
| How do you coordinate multiple agents? | 4, 5 · ADR 008, 011 |
| How do you stop agents running away (loops, cost, hangs)? | 5 · ADR 013 |
| How do you stop agents using information they shouldn't have? | 3 · ADR 004, 007, 009 |
| Why multi-agent instead of one agent — can you prove it? | 4, 6 · E2 |
| What happens when the LLM returns garbage or times out? | 4, 5 · ADR 011, 013 |
| How do you keep the checker independent? | 5 · ADR 012, 015 |
| How do you know the system works? | 6 · ADR 016, 017, 018 |
| How do you control cost? | 5, 6 · ADR 013, 020 |
| Workflow vs agent — when do you let an LLM decide the path? | 5 · ADR 008 |
| What would you change for on-prem production? | 8 · ADR 001 |

---

## 13. Glossary

- **ADR (architecture decision record):** a short note — context, options, decision, consequences.
- **ALFRED:** FRED's archive of past data releases; answers "what did this number look like on date X?".
- **`as_of`:** the cutoff time for a run (14:30 ET on day T). Nothing published later is visible.
- **`available_at`:** when a piece of evidence first became public. The core field of the whole system.
- **Auditor:** the agent that checks claims; it never writes the memo.
- **Canary row:** a planted, obviously fake future-dated row. If it ever appears in output, something leaked.
- **Checkpointer:** LangGraph's saved state per run, so runs can resume.
- **COT (Commitments of Traders):** CFTC's weekly report of trader positions; Tuesday data published Friday.
- **Fingerprint:** the pattern of which related prices moved with oil, used instead of intraday timing.
- **GDELT / GKG:** a free global news index; the GKG table holds article metadata with first-seen times.
- **Look-ahead bias:** explaining or predicting with information that wasn't available yet.
- **MCP:** Model Context Protocol — a standard way to expose tools/data to LLM agents.
- **Orchestrator–workers:** a pattern where a central LLM splits work among worker LLMs and combines results.
- **Point-in-time (PIT):** judging each day using only what was known at that time.
- **Reflexive news:** an article that describes the price move rather than causing it.
- **Settlement price:** the exchange's official daily price for a futures contract (WTI: 14:28–14:30 ET).
- **Spot price:** price of physical barrels for immediate delivery.
- **Vertical slice / walking skeleton:** a thin version of the whole system working end to end early, then thickened.
- **z-score:** today's change divided by the usual daily change; |z| > 2 is unusual.

---

## 14. Sources (checked Dec 2026)

- CME settlement times: https://cmegroup.com/trading/about-settlements.html
- EIA futures page (no prices after 5 Apr 2024): https://www.eia.gov/dnav/pet/PET_PRI_FUT_S1_A.htm
- FRED WTI spot: https://fred.stlouisfed.org/series/DCOILWTICO
- ALFRED spot-price release: https://alfred.stlouisfed.org/release?rid=212
- GDELT partitioned BigQuery tables: https://blog.gdeltproject.org/announcing-partitioned-gdelt-bigquery-tables/
- BigQuery sandbox / free tier: https://cloud.google.com/bigquery/docs/sandbox
- Langfuse pricing: https://langfuse.com/pricing
- OpenAI GPT-5.4 mini (price, cutoff, snapshot): https://developers.openai.com/api/docs/models/gpt-5.4-mini
- DeepSeek pricing and peak hours: https://api-docs.deepseek.com/quick_start/pricing
- Anthropic pricing: https://platform.claude.com/docs/en/about-claude/pricing
- Anthropic, "Building effective agents" (workflows vs agents): https://www.anthropic.com/engineering/building-effective-agents
- Boris Cherny's Claude Code setup thread: https://threadreaderapp.com/scrolly/2007179832300581177
- Matt Pocock's skills: https://raw.githubusercontent.com/mattpocock/skills/main/README.md
