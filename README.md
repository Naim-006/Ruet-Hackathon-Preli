# Night Watch — Byte City Bank Real-Time Fraud Rule Engine

Real-time HTTP fraud rule engine for **RUET CSE Fest 2K27 — Byte City AI Hackathon (Mission 01: Night Watch)**.

## Tech Stack
- **Language:** Python 3.12+
- **Web Framework:** FastAPI + Uvicorn (single async worker for lock-safe in-memory per-session state)
- **Validation & Modeling:** Pydantic / Python `dataclasses`
- **Rule Compilation:** Pure deterministic English-to-Rule-AST compiler built around the Night Watch Rule Language conventions (`Rule Language §1.7` & `§2`), with zero external API dependencies and per-text memoization.

## Architecture Overview
- [app/main.py](app/main.py): FastAPI endpoints `GET /health` and `POST /decide`.
- [app/validation.py](app/validation.py): Strict JSON envelope, field, enum, timestamp, session, and account validation (`400` error responses).
- [app/session.py](app/session.py): Isolated per-`session_id` state, `asyncio.Lock` concurrency control, out-of-order (OOO) buffering with `config.gap_timeout_ms` skipping, `409 STALE_SEQ` / `409 PAYLOAD_MISMATCH`, idempotent reply caching, and the 7-step bank decision pipeline.
- [app/compiler.py](app/compiler.py): Natural English rule parser mapping phrases to the keyword table (`event.*`, built-in facts, and all 49 `f.*` features), operators, grouping, and outcomes.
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
python -m unittest discover -s tests -v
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

## Gemini backup (hybrid mode)
- `app/llm_fallback.py` is called **only** when the deterministic parser rejects a condition clause, or its result looks misread (e.g. `amount is above 50000` parsed as a string, or the clause has `unless`/`except`).
- Decision, reason, freeze and stop are never decided by the LLM, so rules missing a stop clause or outcome still return `422 COMPILATION_FAILED`.
- Gemini output is validated (known keywords, operator, value types, enum values); unknown keywords become missing facts, same as the parser.
- Set `GEMINI_API_KEY` to enable. Without it, behaviour is identical to the pure deterministic compiler.
- Optional: `GEMINI_MODEL` (default tries gemini-2.5-flash, gemini-2.0-flash, gemini-flash-latest), `GEMINI_TIMEOUT_S` (6), `GEMINI_MAX_CALLS` per ruleset (6).
- Live check: `GEMINI_API_KEY=... python check_gemini.py`
