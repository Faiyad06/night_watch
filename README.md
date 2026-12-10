# Night Watch: real-time fraud rule engine (BYTE CITY AI Hackathon, Mission 01)

Night Watch is the real-time rule engine of the fictional Byte City Bank. The grader streams the
events of simulated banking nights to it. For every event the service puts the event in its place in
the night, keeps the night's ledger (balances, holds, freezes, history), turns the risk desk's
**spoken English rules** into exact rules, evaluates them and answers synchronously.

| Method | Path | Purpose |
|---|---|---|
| `GET` | `/health` | `{"status":"ok"}` with HTTP 200 |
| `POST` | `/decide` | one event in, one decision out (Problem Statement §7 and §8) |

## How it works

```
POST /decide
  └─ validation.py   400 MALFORMED_JSON / MISSING_FIELD / INVALID_FIELD / UNKNOWN_TYPE
  └─ engine.Bank     400 UNKNOWN_SESSION / UNKNOWN_ACCOUNT, one Session per session_id
       └─ Session.submit      ordering: duplicates, 409 PAYLOAD_MISMATCH / STALE_SEQ,
                              out-of-order buffer, gap timeout (config.gap_timeout_ms)
       └─ Session._process    strictly in seq order, one event at a time per night
            ├─ SESSION_START / RULES_UPDATE  -> start compiling the ruleset, ACK at once
            ├─ ANALYST_VERDICT               -> release / capture holds, confirmed-fraud payees
            ├─ money in                      -> credit, APPROVE
            └─ money out                     -> frozen? -> funds? -> rules -> hold capacity
                                                -> freeze -> apply to ledger -> store
  compiler.py  English rule text -> compiled rule {when, then, stop}
               1. built-in deterministic parser (parser.py): instant, free, no key; it answers only
                  when it understood every part of the text, otherwise it hands over to
               2. an LLM, if a key is configured: Claude (ANTHROPIC_API_KEY) or Google Gemini
                  (GEMINI_API_KEY, free tier), prompted with the full Rule Language + keyword table
               every distinct text is compiled once and cached for all nights
  features.py  every fact and feature of the keyword table, computed from the night's history
  rules.py     condition evaluation with the strict typing rules of Rule Language §1.4
```

Key design points:

* **Ordering.** Each night keeps `next_seq`. An event ahead of it waits in a buffer; when the missing
  event has not arrived within `gap_timeout_ms`, it is given up and the night moves on. A late copy of
  a given-up event gets `409 STALE_SEQ`. Duplicates get exactly the stored first answer, even after a
  rules change; a different payload under a used seq gets `409 PAYLOAD_MISMATCH`.
* **Concurrency.** One asyncio process; each night has its own lock, so a rush of ~30 requests on one
  account is applied one by one in seq order and the ledger can never overspend. Nights are fully
  isolated from each other.
* **The rule parser.** Conditions are split by the desk's explicit grouping words ("both ... and",
  "either ... or", "all of these:", "any one of these:", "three things:", "it is not the case that").
  Each leaf is classified by what it measures (count, sum, largest, different values, minutes since,
  latest value), which events it counts, its key (account, customer, card, device, payee), its window
  and whether the current event counts, and is matched to exactly one keyword of the table. Boundary
  words map to operators exactly ("at least" = gte, "more than" = gt, ...), quoted values are kept
  verbatim, typed values ("the number 1", "the string \"7000\"") keep their type, and anything the
  table doesn't define (a risk score, an unknown window) reads as missing. If a rule can't be read at
  all it is left out of the ruleset and the rest still runs.
* **Rules compile in the background.** The ACK of `SESSION_START` / `RULES_UPDATE` is returned at once
  (it is always the correct answer); the first money event that needs the rules waits for the compile.
  If a ruleset cannot be compiled, the night falls back to the previous ruleset (or the default),
  as in Rule Language §1.8.
* **Combining matched rules.** Rules run by priority, then id (code-point order); a matching stop rule
  ends evaluation. The final decision is the most severe matched decision (DECLINE > HOLD > APPROVE);
  `reason_codes` are the reasons of only those matched rules whose decision is that winning decision,
  in evaluation order (organizers' clarification of 10 Dec); no match gives the ruleset default.
* **Memory over the 48-hour window.** Payload fingerprints are stored as SHA-256 digests, and once a
  night's `SESSION_END` is processed its event history is dropped (later deliveries can only be
  duplicates or stale), so many nights fit in a small free instance.
* **facts** carries every built-in fact and feature that an enabled rule of the live ruleset reads
  (never `event.*` fields, never undefined names), with `null` for a missing value.

## Run locally

```bash
python -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt
# optional: export GEMINI_API_KEY=...  or  ANTHROPIC_API_KEY=...  (only for wordings the parser can't read)
uvicorn app.main:app --port 8000
```

Tests (offline, no key needed):

```bash
python -m pytest -q tests                 # parser, facts, ordering, gaps, duplicates, ledger, verdicts, validation
python tests/replay.py http://127.0.0.1:8000 tests/night0.json   # replays the practice night P-03
```

## Configuration

| Variable | Default | Meaning |
|---|---|---|
| `GEMINI_API_KEY` | none | optional free Google Gemini key, used for rule texts the parser cannot read |
| `GEMINI_MODEL` | `gemini-flash-latest,gemini-2.5-flash` | Gemini models to try, in order |
| `ANTHROPIC_API_KEY` | none | optional Anthropic key, tried before Gemini |
| `NW_MODEL` | `claude-opus-5-5` | Claude model used to compile rules |
| `NW_EFFORT` | `low` | Claude effort level for the compile call |
| `NW_PARSER` | `first` | `first`: parser, then LLM; `fallback`: LLM first, parser as backup; `off`: LLM only |
| `NW_RESPONSE_BUDGET` | `7.0` | seconds after arrival by which every answer is sent (limit is 8) |
| `KEEPALIVE_URL` | Render's `RENDER_EXTERNAL_URL` | the service pings itself every 10 minutes so free hosting doesn't sleep |

## Deploy (Render, free)

See [DEPLOY.md](DEPLOY.md) for click-by-click steps. In short: push this repository to GitHub, create a
Render **Web Service** from it (Python, build `pip install -r requirements.txt`, start
`uvicorn app.main:app --host 0.0.0.0 --port $PORT --workers 1`), optionally add `GEMINI_API_KEY`, and submit the
`https://<name>.onrender.com` URL. Keep **one** worker: each night's state lives in memory.

## Tech stack

Python 3.12, FastAPI, Uvicorn, asyncio; a hand-written rule parser; optional LLM back-ends through the
Anthropic Python SDK (Claude) or the Gemini REST API (httpx); pytest and httpx for tests. No database: a night's state lives in memory for the life of the night.

## AI models and tools used

* **Optional LLM rule compiler** at runtime (Google Gemini free tier, or Claude `claude-opus-5-5`),
  only for rule wordings the built-in parser cannot read, prompted with the full Rule Language
  reference and keyword table (`app/rule_language_ref.txt`).
* **Claude Code** (Anthropic) as the AI coding assistant while building this project.

## Credits

FastAPI, Uvicorn, Anthropic Python SDK, httpx, pytest (all open source); Google Gemini API (optional). Problem statement, rule
language and practice night P-03 by the Department of CSE, RUET (RUET CSE Fest 2K27).
