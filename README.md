# Night Watch — RUET CSE Fest 2K27 (Mission 01)

FastAPI rule engine. `GET /health`, `POST /decide`.

- `main.py` — validation, per-night ordering (gap timeout), duplicates, ledger, holds, freeze, verdicts
- `features.py` — every fact and feature of the keyword table
- `engine.py` — condition evaluation (strict types, missing = false)
- `compiler.py` — English rule text -> compiled rule via an LLM (GEMINI_API_KEY / OPENAI_API_KEY / ANTHROPIC_API_KEY)
- `test_night0.py` — replays Night 0 and compares every answer

Run: `pip install -r requirements.txt` then `uvicorn main:app --port 8000`
Test: `python test_night0.py Night_Watch_Night_0.json`
