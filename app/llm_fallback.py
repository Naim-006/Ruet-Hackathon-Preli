"""Gemini backup for condition clauses the deterministic parser cannot read.

Scope is deliberately narrow:
  * Only called for a single *condition clause* that `_parse_leaf` rejected.
  * Decision, reason, freeze and stop are never decided by the LLM, so rules
    that are structurally broken (no stop clause, no outcome) still fail with
    422 exactly as before.
  * Any problem (no key, timeout, bad JSON, unknown operator, wrong types)
    returns None, and the caller raises the original CompilationError.
"""

from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from app.keywords import (
    AGE_BANDS,
    ALL_FACT_KEYWORDS,
    DOMAIN_EVENT_TYPES,
    ENTRY_MODES,
    OPERATORS,
    RAILS,
    SEGMENTS,
    VERDICTS,
)

log = logging.getLogger("night_watch.llm")

_TIMEOUT_S = float(os.environ.get("GEMINI_TIMEOUT_S", "6"))
_MAX_CALLS_PER_RULESET = int(os.environ.get("GEMINI_MAX_CALLS", "6"))
_MODELS = [
    m for m in [
        os.environ.get("GEMINI_MODEL", "").strip(),
        "gemini-flash-latest",
        "gemini-2.5-flash",
        "gemini-2.0-flash",
    ] if m
]

_CACHE: dict[str, Any] = {}          # clause -> AST, or _UNPARSEABLE
_UNPARSEABLE = object()
_CACHE_LOCK = threading.Lock()
_budget = threading.local()

_ENUM_FACTS: dict[str, frozenset[str]] = {
    "event.type": DOMAIN_EVENT_TYPES,
    "event.rail": RAILS,
    "event.customer.segment": SEGMENTS,
    "event.customer.age_band": AGE_BANDS,
    "event.entry_mode": ENTRY_MODES,
    "event.verdict": VERDICTS,
}


def reset_budget() -> None:
    """Called once per ruleset compile so one SESSION_START can't stall for long."""
    _budget.calls = 0


def _api_key() -> str:
    key = os.environ.get("GEMINI_API_KEY", "").strip()
    if key:
        return key
    env_path = Path(__file__).resolve().parent.parent / ".env"
    if env_path.is_file():
        for line in env_path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and line.startswith("GEMINI_API_KEY="):
                return line.split("=", 1)[1].strip().strip('"').strip("'")
    return ""


def enabled() -> bool:
    return bool(_api_key())


_PROMPT = """You translate ONE condition clause from a bank fraud rule into a JSON condition tree.

Leaf form: {{"fact": <keyword>, "op": <op>, "value": <value>}}
Group forms: {{"all": [..]}}, {{"any": [..]}}, {{"not": <node>}}

Allowed ops: eq, neq, gt, gte, lt, lte, in, not_in, contains_any, is_missing
- gt/gte/lt/lte: value is an integer (convert words like "fifty thousand" -> 50000, "50k" -> 50000, "Tk 5,000" -> 5000).
- in/not_in/contains_any: value is a JSON list.
- is_missing: value is null.
- "above"/"exceeding"/"over" = gt; "at least"/"not below" = gte; "below"/"under" = lt; "up to"/"not above" = lte.
- Strings in quotes stay EXACT strings (keep case). "the number 5" -> 5, "the string \\"5\\"" -> "5".

Enum values (use exactly): event.type {types}; event.rail {rails}; event.customer.segment {segments};
event.customer.age_band {bands}; event.entry_mode {modes}; event.verdict {verdicts}.

Allowed keywords (use ONLY these exact names):
{facts}

Rules:
1. Never invent a keyword. If the clause talks about something not in the list, use "fact": "UNKNOWN".
2. Do not add conditions that are not written in the clause. Do not drop words like "not", "unless", "except", "only".
3. If the clause is not a condition at all, or is too unclear to translate faithfully, reply {{"unparseable": true}}.
4. Reply with JSON only.

Examples:
Clause: the amount exceeds fifty thousand taka
{{"fact": "event.amount", "op": "gt", "value": 50000}}
Clause: the rail is not NPSB or BEFTN
{{"fact": "event.rail", "op": "not_in", "value": ["NPSB", "BEFTN"]}}
Clause: the customer's shoe size is above 9
{{"fact": "UNKNOWN", "op": "gt", "value": 9}}
Clause: the amount is over 20000 unless the payee is not new
{{"all": [{{"fact": "event.amount", "op": "gt", "value": 20000}}, {{"fact": "counterparty.is_new", "op": "eq", "value": true}}]}}

Clause: {clause}
"""


def _build_prompt(clause: str) -> str:
    return _PROMPT.format(
        types=sorted(DOMAIN_EVENT_TYPES),
        rails=sorted(RAILS),
        segments=sorted(SEGMENTS),
        bands=sorted(AGE_BANDS),
        modes=sorted(ENTRY_MODES),
        verdicts=sorted(VERDICTS),
        facts=", ".join(sorted(ALL_FACT_KEYWORDS)),
        clause=clause,
    )


