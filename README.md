# Night Watch — Byte City Bank Real-Time Fraud Rule Engine

Real-time HTTP fraud rule engine for **RUET CSE Fest 2K27 — Byte City AI Hackathon (Mission 01: Night Watch)**.

## Tech Stack
- **Language:** Python 3.12+
- **Web Framework:** FastAPI + Uvicorn (single async worker for lock-safe in-memory per-session state)
- **Validation & Modeling:** Pydantic / Python `dataclasses`
- **Rule Compilation:** Deterministic English-to-Rule-AST primary compiler (`Rule Language §1.7` & `§2`) with per-text memoization, plus an optional Pydantic-validated AI fallback ([app/ai_helper.py](app/ai_helper.py)) used only during `SESSION_START` / `RULES_UPDATE` when configured.

## Architecture Overview
- [app/main.py](app/main.py): FastAPI endpoints `GET /health` and `POST /decide`.
- [app/validation.py](app/validation.py): Strict JSON envelope, field, enum, timestamp, session, and account validation (`400` error responses).
- [app/session.py](app/session.py): Isolated per-`session_id` state, `asyncio.Lock` concurrency control, out-of-order (OOO) buffering with `config.gap_timeout_ms` skipping, `409 STALE_SEQ` / `409 PAYLOAD_MISMATCH`, idempotent reply caching, and the 7-step bank decision pipeline.
- [app/compiler.py](app/compiler.py): Deterministic English rule parser mapping phrases to the keyword table (`event.*`, built-in facts, and all 49 `f.*` features), operators, grouping, and outcomes, with optional AI helper fallback.
- [app/ai_helper.py](app/ai_helper.py): Provider-independent optional AI rule interpreter (Gemini REST implementation) with timeout, bounded retry, prompt-injection isolation, and strict Pydantic + AST + semantic validation.
- [app/facts.py](app/facts.py): Built-in facts and windowed history features (`UTC+06:00` Dhaka clock, `[t - W, t]` inclusive windows, strict key presence).
- [app/engine.py](app/engine.py): Strict JSON-typed AST evaluator (`all`, `any`, `not`, `eq`, `neq`, `gt`, `gte`, `lt`, `lte`, `in`, `not_in`, `contains_any`, `is_missing` with Unicode NFC normalization).
- [app/keywords.py](app/keywords.py): Complete Night Watch keyword table and enums.

## Local Setup & Run

```bash
pip install -r requirements.txt
uvicorn app.main:app --host 0.0.0.0 --port 8000 --workers 1
```

## Run Tests

```bash
pip install -r requirements-dev.txt
python -m pytest -v
```

To verify a running server (including Night 0 replay and concurrency burst):

```bash
python verify_live.py http://127.0.0.1:8000
```

## Optional AI Rule-Compilation Fallback

By default, compilation runs **100% deterministically** with no external API calls. When `GEMINI_API_KEY` is set, the compiler uses Gemini **only** during `SESSION_START` or `RULES_UPDATE` if the primary Python parser cannot parse a rule, and validates all AI output strictly with Pydantic, AST, and semantic checks before activation. Transactions never call AI.

| Environment Variable | Default | Description |
|---|---|---|
| `GEMINI_API_KEY` | *(unset)* | API key for Gemini fallback. When unset, AI assistance is disabled. |
| `NW_AI_ENABLED` | auto (`true` if key set) | Set `0`/`false`/`off` to force-disable AI even if `GEMINI_API_KEY` is present, or `1`/`true` to enable. |
| `NW_AI_PROVIDER` | `gemini` | AI provider name (`gemini`). |
| `GEMINI_MODEL` | `gemini-2.5-flash` | Gemini model used for rule interpretation. |
| `NW_AI_TIMEOUT_S` | `3.5` | Per-request timeout in seconds (clamped `0.2`–`6.0`). |
| `NW_AI_MAX_RETRIES` | `1` | Max retries on transient HTTP 429/5xx/network errors (clamped `0`–`2`). |
| `NW_MAX_GAP_WAIT_S` | `5.5` | Upper bound in seconds for OOO gap buffering wait. |

To run with AI assistance enabled:

```bash
export GEMINI_API_KEY="your-key"
uvicorn app.main:app --host 0.0.0.0 --port 8000 --workers 1
```

To force pure-Python deterministic mode even when a key is present:

```bash
NW_AI_ENABLED=0 uvicorn app.main:app --host 0.0.0.0 --port 8000 --workers 1
```

## Deployment (Render / Docker)
Build and run with the included `Dockerfile`:

```bash
docker build -t night-watch .
docker run -p 8000:8000 -e PORT=8000 night-watch
```

> **Important:** Run with `--workers 1` so all concurrent requests for a `session_id` share the same in-memory ledger and OOO sequencer.

## Open-Source Libraries & Credits
- [FastAPI](https://fastapi.tiangolo.com/)
- [Uvicorn](https://www.uvicorn.org/)
- [Pydantic](https://docs.pydantic.dev/)

## AI Coding Assistants Used
- Google Antigravity (Gemini) — used for architecture design, implementation, and test verification.