def _call_gemini(prompt: str) -> str | None:
    key = _api_key()
    body = json.dumps({
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {"temperature": 0, "responseMimeType": "application/json"},
    }).encode()
    for model in _MODELS:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
        for attempt in range(2):
            req = urllib.request.Request(
                url, data=body, method="POST",
                headers={"Content-Type": "application/json", "X-goog-api-key": key},
            )
            try:
                with urllib.request.urlopen(req, timeout=_TIMEOUT_S) as resp:
                    data = json.loads(resp.read().decode())
                return data["candidates"][0]["content"]["parts"][0]["text"]
            except urllib.error.HTTPError as e:
                if e.code == 404:          # model name not available -> try next model
                    log.warning("gemini model %s not found", model)
                    break
                if e.code in (429, 500, 502, 503):
                    if attempt == 0:
                        time.sleep(1.0)
                        continue
                    log.warning("gemini model %s http %s, trying next model", model, e.code)
                    break
                log.warning("gemini http %s", e.code)
                return None
            except Exception as e:          # timeout, DNS, bad body
                log.warning("gemini error: %s", e)
                if attempt == 0:
                    continue
                return None
    return None


def _strip_fences(text: str) -> str:
    t = text.strip()
    t = re.sub(r"^```(?:json)?\s*", "", t)
    t = re.sub(r"\s*```$", "", t)
    return t.strip()


def _to_int(v: Any) -> int | None:
    if isinstance(v, bool):
        return None
    if isinstance(v, int):
        return v
    if isinstance(v, float) and v.is_integer():
        return int(v)
    return None


def _clean(node: Any, clause: str, depth: int = 0) -> dict[str, Any] | None:
    """Validate and normalise the LLM tree. Return None if anything is off."""
    if depth > 6 or not isinstance(node, dict):
        return None
    if "all" in node or "any" in node:
        k = "all" if "all" in node else "any"
        if not isinstance(node[k], list) or not node[k]:
            return None
        kids = [_clean(c, clause, depth + 1) for c in node[k]]
        return None if any(c is None for c in kids) else {k: kids}
    if "not" in node:
        inner = _clean(node["not"], clause, depth + 1)
        return None if inner is None else {"not": inner}

    fact, op, val = node.get("fact"), node.get("op"), node.get("value")
    if not isinstance(fact, str) or op not in OPERATORS:
        return None
    if fact not in ALL_FACT_KEYWORDS:
        # Same convention as the deterministic parser: unknown keyword -> missing
        slug = re.sub(r"[^a-z0-9]+", "_", clause.lower()).strip("_")[:40] or "unknown"
        fact = f"unknown.{slug}"

    if op in ("gt", "gte", "lt", "lte"):
        val = _to_int(val)
        if val is None:
            return None
    elif op in ("in", "not_in", "contains_any"):
        if not isinstance(val, list):
            return None
        if op == "contains_any":
            val = [str(x) for x in val]
    elif op == "is_missing":
        val = None
    else:  # eq / neq
        if isinstance(val, (list, dict)):
            return None
        if isinstance(val, float) and val.is_integer():
            val = int(val)

    allowed = _ENUM_FACTS.get(fact)
    if allowed is not None:
        vals = val if isinstance(val, list) else [val]
        if op not in ("is_missing",) and any(isinstance(x, str) and x not in allowed for x in vals):
            return None
    return {"fact": fact, "op": op, "value": val}


def parse_clause(clause: str) -> dict[str, Any] | None:
    """Return an AST for `clause`, or None if Gemini can't give a valid one."""
    if not enabled():
        return None
    with _CACHE_LOCK:
        hit = _CACHE.get(clause)
    if hit is _UNPARSEABLE:
        return None
    if hit is not None:
        return hit

    calls = getattr(_budget, "calls", 0)
    if calls >= _MAX_CALLS_PER_RULESET:
        log.warning("gemini budget exhausted, skipping: %r", clause)
        return None
    _budget.calls = calls + 1

    t0 = time.monotonic()
    raw = _call_gemini(_build_prompt(clause))
    if raw is None:
        return None                       # transient failure: not cached
    try:
        obj = json.loads(_strip_fences(raw))
    except json.JSONDecodeError:
        log.warning("gemini bad json for %r: %r", clause, raw[:200])
        return None

    if isinstance(obj, dict) and obj.get("unparseable"):
        ast = None
    else:
        ast = _clean(obj, clause)
    log.warning("gemini fallback %.1fs %r -> %s", time.monotonic() - t0, clause, ast)
    with _CACHE_LOCK:
        _CACHE[clause] = ast if ast is not None else _UNPARSEABLE
    return ast
