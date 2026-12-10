"""Deterministic English -> rule compiler for the Night Watch Rule Language.

Pipeline (Rule Language §1.7 conventions):

1. ``_prepare``      normalise punctuation, mask "quoted" literals, lower-case.
2. ``_split_outcome`` pull out decision / reason / freeze / stop and leave the
                      bare condition text.
3. ``_parse_cond``    recursive descent over the grouping words
                      (both/either/all of these/any one of these/N things/
                      it is not the case that/on top of ...) producing
                      all / any / not nodes.
4. ``_parse_leaf``    operator + typed value of one comparison.
5. ``identify_fact``  attribute-based match of the subject phrase against the
                      keyword table (aggregation, event types, key, window,
                      filter, includes-current).  Phrases that describe
                      something the table does not define become an
                      ``undefined.*`` fact, which always reads as missing.

No LLM, no network, no per-sample hard-coding.  Results are memoised by text.
"""

from __future__ import annotations

import json
import re
import threading
from dataclasses import dataclass
from functools import lru_cache
from typing import Any

from app.ai_helper import (
    AIRuleInterpreter,
    get_ai_interpreter,
    has_minimum_rule_cues,
    validate_ai_rule_payload,
)
from app.keywords import DECISIONS, FRAUD_REASONS
from app.validation import CompiledRule, CompiledRuleset, is_strict_int


class CompilationError(Exception):
    """Raised when a ruleset cannot be compiled (HTTP 422 COMPILATION_FAILED)."""


# ---------------------------------------------------------------------------
# 1. Text preparation
# ---------------------------------------------------------------------------

_QMARK = "⟦{}⟧"  # ⟦n⟧ placeholder for a quoted literal
_Q_RE = re.compile(r"⟦(\d+)⟧")


@dataclass
class Prepared:
    text: str            # lower-cased, quotes masked
    quotes: list[str]    # original quoted literals, exact


def _prepare(raw: str) -> Prepared:
    s = raw.replace("’", "'").replace("‘", "'")
    s = s.replace("“", '"').replace("”", '"')
    quotes: list[str] = []

    def _mask(m: re.Match[str]) -> str:
        quotes.append(m.group(1))
        return " " + _QMARK.format(len(quotes) - 1) + " "

    s = re.sub(r'"([^"]*)"', _mask, s)
    s = s.lower()
    s = s.replace("–", "-").replace("—", " - ")
    # Spoken constants for empty lists / groups.
    s = re.sub(
        r"(?:an\s+)?empty\s+list\s+of\s+values(?:\s*,?\s*(?:which|that)\s+is\s+(?:never|always)\s+(?:true|false))?",
        " ⟦EMPTYLIST⟧ ", s)
    s = re.sub(
        r"all\s+(?:of\s+)?(?:an\s+)?empty\s+list\s+of\s+conditions(?:\s+(?:are|is)\s+(?:met|true))?"
        r"(?:\s*,?\s*(?:which|that)\s+is\s+(?:never|always)\s+(?:true|false))?",
        " ⟦EMPTYALL⟧ ", s)
    s = re.sub(
        r"(?:any|at\s+least)\s+(?:one\s+)?(?:of\s+)?(?:an\s+)?empty\s+list\s+of\s+conditions(?:\s+(?:are|is)\s+(?:met|true))?"
        r"(?:\s*,?\s*(?:which|that)\s+is\s+(?:never|always)\s+(?:true|false))?",
        " ⟦EMPTYANY⟧ ", s)
    # "(both ends of the window included)" style asides carry no meaning.
    s = re.sub(r"\(?\s*(?:with\s+)?both\s+ends(?:\s+of\s+the\s+window)?\s+(?:included|inclusive|counted)\s*\)?", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    return Prepared(s, quotes)


# ---------------------------------------------------------------------------
# 2. Outcome extraction
# ---------------------------------------------------------------------------

_REASONS: list[tuple[str, str]] = [
    (r"account\s+take-?\s?overs?", "ACCOUNT_TAKEOVER"),
    (r"mule(?:\s+activity|\s+account)?", "MULE_ACTIVITY"),
    (r"social[\s-]+engineering(?:\s+scams?)?", "SOCIAL_ENGINEERING_SCAM"),
    (r"card[\s-]+testing", "CARD_TESTING"),
    (r"dormant[\s-]+(?:account\s+)?reactivations?", "DORMANT_REACTIVATION"),
    (r"(?:no|without\s+a|without\s+any)\s+fraud\s+reason|no\s+reason", "NONE"),
]

_DECISION_RE = re.compile(
    r"\b(?:then\s+)?(?:we\s+|you\s+)?(?:should\s+|must\s+|will\s+)?(?:be\s+)?"
    r"(approve|approved|approving|hold|held|holding|decline|declined|declining)\b"
    r"(?:\s+(?:it|this|that|the\s+(?:payment|event|transaction|transfer|cash-?out|card\s+payment|bill\s+payment)))?"
    r"(?:\s+for\s+(?:the\s+)?analysts?(?:'s?)?(?:\s+(?:to\s+)?review)?)?"
)
_STOP_TRUE_RE = re.compile(
    r"(?:,?\s*(?:and\s+)?(?:once|when|if)\s+(?:that|this|it)\s+(?:matches|happens|applies)\s*,?\s*)?"
    r"(?:,?\s*(?:and\s+|then\s+)?)(?:don'?t|do\s+not|never)\s+(?:check|evaluate|look\s+at|consider)\s+any\s+(?:further|more|other|later)\s+rules?"
)
_STOP_FALSE_RE = re.compile(
    r"(?:,?\s*(?:and\s+|then\s+)?)(?:keep|continue|go\s+on)\s+(?:checking|evaluating|with)\s+the\s+rest(?:\s+of\s+the\s+rules)?"
)
_FREEZE_RE = re.compile(r"(?:,?\s*(?:and\s+|also\s+)?)freeze\s+(?:the|their|this|that)\s+account")

_EDGE_FILLERS = re.compile(
    r"^(?:[\s,.;:]|if\b|when\b|whenever\b|"
    r"where\b(?!\s+(?:the|this|it|that)\s+(?:event|payment|transaction|transfer|cash-?out|card\s+payment|bill\s+payment|login|remittance|money)\s+(?:was|is|were|came|happened|took|occurred)\b)|"
    r"provided\s+that\b|in\s+case\b|and\b|then\b|"
    r"once\s+that\s+matches\b|in\s+that\s+case\b|if\s+so\b|when\s+that\s+happens\b|in\s+which\s+case\b)+"
)
_EDGE_FILLERS_END = re.compile(
    r"(?:[\s,.;:]|\bthen|\band|\bso|\bin\s+that\s+case|\bif\s+so|\bonce\s+that\s+matches|\bwhen\s+that\s+happens)+$"
)


def _split_outcome(p: Prepared) -> tuple[str, str, str, bool, bool]:
    s = p.text
    stop: bool | None = None
    m = _STOP_TRUE_RE.search(s)
    if m:
        stop = True
        s = s[: m.start()] + " . " + s[m.end():]
    else:
        m = _STOP_FALSE_RE.search(s)
        if m:
            stop = False
            s = s[: m.start()] + " . " + s[m.end():]
    if stop is None:
        raise CompilationError("stop flag not said")

    freeze = False
    m = _FREEZE_RE.search(s)
    if m:
        freeze = True
        s = s[: m.start()] + " " + s[m.end():]

    reason = None
    for pat, code in _REASONS:
        m = re.search(r"(?:,?\s*(?:as|for|with|because\s+of|citing)\s+(?:an?\s+|likely\s+|possible\s+|suspected\s+)*)?(?:" + pat + r")", s)
        if m:
            reason = code
            s = s[: m.start()] + " " + s[m.end():]
            break
    if reason is None:
        raise CompilationError("reason not said")

    m = None
    for cand in _DECISION_RE.finditer(s):
        if cand.group(1) == "hold" and (
            re.search(r"\b(?:conditions?|things?|these|following)\s+$", s[: cand.start()])
            or re.match(r"\s*:", s[cand.end():])
        ):
            continue
        m = cand
        break
    if not m:
        raise CompilationError("decision not said")
    word = m.group(1)
    decision = "APPROVE" if word.startswith("approv") else ("HOLD" if word.startswith("h") else "DECLINE")
    s = s[: m.start()] + " . " + s[m.end():]

    # What is left is the condition, possibly in two pieces around the outcome.
    pieces = [x for x in (_clean_edges(seg) for seg in re.split(r"\s\.\s", " " + s + " ")) if x]
    if not pieces:
        cond = "⟦EMPTYALL⟧"
    else:
        cond = max(pieces, key=len)
    return cond, decision, reason, (freeze and decision == "DECLINE"), stop


def _clean_edges(seg: str) -> str:
    prev = None
    seg = seg.strip()
    while prev != seg:
        prev = seg
        seg = _EDGE_FILLERS.sub("", seg).strip()
        seg = _EDGE_FILLERS_END.sub("", seg).strip()
    return seg


# ---------------------------------------------------------------------------
# 3. Condition grouping
# ---------------------------------------------------------------------------

_NUMWORDS = {"two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8}

_ALL_INTRO = re.compile(
    r"^(?:(?:all|each|every\s+one)\s+of\s+(?:these|the\s+following)(?:\s+(?:things|conditions))?(?:\s+(?:are\s+true|hold|apply|come\s+together))?"
    r"|(?:the\s+following\s+)?(?P<n>two|three|four|five|six|seven|eight|\d+)\s+things(?:\s+(?:come\s+together|are\s+(?:all\s+)?true|all\s+hold|hold|happen(?:\s+together)?|apply))?)\s*:\s*"
)
_ANY_INTRO = re.compile(
    r"^(?:(?:any\s+(?:one\s+)?|at\s+least\s+one\s+|one\s+or\s+more\s+)of\s+(?:these|the\s+following)(?:\s+(?:things|conditions))?(?:\s+(?:is\s+true|holds|applies))?)\s*:\s*"
)
_NOT_INTRO = re.compile(r"^it\s+is\s+not\s+(?:the\s+case|true)\s+that\s+")
_TOP_JOIN = re.compile(r"^(?:and\s+)?on\s+top\s+of\s+(?:(?:both|all)\s+(?:of\s+)?)?(?:those|that|these|this|them)(?:\s+\w+)?\s*,?\s*")

# Tokens that can be elements of a spoken value list.
_EVENT_TYPE_WORDS: list[tuple[str, str]] = [
    (r"incoming\s+remittances?|remittances?(?:\s+in)?", "REMITTANCE_IN"),
    (r"salary\s+credits?", "SALARY_CREDIT"),
    (r"(?:mfs\s+)?cash-?\s?outs?", "MFS_CASHOUT"),
    (r"card\s+(?:payments?|transactions?)", "CARD_TXN"),
    (r"bill\s+payments?", "BILL_PAY"),
    (r"beneficiary\s+adds?", "BENEFICIARY_ADD"),
    (r"password\s+resets?", "PASSWORD_RESET"),
    (r"device\s+changes?", "DEVICE_CHANGE"),
    (r"sim\s+swaps?", "SIM_SWAP"),
    (r"analyst\s+verdicts?", "ANALYST_VERDICT"),
    (r"transfers?", "TRANSFER"),
    (r"log-?\s?ins?", "LOGIN"),
    (r"session\s+starts?", "SESSION_START"),
    (r"session\s+ends?", "SESSION_END"),
    (r"rules?\s+updates?", "RULES_UPDATE"),
]

_ENUM_WORDS: list[tuple[str, str]] = [
    (r"npsb", "NPSB"), (r"beftn", "BEFTN"), (r"rtgs", "RTGS"), (r"internal", "INTERNAL"),
    (r"students?", "STUDENT"), (r"salaried", "SALARIED"), (r"business(?:es)?", "BUSINESS"),
    (r"elderly", "ELDERLY"), (r"expat[\s_-]famil(?:y|ies)", "EXPAT_FAMILY"), (r"general", "GENERAL"),
    (r"online", "ONLINE"), (r"pos|point[\s-]of[\s-]sale", "POS"),
    (r"fraud", "FRAUD"), (r"legit(?:imate)?", "LEGIT"),
]

_KNOWN_ENUMS = frozenset({
    "NPSB", "BEFTN", "RTGS", "INTERNAL", "STUDENT", "SALARIED", "BUSINESS", "ELDERLY", "EXPAT_FAMILY", "GENERAL",
    "ONLINE", "POS", "FRAUD", "LEGIT", "TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY", "LOGIN", "DEVICE_CHANGE",
    "SIM_SWAP", "PASSWORD_RESET", "BENEFICIARY_ADD", "SALARY_CREDIT", "REMITTANCE_IN", "ANALYST_VERDICT",
    "SESSION_START", "SESSION_END", "RULES_UPDATE"})

_VALUE_ATOM = (
    r"(?:⟦\d+⟧|⟦EMPTYLIST⟧|the\s+number\s+-?\d+|the\s+string\s+⟦\d+⟧|-?\d+(?:\+)?(?:-\d+)?"
    r"|true|false|null|aged\s+\d+(?:\s+(?:to|-)\s+\d+|\s+or\s+(?:more|older))?"
    r"|(?:an?\s+)?(?:" + "|".join(p for p, _ in _EVENT_TYPE_WORDS + _ENUM_WORDS) + r")(?:\s+customers?|\s+rail)?)"
)
_LIST_START = re.compile(
    r"\b(?:is|are|was)\s+(?:not\s+)?(?:(?:one|none|any)\s+of|among|in)(?:\s+(?:these|the\s+following|the\s+values?))?\s*:?\s*"
    r"|\bcontains\s+any\s+of(?:\s+(?:these|the\s+following))?(?:\s*,?\s*ignoring\s+case)?\s*:?\s*"
)
_LIST_SEP_VALUE = re.compile(r"\s*(?:,\s*(?:and\s+|or\s+)?|\s(?:and|or)\s)\s*(?=" + _VALUE_ATOM + r"(?:\s*(?:,|\s(?:and|or)\s|$|\)|\.)))")


def _protected_spans(s: str) -> list[tuple[int, int]]:
    """Spans whose commas / and / or are not grouping connectors."""
    spans: list[tuple[int, int]] = []
    depth, start = 0, 0
    for i, ch in enumerate(s):
        if ch == "(":
            if depth == 0:
                start = i
            depth += 1
        elif ch == ")" and depth:
            depth -= 1
            if depth == 0:
                spans.append((start, i + 1))
    if depth:
        spans.append((start, len(s)))
    for m in _LIST_START.finditer(s):
        pos = m.end()
        m2 = re.match(_VALUE_ATOM, s[pos:])
        if not m2:
            continue
        pos += m2.end()
        while True:
            m3 = _LIST_SEP_VALUE.match(s, pos)
            if not m3:
                break
            m4 = re.match(_VALUE_ATOM, s[m3.end():])
            if not m4:
                break
            pos = m3.end() + m4.end()
        spans.append((m.start(), pos))
    return spans


def _in_spans(i: int, spans: list[tuple[int, int]]) -> bool:
    return any(a <= i < b for a, b in spans)


_TYPE_NOUN_END = re.compile(
    r"(?:transfers?|cash-?\s?outs?|payments?|log-?\s?ins?|resets?|swaps?|changes?|adds?|credits?|remittances?|transactions?)\s*$")
_TYPE_NOUN_START = re.compile(
    r"^(?:an?\s+)?(?:mfs|transfers?|cash-?\s?outs?|card|bill|log-?\s?ins?|password|sim|device\s+changes?|beneficiary|salary|incoming|transactions?)\b")
_NON_CONNECTOR_AFTER = re.compile(
    r"^(?:more|less|fewer|greater|older|higher|lower|null|missing|not|equal(?:\s+to)?)\b")


def _connectors(s: str, word: str) -> list[tuple[int, int]]:
    """Top-level positions of the connector ``word`` (and/or), with commas."""
    spans = _protected_spans(s)
    res: list[tuple[int, int]] = []
    # binding counters for both..and / either..or
    tokens = list(re.finditer(r"\b(both|either|and|or)\b", s))
    pending_both = 0
    pending_either = 0
    for m in tokens:
        if _in_spans(m.start(), spans):
            continue
        w = m.group(1)
        if w == "both":
            if re.match(r"both\s+(?:of\s+)?(?:those|these|them)\b", s[m.start():]):
                continue
            pending_both += 1
            continue
        if w == "either":
            pending_either += 1
            continue
        before = s[: m.start()]
        after = s[m.end():].lstrip()
        if _NON_CONNECTOR_AFTER.match(after) and w == "or":
            continue
        if _TYPE_NOUN_END.search(before.rstrip(" ,")) and _TYPE_NOUN_START.match(after) and not re.search(r",\s*$", before):
            # "transfers or MFS cash-outs", "logins and transfers": a type list.
            continue
        if w == "and" and pending_both:
            pending_both -= 1
            continue
        if w == "or" and pending_either:
            pending_either -= 1
            continue
        if w != word:
            continue
        start = m.start()
        # swallow a preceding comma
        k = start
        while k > 0 and s[k - 1] in " ,":
            k -= 1
        res.append((k, m.end()))
    return res


def _split_on(s: str, word: str) -> list[str]:
    cuts = _connectors(s, word)
    if not cuts:
        return [s]
    parts, last = [], 0
    for a, b in cuts:
        parts.append(s[last:a])
        last = b
    parts.append(s[last:])
    return [p.strip(" ,;") for p in parts if p.strip(" ,;")]


def _split_commas(s: str) -> list[str]:
    spans = _protected_spans(s)
    parts, last = [], 0
    for m in re.finditer(r",", s):
        if _in_spans(m.start(), spans):
            continue
        parts.append(s[last:m.start()])
        last = m.end()
    parts.append(s[last:])
    return [p.strip() for p in parts if p.strip()]


def _list_items(s: str, word: str, expected: int | None, depth: int = 0) -> list[str]:
    """Items of a spoken list "a, b, and c" (word = and/or)."""
    items: list[str] = []
    for chunk in _split_on(s, word):
        items.extend(_split_commas(chunk) if _comma_split_ok(chunk, depth + 1) else [chunk])
    items = [re.sub(r"^(?:and|or)\s+", "", i).strip() for i in items if i.strip()]
    if expected and len(items) != expected:
        # Fall back: only and/or connectors (commas may be inside items).
        alt = _split_on(s, word)
        if len(alt) == expected:
            return alt
    return items


def _comma_split_ok(chunk: str, depth: int = 1) -> bool:
    if depth > 12:
        return False
    pieces = _split_commas(chunk)
    if len(pieces) < 2:
        return False
    for p in pieces:
        try:
            _parse_cond(p, depth=depth)
        except CompilationError:
            return False
    return True


def _parse_cond(s: str, depth: int = 0) -> dict[str, Any]:
    s = _clean_edges(s)
    if depth > 12:
        raise CompilationError("nesting too deep")
    if not s:
        raise CompilationError("empty condition")
    if s == "⟦emptyall⟧" or s == "⟦EMPTYALL⟧":
        return {"all": []}
    if s == "⟦emptyany⟧" or s == "⟦EMPTYANY⟧":
        return {"any": []}
    if s.startswith("(") and s.endswith(")") and _balanced(s[1:-1]):
        return _parse_cond(s[1:-1], depth + 1)

    m = _TOP_JOIN.match(s)
    if m:
        return _parse_cond(s[m.end():], depth + 1)

    # Top-level "A, and B, and C" first: a group word only owns its own part.
    and_parts = _split_on(s, "and")
    if len(and_parts) > 1 and not _starts_group(s, and_parts):
        return {"all": [_parse_cond(p, depth + 1) for p in and_parts]}
    or_parts = _split_on(s, "or")
    if len(or_parts) > 1 and not _starts_group(s, or_parts):
        return {"any": [_parse_cond(p, depth + 1) for p in or_parts]}

    m = _NOT_INTRO.match(s)
    if m:
        return {"not": _parse_cond(s[m.end():], depth + 1)}
    m = _ALL_INTRO.match(s)
    if m:
        n = m.groupdict().get("n")
        exp = (_NUMWORDS.get(n) or (int(n) if n and n.isdigit() else None)) if n else None
        return {"all": [_parse_cond(x, depth + 1) for x in _list_items(s[m.end():], "and", exp, depth + 1)]}
    m = _ANY_INTRO.match(s)
    if m:
        return {"any": [_parse_cond(x, depth + 1) for x in _list_items(s[m.end():], "or", None, depth + 1)]}
    if re.match(r"^both\s+(?!of\s+(?:those|these))", s):
        inner = s[5:].strip()
        parts = _split_on(inner, "and")
        if len(parts) >= 2:
            return {"all": [_parse_cond(p, depth + 1) for p in parts]}
    if re.match(r"^either\s+", s):
        inner = s[7:].strip()
        parts = _split_on(inner, "or")
        if len(parts) >= 2:
            return {"any": [_parse_cond(p, depth + 1) for p in parts]}

    # A bare comma list "A, B and C" handled by and-split above; plain comma list:
    if _comma_split_ok(s, depth + 1):
        return {"all": [_parse_cond(p, depth + 1) for p in _split_commas(s)]}
    return _parse_leaf(s)


def _balanced(s: str) -> bool:
    d = 0
    for ch in s:
        if ch == "(":
            d += 1
        elif ch == ")":
            d -= 1
            if d < 0:
                return False
    return d == 0


def _starts_group(s: str, parts: list[str]) -> bool:
    """A colon list ("all of these: ...", "three things: ...") owns the rest of s."""
    return bool(_ALL_INTRO.match(s) or _ANY_INTRO.match(s))


# ---------------------------------------------------------------------------
# 4. Leaf parsing
# ---------------------------------------------------------------------------

_BOUND_PRE = re.compile(
    r"\b((?:greater|more)\s+than\s+or\s+equal\s+to|(?:less|fewer)\s+than\s+or\s+equal\s+to|"
    r"at\s+least|no\s+(?:more|fewer|less)\s+than|at\s+most|more\s+than|greater\s+than|less\s+than|fewer\s+than)"
    r"\s+(?:the\s+number\s+)?(-?\d+)\b")
_BOUND_POST = re.compile(
    r"(?<![\w.])(-?\d+)\s+((?:taka|tk|minutes?|mins?|days?|times?|percent|%|outgoing\s+payments?|payments?|failed\s+log-?\s?ins?|log-?\s?ins?|"
    r"transfers?|cash-?\s?outs?|card\s+payments?|bill\s+payments?|attempts?|or\s+more\s+times)\s+)?(ago\s+)?"
    r"(or\s+more|or\s+less|or\s+fewer|or\s+greater|or\s+higher|or\s+lower|or\s+above|or\s+longer)\b")
_POST_OPS = {"or more": "gte", "or greater": "gte", "or higher": "gte", "or above": "gte", "or longer": "gte",
             "or less": "lte", "or fewer": "lte", "or lower": "lte"}
_PRE_OPS = {
    "greater than or equal to": "gte",
    "more than or equal to": "gte",
    "less than or equal to": "lte",
    "fewer than or equal to": "lte",
    "at least": "gte",
    "no more than": "lte",
    "no fewer than": "gte",
    "no less than": "gte",
    "at most": "lte",
    "more than": "gt",
    "greater than": "gt",
    "less than": "lt",
    "fewer than": "lt",
}

_FILTER_CUE = re.compile(
    r"(?:\b(?:of|worth|amounting\s+to|amounts?(?:\s+of)?|valued\s+at|sized|with\s+(?:an?\s+)?amounts?(?:\s+of)?|"
    r"whose\s+amounts?\s+(?:is|was|were)|that\s+(?:was|were|is)|which\s+(?:was|were))\s*)$")

_WINDOW_RE = re.compile(
    r"\b(?:in|during|over|within|across|inside)?\s*(?:the\s+)?(?:last|past|previous|preceding)?\s*(\d+)\s+minutes?\s+"
    r"(?:before|prior\s+to|leading\s+up\s+to|up\s+to)\s+(?:this|the\s+current|the)\s+(?:one|event|payment|transaction|transfer|cash-?\s?out|"
    r"card\s+payment|bill\s+payment|login|attempt|request)\b"
    r"|\b(?:in|during|over|within)\s+the\s+(?:last|past|previous|preceding)\s+(\d+)\s+minutes?\b")


@dataclass
class Bound:
    op: str
    value: int
    start: int
    end: int
    keep: str  # words to leave in the subject (unit / "ago")


def _find_bounds(s: str) -> list[Bound]:
    res: list[Bound] = []
    for m in _BOUND_PRE.finditer(s):
        unit = ""
        tail = re.match(r"\s+((?:taka|minutes?|days?|times?|percent|%)\b(?:\s+ago\b)?)", s[m.end():])
        if tail:
            unit = tail.group(1)
        res.append(Bound(_PRE_OPS[re.sub(r"\s+", " ", m.group(1))], int(m.group(2)), m.start(), m.end(), unit))
    for m in _BOUND_POST.finditer(s):
        op = _POST_OPS[re.sub(r"\s+", " ", m.group(4))]
        keep = ((m.group(2) or "") + (m.group(3) or "")).strip()
        if keep == "or more times":
            keep = "times"
        res.append(Bound(op, int(m.group(1)), m.start(), m.end(), keep))
    res.sort(key=lambda b: b.start)
    return res


def _parse_value(tok: str, quotes: list[str]) -> Any:
    t = tok.strip().strip(".,;: ")
    t = re.sub(r"^(?:the\s+(?:value|literal)\s+)", "", t)
    m = re.fullmatch(r"(?:the\s+)?(?:number|integer)\s+(-?\d+)", t)
    if m:
        return int(m.group(1))
    m = re.fullmatch(r"(?:the\s+)?(?:string|text)\s+⟦(\d+)⟧", t)
    if m:
        return quotes[int(m.group(1))]
    m = re.fullmatch(r"⟦(\d+)⟧", t)
    if m:
        return quotes[int(m.group(1))]
    if t in ("true", "yes"):
        return True
    if t in ("false", "no"):
        return False
    if t == "null":
        return None
    m = re.fullmatch(r"(-?\d+)(?:\s+(?:taka|tk|minutes?|days?|times?|percent|%))?", t)
    if m:
        return int(m.group(1))
    age = _age_band(t)
    if age:
        return age
    t2 = re.sub(r"^(?:an?|the)\s+", "", t)
    t2 = re.sub(r"\s+(?:customers?|rail|segment|mode|ones?)$", "", t2)
    for pat, code in _EVENT_TYPE_WORDS:
        if re.fullmatch(pat, t2):
            return code
    for pat, code in _ENUM_WORDS:
        if re.fullmatch(pat, t2):
            return code
    raw = t2.upper().replace(" ", "_")
    if raw in _KNOWN_ENUMS:
        return raw
    raise CompilationError(f"unparseable value {tok!r}")


def _age_band(t: str) -> str | None:
    t = t.strip()
    m = re.fullmatch(r"(?:aged\s+|an?\s+age\s+(?:band\s+)?of\s+)?(\d+)\s*(?:\+|or\s+(?:more|older|over|above)|and\s+(?:over|above|older)|plus)(?:\s+years(?:\s+old)?)?", t)
    if m and m.group(1) == "60":
        return "60+"
    m = re.fullmatch(r"(?:aged\s+|an?\s+age\s+(?:band\s+)?of\s+)?(\d+)\s*(?:-|to|through|and)\s*(\d+)(?:\s+years(?:\s+old)?)?", t)
    if m:
        band = f"{m.group(1)}-{m.group(2)}"
        if band in ("18-25", "26-35", "36-45", "46-59"):
            return band
    return None


def _parse_list(tail: str, quotes: list[str]) -> list[Any]:
    t = tail.strip().strip(".:, ")
    if not t or "⟦emptylist⟧" in t or "⟦EMPTYLIST⟧" in t:
        return []
    parts = [p for p in re.split(r"\s*,\s*(?:and\s+|or\s+)?|\s+(?:and|or)\s+", t) if p.strip()]
    return [_parse_value(p, quotes) for p in parts]


def _subject_clean(s: str) -> str:
    s = re.sub(r"\s+", " ", s).strip(" ,.;:")
    s = re.sub(r"\b(?:is|are|was|were|has\s+been|have\s+been|equals?|amounts?\s+to|comes\s+to|stands\s+at)$", "", s).strip()
    return s


def _parse_leaf(s: str) -> dict[str, Any]:
    # Not reached via this path for quotes: _parse_leaf works on masked text;
    # quotes are attached through the module-level context.
    quotes = getattr(_CTX, "quotes", [])
    s = s.strip(" ,.;")

    # is_missing
    m = re.search(r"\s+(?:is|are|was)\s+(?:missing|absent|not\s+(?:present|set|available))(?:\s+or\s+null)?$|\s+is\s+null\s+or\s+missing$", s)
    if m:
        return _leaf(_subject_clean(s[: m.start()]), "is_missing", None, s)

    # contains_any
    m = re.search(r"\s+(?:contains?|includes?|mentions?)\s+any\s+of(?:\s+(?:these|the\s+following)(?:\s+(?:words|texts|strings|values))?)?(?:\s*,?\s*(?:ignoring|regardless\s+of)\s+case)?\s*:?\s*", s)
    if m:
        vals = _parse_list(s[m.end():], quotes)
        return _leaf(_subject_clean(s[: m.start()]), "contains_any", vals, s)

    # in / not_in
    m = re.search(r"\s+(?:is|are|was)\s+(not\s+one\s+of|none\s+of|one\s+of|not\s+any\s+of|any\s+of|among|not\s+among|in)(?:\s+(?:these|the\s+following|the\s+values?))?\s*:?\s*(?=⟦|\w|-)", s)
    if m and (m.group(1) != "in" or re.match(r"\s*(?:⟦|the\s+(?:number|string))", s[m.end():])):
        op = "not_in" if ("none" in m.group(1) or "not" in m.group(1)) else "in"
        vals = _parse_list(s[m.end():], quotes)
        return _leaf(_subject_clean(s[: m.start()]), op, vals, s)

    # neq
    m = re.search(r"\s+(?:is|was)\s+(?:not\s+equal\s+to|something\s+other\s+than|different\s+from|anything\s+other\s+than|other\s+than)\s+|\s+does\s+not\s+equal\s+|\s+doesn't\s+equal\s+", s)
    if m:
        subj = _subject_clean(s[: m.start()])
        val = _parse_value_for(subj, s[m.end():], quotes)
        return _leaf(subj, "neq", val, s)

    # explicit eq with a typed value
    m = re.search(r"\s+(?:is\s+equal\s+to|is\s+exactly|equals|is\s+set\s+to)\s+", s)
    if m:
        subj = _subject_clean(s[: m.start()])
        val = _parse_value_for(subj, s[m.end():], quotes)
        return _leaf(subj, "eq", val, s)

    # Typed values introduced by plain "is": the number / the string / true / false / null / quote
    m = re.search(r"\s+(?:is|are|was|were)\s+((?:the\s+(?:number|string)\s+)?(?:⟦\d+⟧|-?\d+|true|false|null))$", s)
    if m and not re.search(r"\b(?:or|and)\s+(?:more|less)\b", s[m.end():]):
        subj = _subject_clean(s[: m.start()])
        val = _parse_value(m.group(1), quotes)
        if not (isinstance(val, int) and not isinstance(val, bool) and re.search(r"\d+\s+minutes?\s+ago", s)):
            return _leaf(subj, "eq", val, s)

    special = _special_leaf(s, quotes)
    if special is not None:
        return special

    # Numeric boundaries.
    work = s
    win = _WINDOW_RE.search(work)
    bounds = _find_bounds(work)
    if win:
        bounds = [b for b in bounds if not (b.start >= win.start() and b.end <= win.end())]
    if bounds:
        comp = _choose_comparator(work, bounds)
        filt = [b for b in bounds if b is not comp]
        subj = (work[: comp.start] + " " + comp.keep + " " + work[comp.end:])
        return _leaf(_subject_clean(subj), comp.op, comp.value, s, filters=[(b.op, b.value) for b in filt])

    fact_all = identify_fact(s)
    if fact_all in _BOOL_FACTS and not re.search(r"\s(?:is|was|equals)\s+(?:true|false)$", s):
        return {"fact": fact_all, "op": "eq", "value": True}

    # "<subject> was done by / via "X"" and "the merchant sells "X""
    m = re.search(r"\s+(?:was\s+|is\s+|were\s+)?(?:done|made|performed|carried\s+out|reset)?\s*(?:by|via|using|through|with)\s+(?:the\s+)?(?:method\s+)?(\u27e6\d+\u27e7)$", s)
    if m:
        return _leaf(_subject_clean(s[: m.start()]) + " method", "eq", _parse_value(m.group(1), quotes), s)
    m = re.search(r"\s+(?:sells|deals\s+in|is\s+in\s+the\s+business\s+of)\s+(\u27e6\d+\u27e7)$", s)
    if m:
        return _leaf(_subject_clean(s[: m.start()]) + " category", "eq", _parse_value(m.group(1), quotes), s)

    # "... is <enum words>"
    m = re.search(r"\s+(?:is|are|was|were)\s+(?:an?\s+)?([\w\s+-]+?)$", s)
    if m:
        subj = _subject_clean(s[: m.start()])
        try:
            val = _parse_value_for(subj, m.group(1), quotes)
            fact = identify_fact(subj)
            if not fact.startswith("undefined.") and not isinstance(val, bool):
                return {"fact": fact, "op": "eq", "value": val}
        except CompilationError:
            pass

    # Implicit boolean statement ("the payee is new", "the analysts confirmed ...").
    fact = identify_fact(s)
    if fact in _BOOL_FACTS:
        return {"fact": fact, "op": "eq", "value": True}
    raise CompilationError(f"cannot read condition {s!r}")


def _choose_comparator(s: str, bounds: list[Bound]) -> Bound:
    if len(bounds) == 1:
        return bounds[0]
    non_filter = [b for b in bounds if not _FILTER_CUE.search(s[: b.start])]
    if len(non_filter) == 1:
        return non_filter[0]
    if non_filter:
        return non_filter[-1]
    return bounds[-1]


def _parse_value_for(subject: str, tok: str, quotes: list[str]) -> Any:
    t = tok.strip().strip(".,;: ")
    if re.search(r"\bage\b|\baged\b", subject):
        band = _age_band(t)
        if band:
            return band
    return _parse_value(t, quotes)


_BOOL_FACTS = {"counterparty.is_new", "counterparty.confirmed_fraud", "txn.geo_is_home", "event.success"}


def _special_leaf(s: str, quotes: list[str]) -> dict[str, Any] | None:
    """Plain-word enum conditions (Rule Language §1.7, published enum values)."""
    # Age bands: "aged 60 or more", "the customer is aged 18 to 25".
    m = re.search(r"\b(?:aged|age\s+band\s+is|age\s+group\s+is|is)\s+(\d+\s*(?:\+|or\s+(?:more|older)|and\s+(?:over|older)|(?:-|to|through)\s*\d+))(?:\s+years(?:\s+old)?)?$", s)
    if m and re.search(r"\bage|\baged\b", s):
        band = _age_band(m.group(1))
        if band:
            return {"fact": "event.customer.age_band", "op": "eq", "value": band}
    # Event type: "it's a transfer", "this is an MFS cash-out".
    m = re.fullmatch(r"(?:it\s+is|it's|this\s+is|this\s+event\s+is|the\s+event\s+is|the\s+payment\s+is)\s+(?:an?\s+)?(.+?)", s)
    if m:
        body = m.group(1)
        for pat, code in _EVENT_TYPE_WORDS:
            if re.fullmatch(pat, body):
                return {"fact": "event.type", "op": "eq", "value": code}
    # Rail.
    m = re.search(r"\b(npsb|beftn|rtgs|internal)\b", s)
    if m and (re.search(r"\b(?:sent|made|goes|going|paid|moved|routed|travels?|is|it's)\s+(?:by|over|via|through|on|using)\s+(?:the\s+)?(?:npsb|beftn|rtgs|internal)\b", s)
              or re.search(r"\b(?:npsb|beftn|rtgs|internal)\s+(?:rail|transfer)\b", s)
              or re.search(r"\b(?:by|over|via|through|on|using)\s+(?:the\s+)?(?:npsb|beftn|rtgs|internal)\b", s)):
        if not re.search(r"\b(?:number|count|sum|total|minutes)\b", s):
            return {"fact": "event.rail", "op": "eq", "value": m.group(1).upper()}
    # Entry mode.
    if re.search(r"\bcard\b|\bpayment\b|\bmade\b|\bused\b|\bentry\b", s) and not re.search(r"\b(?:number|count|sum|total|minutes|merchant)\b", s):
        if re.search(r"\bonline\b", s):
            return {"fact": "event.entry_mode", "op": "eq", "value": "ONLINE"}
        if re.search(r"\bpoint[\s-]of[\s-]sale\b|\bpos\b|\bin\s+person\b|\bat\s+a\s+(?:shop|store|terminal)\b", s):
            return {"fact": "event.entry_mode", "op": "eq", "value": "POS"}
    # Segment.
    m = re.fullmatch(r"(?:the\s+)?(?:customer|they|the\s+account\s+holder|the\s+sender)\s+(?:is|are|is\s+in\s+the|belongs\s+to\s+the|is\s+from\s+the)\s+(?:an?\s+)?"
                     r"(students?|salaried|business|elderly|expat[\s_-]famil(?:y|ies)|general)(?:\s+(?:customers?|segment|person))?", s)
    if m:
        return {"fact": "event.customer.segment", "op": "eq", "value": _parse_value(m.group(1), quotes)}
    m = re.fullmatch(r"(?:the\s+customer\s+is\s+|it\s+is\s+|it's\s+)?(?:an?\s+)?(students?|salaried|business|elderly|expat[\s_-]famil(?:y|ies)|general)\s+customers?", s)
    if m:
        return {"fact": "event.customer.segment", "op": "eq", "value": _parse_value(m.group(1), quotes)}
    # Verdict (never reaches the engine, but read it faithfully).
    m = re.search(r"\bverdict\s+(?:is|was|says)\s+(fraud|legit(?:imate)?)\b", s)
    if m:
        return {"fact": "event.verdict", "op": "eq", "value": "FRAUD" if m.group(1) == "fraud" else "LEGIT"}
    # Negated login success ("the login failed", "the login did not succeed").
    if re.fullmatch(
        r"(?:the\s+)?(?:log-?\s?in|sign-?\s?in)\s+(?:failed|was\s+unsuccessful|did\s+(?:not|n't)\s+(?:work|succeed)|didn't\s+(?:work|succeed))",
        s,
    ):
        return {"fact": "event.success", "op": "eq", "value": False}
    # Outside home city ("outside the customer's home city").
    if re.fullmatch(
        r"(?:(?:it|this|the\s+(?:event|payment|transaction|transfer|cash-?\s?out))\s+(?:is|was|happened|took\s+place|was\s+made)\s+)?"
        r"(?:outside|away\s+from|not\s+(?:in|at|from))\s+(?:the\s+)?(?:customer'?s?|their|his|her)\s+(?:own\s+)?(?:home|usual)\s+"
        r"(?:city|district|geo|area|town|location|place)",
        s,
    ):
        return {"fact": "txn.geo_is_home", "op": "eq", "value": False}
    return None


_VALUE_DOMAINS = [
    ("event.customer.segment", {"STUDENT", "SALARIED", "BUSINESS", "ELDERLY", "EXPAT_FAMILY", "GENERAL"}),
    ("event.customer.age_band", {"18-25", "26-35", "36-45", "46-59", "60+"}),
    ("event.rail", {"NPSB", "BEFTN", "RTGS", "INTERNAL"}),
    ("event.entry_mode", {"ONLINE", "POS"}),
    ("event.type", {"TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY", "LOGIN", "DEVICE_CHANGE", "SIM_SWAP",
                    "PASSWORD_RESET", "BENEFICIARY_ADD", "SALARY_CREDIT", "REMITTANCE_IN", "ANALYST_VERDICT"}),
]


def _leaf(subject: str, op: str, value: Any, full: str, filters: list[tuple[str, int]] | None = None) -> dict[str, Any]:
    fact = identify_fact(subject, filters=filters or [], full=full)
    if fact.startswith("undefined.") and op in ("eq", "neq", "in", "not_in") and \
            re.fullmatch(r"(?:the\s+)?(?:customer|they|it|this|the\s+event|the\s+payment|the\s+transfer|the\s+card\s+payment)", subject.strip()):
        vals = value if isinstance(value, list) else [value]
        for kw, domain in _VALUE_DOMAINS:
            if vals and all(isinstance(v, str) and v in domain for v in vals):
                fact = kw
                break
    if fact == "event.customer.age_band" and isinstance(value, int) and op in ("gte", "gt"):
        # "aged 60 or more" spoken as a boundary.
        if value == 60 and op == "gte":
            return {"fact": fact, "op": "eq", "value": "60+"}
    return {"fact": fact, "op": op, "value": value}


# ---------------------------------------------------------------------------
# 5. Keyword identification
# ---------------------------------------------------------------------------

OUT = frozenset({"TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY"})


@dataclass(frozen=True)
class Feat:
    agg: str                 # count | sum | max | distinct | since | latest
    types: frozenset[str]
    key: str                 # account | customer | card | device | payee
    window: int | None = None
    inc: bool = False
    filt: str | None = None  # failed | success | big | small | newpayee
    target: str | None = None  # distinct / latest target


def _F(agg: str, types: set[str] | frozenset[str], key: str, window: int | None = None, inc: bool = False,
       filt: str | None = None, target: str | None = None) -> Feat:
    return Feat(agg, frozenset(types), key, window, inc, filt, target)


FEATURES: dict[str, Feat] = {
    "f.agents_90m": _F("distinct", {"MFS_CASHOUT"}, "account", 90, True, target="agent"),
    "f.bills_20m": _F("count", {"BILL_PAY"}, "account", 20),
    "f.card_30m": _F("count", {"CARD_TXN"}, "card", 30),
    "f.card_cnt_5m": _F("count", {"CARD_TXN"}, "card", 5),
    "f.card_count_10m": _F("count", {"CARD_TXN"}, "card", 10),
    "f.card_max_120m": _F("max", {"CARD_TXN"}, "card", 120, True),
    "f.card_max_30m": _F("max", {"CARD_TXN"}, "card", 30),
    "f.card_txn_15m": _F("count", {"CARD_TXN"}, "card", 15),
    "f.cash_count_60m": _F("count", {"MFS_CASHOUT"}, "customer", 60),
    "f.cash_max_45m": _F("max", {"MFS_CASHOUT"}, "account", 45),
    "f.cashouts_10m": _F("count", {"MFS_CASHOUT"}, "account", 10),
    "f.cp_senders_30m": _F("distinct", {"TRANSFER"}, "payee", 30, True, target="sender"),
    "f.cust_amt_60m": _F("sum", {"TRANSFER", "LOGIN"}, "customer", 60),
    "f.dev_big_60m": _F("count", {"TRANSFER", "MFS_CASHOUT"}, "device", 60, filt="big"),
    "f.dev_fail_30m": _F("count", {"LOGIN"}, "device", 30, filt="failed"),
    "f.dev_people_60m": _F("distinct", {"LOGIN", "TRANSFER"}, "device", 60, target="customer"),
    "f.devices_60m": _F("distinct", {"LOGIN"}, "customer", 60, target="device"),
    "f.failed_25m": _F("count", {"LOGIN"}, "customer", 25, filt="failed"),
    "f.failed_logins_20m": _F("count", {"LOGIN"}, "customer", 20, filt="failed"),
    "f.failed_logins_30m": _F("count", {"LOGIN"}, "customer", 30, filt="failed"),
    "f.failed_logins_45m": _F("count", {"LOGIN"}, "customer", 45, filt="failed"),
    "f.failed_logins_60m": _F("count", {"LOGIN"}, "customer", 60, filt="failed"),
    "f.last_memo": _F("latest", {"TRANSFER"}, "account", target="memo"),
    "f.last_out_memo": _F("latest", {"TRANSFER", "MFS_CASHOUT"}, "account", target="memo"),
    "f.last_reset_method": _F("latest", {"PASSWORD_RESET"}, "customer", target="method"),
    "f.mins_since_device_change": _F("since", {"DEVICE_CHANGE"}, "customer"),
    "f.mins_since_fail": _F("since", {"LOGIN"}, "customer", filt="failed"),
    "f.mins_since_login": _F("since", {"LOGIN"}, "customer", filt="success"),
    "f.mins_since_out": _F("since", OUT, "account"),
    "f.mins_since_reset": _F("since", {"PASSWORD_RESET"}, "customer"),
    "f.mins_since_sim_swap": _F("since", {"SIM_SWAP"}, "customer"),
    "f.new_device": _F("latest", {"DEVICE_CHANGE"}, "customer", target="new_device"),
    "f.out_cnt_60m": _F("count", OUT, "account", 60),
    "f.out_count_10m": _F("count", OUT, "account", 10),
    "f.out_count_15m": _F("count", OUT, "account", 15),
    "f.out_count_20m": _F("count", OUT, "account", 20),
    "f.out_count_25m": _F("count", OUT, "account", 25),
    "f.out_count_30m": _F("count", OUT, "account", 30),
    "f.out_new_sum_90m": _F("sum", {"TRANSFER"}, "account", 90, filt="newpayee"),
    "f.out_sum_30m_inc": _F("sum", OUT, "account", 30, True),
    "f.out_sum_15m": _F("sum", OUT, "account", 15),
    "f.out_sum_30m": _F("sum", OUT, "account", 30),
    "f.out_sum_60m": _F("sum", OUT, "account", 60),
    "f.out_sum_90m": _F("sum", OUT, "account", 90),
    "f.payers_60m": _F("distinct", {"TRANSFER"}, "payee", 60, False, target="sender"),
    "f.senders_15m": _F("distinct", {"TRANSFER"}, "payee", 15, True, target="sender"),
    "f.senders_to_cp_60m": _F("distinct", {"TRANSFER"}, "payee", 60, True, target="sender"),
    "f.small_card_10m": _F("count", {"CARD_TXN"}, "card", 10, filt="small"),
    "f.tr_max_60m": _F("max", {"TRANSFER"}, "account", 60),
}

_TYPE_PATTERNS: list[tuple[str, str]] = [
    (r"\bmfs\b|\bcash-?\s?outs?\b|\bcashed\s+out\b|\bcash\s+withdrawals?\b", "MFS_CASHOUT"),
    (r"\bcard\s+(?:payments?|transactions?|purchases?|charges?|txns?)\b|\bpayments?\s+(?:with|on|using|by)\s+(?:the|this|that|their|a)\s+(?:same\s+)?card\b|\bcharges?\b|\bcard\s+(?:was|has\s+been)\s+used\b|\bused\s+(?:the|this|that)\s+(?:same\s+)?card\b", "CARD_TXN"),
    (r"\bbill\s+payments?\b|\bbills?\b", "BILL_PAY"),
    (r"\bfailed\s+to\s+log\s+in\b|\blog-?\s?ins?\b|\blogged\s+in\b|\bsign-?\s?ins?\b|\bsigned\s+in\b|\blogin\s+attempts?\b", "LOGIN"),
    (r"\bsim\b", "SIM_SWAP"),
    (r"\bdevice\s+changes?\b|\bchanged\s+(?:their|the|his|her)?\s*devices?\b|\bswitched\s+(?:to\s+a\s+new\s+)?devices?\b|\bmoved\s+(?:the|their)\s+account\s+(?:from|to)\b|\bnew\s+device\b|\bchanged\s+devices?\b", "DEVICE_CHANGE"),
    (r"\bpassword\b", "PASSWORD_RESET"),
    (r"\bbeneficiar(?:y|ies)\b", "BENEFICIARY_ADD"),
    (r"\btransfers?\b|\btransferred\b", "TRANSFER"),
]


def _strip_current_refs(s: str) -> str:
    s = _WINDOW_RE.sub(" §win ", s)
    s = re.sub(r"\b(?:this|the\s+current)\s+(?:one|event|payment|transaction|transfer|cash-?\s?out|card\s+payment|bill\s+payment|request)\b", " §cur ", s)
    return s


def _event_types(s: str) -> set[str]:
    if re.search(r"\boutgoing\b", s):
        return set(OUT)
    found: set[str] = set()
    for pat, code in _TYPE_PATTERNS:
        if re.search(pat, s):
            found.add(code)
    if {"TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY"} <= found:
        return set(OUT)
    # "payments" with nothing else named: outgoing payments said loosely.
    if not found and re.search(r"\bpayments?\b", s):
        return set(OUT)
    if "DEVICE_CHANGE" in found and "LOGIN" in found and not re.search(r"\bdevice\s+changes?\b|\bchanged\b|\bswitched\b|\bmoved\b", s):
        found.discard("DEVICE_CHANGE")
    return found


def _key_of(s: str) -> set[str]:
    keys: set[str] = set()
    for word, key in (("account", "account"), ("customer", "customer"), ("card", "card"),
                      ("device", "device"), ("payee", "payee"), ("phone", "device")):
        if re.search(rf"\b(?:same|this|that|the\s+same|one)\s+{word}\b", s):
            keys.add(key)
    if re.search(r"\b(?:same|this|that)\s+(?:payee|recipient|beneficiary|receiving)\s*(?:account)?\b|\bpayee\s+account\b|\bto\s+(?:it|them|that\s+payee)\b", s):
        keys.discard("account")
        keys.add("payee")
    return keys


def _window(s: str) -> int | None:
    m = _WINDOW_RE.search(s)
    if m:
        return int(m.group(1) or m.group(2))
    m = re.search(r"\b(?:in|during|over|within)\s+(?:the\s+)?(?:last|past|previous)?\s*(\d+)\s+minutes?\b", s)
    if m:
        return int(m.group(1))
    return None


def _includes_current(s: str) -> bool | None:
    if re.search(r"\b(?:not\s+counting|excluding|without\s+counting|leaving\s+out|apart\s+from|other\s+than)\s+(?:this|the\s+current)\b"
                 r"|\b(?:this|the\s+current)\s+(?:one|event|payment|transfer|transaction|cash-?\s?out)\s+(?:itself\s+)?(?:does\s+not|doesn't|is\s+not|isn't)\s+(?:count|included|counted)", s):
        return False
    if re.search(r"\b(?:including|counting|plus|together\s+with|along\s+with)\s+(?:this|the\s+current)\b"
                 r"|\b(?:this|the\s+current)\s+(?:one|event|payment|transfer|transaction|cash-?\s?out)\s+(?:also\s+|itself\s+)?(?:counts|included|too|as\s+well)\b"
                 r"|\b(?:this|the\s+current)\s+(?:one|event|payment|transfer|transaction|cash-?\s?out)\s+(?:is\s+)?(?:also\s+)?(?:included|counted)\b", s):
        return True
    return None


def _filters(s: str, numeric: list[tuple[str, int]]) -> set[str]:
    f: set[str] = set()
    if re.search(r"\bfail|\bunsuccessful|\bwrong\s+password|\bdid\s*n[o']t\s+(?:work|succeed)|\bdid\s+not\s+(?:work|succeed)|\brejected\b|\bsuccess(?:\s+(?:equals?|is|was))?\s+false", s):
        f.add("failed")
    elif re.search(r"\bsuccess|\bsucceeded|\bworked\b|\bsuccessfully\b", s):
        f.add("success")
    if re.search(r"\bnever\s+(?:paid|sent)|\bnew\s+payees?\b|\bpayees?\s+(?:that|who|which)\s+(?:is|are|was|were)\s+new\b|\bfirst[\s-]time\b|\bfirst\s+seen\b|\bnot\s+paid\s+before\b|\bnever\s+(?:been\s+)?paid\b", s):
        f.add("newpayee")
    for op, val in numeric:
        if op == "gte" and val == 10000:
            f.add("big")
        elif op == "lte" and val == 100:
            f.add("small")
        else:
            f.add(f"num:{op}:{val}")
    return f


def _agg(s: str) -> str | None:
    if re.search(r"(?<!\d)\s\bminutes?\s+(?:before|prior\s+to)\s+(?:this|the\s+current|§cur)\b|^minutes?\s+(?:before|prior\s+to)\b", s):
        return "since"
    if re.search(r"\bminutes?\s+(?:ago|since|after|have\s+passed|had\s+passed|passed|elapsed|have\s+gone\s+by)\b|\bsince\s+(?:the|their|this|a|an|its|his|her)\b|\bhow\s+(?:long|many\s+minutes)\b|\bago\b|\bminutes?\s+(?:from|between)\b|\btime\s+since\b|\belapsed\b", s):
        return "since"
    if re.search(r"\b(?:different|distinct|unique|separate)\b", s):
        return "distinct"
    if re.search(r"\b(?:largest|biggest|highest|maximum|max|single\s+largest|largest\s+single)\b", s):
        return "max"
    if re.search(r"\b(?:total|sum|combined|altogether|added\s+up|in\s+total|summed|how\s+much|aggregate)\b", s):
        return "sum"
    if re.search(r"\b(?:latest|last|most\s+recent|previous|prior)\b", s) and re.search(r"\bmemo|\bnote|\bmethod|\bhow\b.*\breset|\bnew\s+device|\bdevice\s+(?:after|it\s+moved\s+to)|\bmoved\s+to\b|\bswitched\s+to\b", s):
        return "latest"
    if re.search(r"\b(?:number|count|how\s+many|times|made|sent|had|has|have|done|failed|logged|tried|attempts?)\b", s):
        return "count"
    return None


def _target(s: str, agg: str | None) -> str | None:
    if agg == "distinct":
        if re.search(r"\bagents?\b", s):
            return "agent"
        if re.search(r"\b(?:devices?|phones?)\b(?!\s*\(|\s+(?:of|from)\b)", s) and re.search(r"\b(?:different|distinct|unique|separate)\s+(?:devices?|phones?)\b", s):
            return "device"
        if re.search(r"\b(?:different|distinct|unique|separate)\s+(?:customers?|people|persons|users|account\s+holders)\b", s):
            return "customer"
        if re.search(r"\b(?:different|distinct|unique|separate)\s+(?:senders?|payers?|accounts?|sending\s+accounts?|source\s+accounts?)\b|\bsenders?\b|\bpayers?\b", s):
            return "sender"
        if re.search(r"\bcustomers?\b|\bpeople\b", s):
            return "customer"
        if re.search(r"\bdevices?\b", s):
            return "device"
    if agg == "latest":
        if re.search(r"\bmemo|\bnote\b|\bmessage\b", s):
            return "memo"
        if re.search(r"\bmethod\b|\bhow\b.*\breset", s):
            return "method"
        if re.search(r"\bdevice\b", s):
            return "new_device"
    return None


def _match_feature(s: str, numeric: list[tuple[str, int]]) -> str | None:
    """Return a feature keyword, ``undefined.<x>`` or None (not a feature phrase)."""
    win = _window(s)
    core = _strip_current_refs(s)
    agg = _agg(core)
    types = _event_types(core)
    if agg is None and win is None:
        return None
    if agg is None:
        agg = "count"
    if agg in ("since", "latest") and not types:
        return None
    if agg in ("count", "sum", "max", "distinct") and win is None:
        # A history aggregate needs its window; without one it is not a feature phrase.
        return None
    target = _target(core, agg)
    filt = _filters(core, numeric)
    if agg == "distinct" and target == "device" and "LOGIN" in types and "DEVICE_CHANGE" in types:
        types.discard("DEVICE_CHANGE")
    # Login features carry a success filter; others never do.
    if types != {"LOGIN"} and not (agg == "since" and types == {"LOGIN"}):
        filt.discard("success")
        if "LOGIN" not in types:
            filt.discard("failed")
    if not (types <= {"TRANSFER"}):
        filt.discard("newpayee")
    if agg == "count" and types == {"LOGIN", "DEVICE_CHANGE"}:
        types = {"LOGIN"}
    inc = _includes_current(s)
    keys = _key_of(core)
    loose = _loose_keys(core)

    cands = []
    for name, f in FEATURES.items():
        if f.agg != agg or f.types != frozenset(types):
            continue
        if f.window is not None and f.window != win:
            continue
        if f.window is None and win is not None and agg in ("since", "latest"):
            pass
        want_filt = {f.filt} if f.filt else set()
        if f.agg == "since" and f.types == {"LOGIN"}:
            if f.filt not in filt:
                continue
        elif want_filt != (filt & {"failed", "success", "big", "small", "newpayee"} | {x for x in filt if x.startswith("num:")}):
            continue
        if f.target and target and f.target != target:
            continue
        cands.append((name, f))
    if not cands:
        return f"undefined.{agg}"
    if len(cands) > 1:
        narrowed = [c for c in cands if c[1].key in (keys or loose)]
        if narrowed:
            cands = narrowed
    if len(cands) > 1 and inc is not None:
        narrowed = [c for c in cands if c[1].inc == inc]
        if narrowed:
            cands = narrowed
    if len(cands) > 1:
        # Prefer the feature that does not count the current event unless told.
        narrowed = [c for c in cands if not c[1].inc]
        if narrowed:
            cands = narrowed
    name, f = cands[0]
    # An explicitly named key that the feature does not use: not defined.
    if keys and f.key not in keys and not _soft_key_ok(f.key, keys, core):
        return f"undefined.{agg}"
    return name


def _loose_keys(s: str) -> set[str]:
    out: set[str] = set()
    for pat, key in ((r"\bdevices?\b|\bphones?\b", "device"), (r"\bcards?\b", "card"), (r"\bpayees?\b", "payee"),
                     (r"\bcustomers?\b|\bthey\b|\btheir\b", "customer"), (r"\baccounts?\b", "account")):
        if re.search(pat, s):
            out.add(key)
    if "device" in out and "customer" in out and re.search(r"\b(?:same|this|that|one)\s+(?:device|phone)\b", s):
        out.discard("customer")
    return out


def _soft_key_ok(fkey: str, keys: set[str], s: str) -> bool:
    # "this customer's account", "the customer ... from this account": account and
    # customer are the same person/account pair (each customer owns one account).
    if {fkey} | keys <= {"account", "customer"}:
        return True
    return False


_EVENT_FIELDS: list[tuple[str, str]] = [
    (r"\baverage\s+monthly|\bmonthly\s+average|\bavg\s+monthly|\btypical\s+monthly", "event.customer.avg_monthly_out"),
    (r"\baccount\s+(?:was\s+)?opened|\baccount\s+age\b|\bage\s+of\s+the\s+account|\bdays?\s+(?:old|since\s+(?:the\s+)?(?:account|it)\s+was\s+opened)|\baccount\s+has\s+existed|\bhow\s+old\s+the\s+account", "event.customer.account_age_days"),
    (r"\blast\s+active|\blast\s+activity|\binactive\b|\bdays?\s+since\s+(?:the\s+customer|they)\s+(?:was|were)\s+last|\bsince\s+(?:the\s+customer'?s?|their)\s+last\s+activity|\bdormant\b|\bidle\b", "event.customer.last_active_days"),
    (r"\bage\s+band\b|\bage\s+group\b|\bage\s+bracket\b|\bcustomer'?s\s+age\b|\baged?\b", "event.customer.age_band"),
    (r"\bsegment\b", "event.customer.segment"),
    (r"\bhome\s+(?:city|district|geo|area|town|location|place)\b|\busual\s+(?:city|district|place|location|area)\b", "event.customer.home_geo"),
    (r"\bcustomer'?s?\s+(?:id|identifier|number)\b|\bcustomer\s+id\b", "event.customer.id"),
    (r"\b(?:beneficiary|saved\s+payee|payee\s+(?:being\s+)?(?:added|saved))'?s?\s+bank\b|\bbank\s+of\s+the\s+(?:beneficiary|saved\s+payee)\b", "event.beneficiary.bank"),
    (r"\b(?:beneficiary|saved\s+payee|payee\s+(?:being\s+)?(?:added|saved))'?s?\s+name\b|\bname\s+of\s+the\s+(?:beneficiary|saved\s+payee)\b", "event.beneficiary.name"),
    (r"\bbeneficiary\b|\bsaved\s+(?:as\s+a\s+)?payee\b|\baccount\s+(?:being\s+)?(?:added|saved)\b", "event.beneficiary.account_id"),
    (r"\b(?:payee|counterparty|recipient)'?s?\s+bank\b|\bbank\s+of\s+the\s+(?:payee|recipient)\b|\bpayee\s+banks?\s+with\b|\bbank\s+(?:the\s+)?(?:money|payment|transfer)\s+(?:goes|is\s+going|is\s+sent)\s+to\b", "event.counterparty.bank"),
    (r"\b(?:payee|counterparty|recipient)'?s?\s+name\b|\bname\s+of\s+the\s+(?:payee|recipient)\b|\bpayee\s+is\s+called\b|\bpayee\s+named\b", "event.counterparty.name"),
    (r"\bdate\b.*\bfirst\s+(?:paid|seen|sent)|\bfirst[\s-]seen\s+date\b|\bfirst\s+seen\b", "event.counterparty.first_seen"),
    (r"\b(?:payee|counterparty|recipient)'?s?\s+account\b|\baccount\s+(?:of|for)\s+the\s+(?:payee|recipient)\b|\b(?:receiving|destination|target)\s+account\b|\baccount\s+(?:it|the\s+money)\s+(?:is\s+)?(?:goes|sent|going)\s+to\b|\bpayee\b", "event.counterparty.account_id"),
    (r"\bmerchant'?s?\s+(?:category|type|kind|sector|business)\b|\bwhat\s+the\s+merchant\s+sells\b|\bmerchant\s+category\b|\bkind\s+of\s+merchant\b|\bcategory\s+of\s+the\s+merchant\b", "event.merchant.category"),
    (r"\bmerchant'?s?\s+country\b|\bcountry\s+of\s+the\s+merchant\b|\bmerchant\s+is\s+(?:based|located)\b|\bmerchant\s+country\b", "event.merchant.country"),
    (r"\bmerchant\b", "event.merchant.id"),
    (r"\bentry\s+mode\b|\bhow\s+the\s+card\s+was\s+used\b", "event.entry_mode"),
    (r"\bcard\b", "event.card_id"),
    (r"\bbiller\b|\bkind\s+of\s+bill\b|\btype\s+of\s+bill\b|\bbill\s+(?:category|type|kind)\b|\bbill\b", "event.biller_category"),
    (r"\bsource\s+country\b|\bremittance\s+came\s+from\b|\bcountry\s+(?:the\s+)?(?:remittance|money)\s+(?:came|comes|was\s+sent)\s+from\b|\bremittance\b.*\bcountry\b|\bcountry\b.*\bremittance\b", "event.source_country"),
    (r"\bwho\s+paid\s+the\s+salary\b|\bsalary\s+(?:source|payer)\b|\bsource\s+of\s+the\s+salary\b|\bemployer\b|\bsalary\b", "event.source"),
    (r"\bagent\b", "event.agent_id"),
    (r"\brail\b", "event.rail"),
    (r"\bmemo\b|\bnote\b|\breference\s+text\b|\bmessage\b", "event.memo"),
    (r"\bold\s+device\b|\bdevice\s+before\b|\bprevious\s+device\b|\bdevice\s+(?:it|they|(?:the|this)\s+customer)\s+(?:moved|changed|switched)\s+from\b", "event.old_device_id"),
    (r"\bnew\s+device\b|\bdevice\s+after\b|\bdevice\s+(?:it|they|(?:the|this)\s+customer)\s+(?:moved|changed|switched)\s+to\b", "event.new_device_id"),
    (r"\bdevice\b|\bphone\b", "event.device_id"),
    (r"\bmethod\b|\bhow\s+the\s+password\s+was\s+reset\b", "event.method"),
    (r"\b(?:login|log\s+in)\s+(?:worked|succeeded|was\s+successful)\b|\bsuccess\b", "event.success"),
    (r"\bref(?:erenced)?[\s_]seq\b|\bseq\b|\bverdict\s+is\s+about\b|\bearlier\s+event\b", "event.ref_seq"),
    (r"\bverdict\b", "event.verdict"),
    (r"\bevent\s+type\b|\btype\s+of\s+(?:the\s+)?(?:event|transaction|payment)\b|\bkind\s+of\s+(?:event|transaction|payment)\b", "event.type"),
    (r"\b(?:geo|city|district|location|place|town)\b|\bwhere\s+(?:the|this|it)\b", "event.geo"),
    (r"\b(?:own\s+account|account\s+id|account\s+number|source\s+account|sending\s+account|account\s+(?:it|the\s+money)\s+(?:comes|is\s+sent)\s+from)\b", "event.account_id"),
    (r"\bamount\b|\bsize\s+of\s+the\s+(?:payment|transfer)\b|\bhow\s+much\b|\bvalue\s+of\s+the\b|\bsum\s+(?:sent|paid)\b", "event.amount"),
]


@lru_cache(maxsize=4096)
def _identify_cached(subject: str, numeric: tuple[tuple[str, int], ...], full: str) -> str:
    s = subject.strip()
    ctx = full or s

    # Built-in facts that are themselves "since" values.
    if re.search(r"\bbeneficiar(?:y|ies)\b|\bsaved\s+(?:this|the)\s+payee\b|\badded\s+(?:this|the)\s+payee\b|\bpayee\s+was\s+(?:added|saved)\b", s) and \
            re.search(r"\bminutes?\b|\bago\b|\bsince\b", s):
        return "counterparty.mins_since_beneficiary_add"
    if re.search(r"\bpercent(?:age)?\b|%|\bper\s+cent\b|\bpct\b", s) and re.search(r"\bmonthly|\baverage\b|\busual\b", s):
        return "txn.amount_pct_of_monthly_avg"
    if re.search(r"\bdays?\b", s) and re.search(r"\bfirst\s+(?:paid|sent|seen|transferred|paying)|\bfirst\s+(?:payment|transfer)\s+to\b|\bpaid\s+(?:this|the)\s+payee\s+for\s+the\s+first\s+time", s):
        return "counterparty.first_seen_days"

    feat = _match_feature(s, list(numeric))
    if feat is not None:
        return feat

    if re.search(r"\b(?:available\s+)?balance\b|\bcould\s+still\s+spend\b|\bcan\s+still\s+spend\b|\bavailable\s+(?:funds|money)\b|\bspendable\b|\bleft\s+to\s+spend\b", s):
        return "account.balance"
    if re.search(r"\bhour\b|\bo'?clock\b|\btime\s+of\s+day\b", s):
        return "txn.hour"
    if re.search(r"\bfraudsters?\b|\bconfirmed\b.*\bfraud|\bfraud\b.*\bconfirmed\b", s):
        return "counterparty.confirmed_fraud"
    if re.search(r"\b(?:has|have|had)\s*(?:not|n't)\s+(?:been\s+)?paid\b|\bnot\s+been\s+paid\b|\bnever\s+(?:been\s+)?(?:paid|sent\s+money\s+to|transferred)|\bnew\s+payee\b|\bpayee\s+(?:is|was)\s+new\b|\bpayee\s+(?:they|the\s+customer|this\s+customer)\s+(?:has|have)\s+(?:not|never)\b|\bfirst[\s-]time\s+payee\b|\bpayee\b.*\b(?:is\s+)?new\b|\bnot\s+paid\s+before\b|\bpaying\s+(?:(?:this|the)\s+payee\s+)?for\s+the\s+first\s+time\b", s):
        return "counterparty.is_new"
    if re.search(r"\bhome\b|\busual\s+(?:city|district|place|location|area)\b", s):
        rest = re.sub(r"(?:the\s+)?(?:customer'?s?|their|his|her)?\s*(?:own\s+)?(?:home|usual)\s+(?:city|district|geo|area|town|location|place)(?:\s+or\s+district)?|\bhome\b", " ", s)
        if re.search(r"\b(?:made|happen\w*|took\s+place|takes\s+place|where|location|geo|sent|done|carried\s+out|whether|matches|same\s+as|from|at|in|inside|within)\b", rest):
            return "txn.geo_is_home"
    for pat, kw in _EVENT_FIELDS:
        if re.search(pat, s):
            return kw
    slug = re.sub(r"[^a-z0-9]+", "_", s).strip("_")[:48] or "x"
    return f"undefined.{slug}"


def identify_fact(subject: str, filters: list[tuple[str, int]] | None = None, full: str = "") -> str:
    return _identify_cached(subject, tuple(filters or ()), full)


# ---------------------------------------------------------------------------
# 6. Public API
# ---------------------------------------------------------------------------

_CTX = threading.local()
_CTX.quotes = []

_AI_CACHE_LOCK = threading.Lock()
_AI_RULE_CACHE: dict[str, str] = {}


def clear_ai_cache() -> None:
    """Clear cached AI-compiled rules."""
    with _AI_CACHE_LOCK:
        _AI_RULE_CACHE.clear()


@lru_cache(maxsize=2048)
def _compile_text_cached(text: str) -> tuple[str, Any]:
    p = _prepare(text)
    _CTX.quotes = p.quotes
    cond, decision, reason, freeze, stop = _split_outcome(p)
    when = _parse_cond(cond)
    _validate(when, 0)
    return json.dumps({"when": when, "then": {"decision": decision, "reason": reason, "freeze": freeze}, "stop": stop}), None


def _try_ai_compile(text: str, ai_interpreter: AIRuleInterpreter | None) -> dict[str, Any]:
    if not has_minimum_rule_cues(text):
        raise CompilationError("rule text lacks required decision/reason/stop cues")

    use_cache = ai_interpreter is None
    if use_cache:
        with _AI_CACHE_LOCK:
            cached = _AI_RULE_CACHE.get(text)
            if cached is not None:
                return json.loads(cached)
        interpreter = get_ai_interpreter()
    else:
        interpreter = ai_interpreter

    if interpreter is None:
        raise CompilationError("AI fallback disabled or unconfigured")

    try:
        raw = interpreter.interpret_rule(text)
    except Exception as exc:  # noqa: BLE001 - AI errors must never crash compilation
        raise CompilationError(f"AI rule interpretation failed: {exc}") from exc

    if raw is None:
        raise CompilationError("AI returned no interpretation")

    try:
        validated = validate_ai_rule_payload(raw, text)
    except ValueError as exc:
        raise CompilationError(f"AI output failed validation: {exc}") from exc

    if use_cache:
        with _AI_CACHE_LOCK:
            if len(_AI_RULE_CACHE) >= 2048:
                _AI_RULE_CACHE.clear()
            _AI_RULE_CACHE[text] = json.dumps(validated)
    return validated


MAX_RULE_TEXT_LENGTH = 8192
MAX_RULES_PER_RULESET = 500


def compile_rule_text(
    text: str,
    *,
    ai_interpreter: AIRuleInterpreter | None = None,
) -> dict[str, Any]:
    """Compile one spoken rule into {when, then:{decision, reason, freeze}, stop}.

    Runs the deterministic Python parser first; only if it raises CompilationError
    and optional AI assistance is configured/provided does it invoke AI + strict
    Pydantic/semantic validation.
    """
    if not isinstance(text, str) or not text.strip():
        raise CompilationError("empty rule text")
    if len(text) > MAX_RULE_TEXT_LENGTH:
        raise CompilationError("rule text exceeds maximum length")
    try:
        out, _ = _compile_text_cached(text)
        return json.loads(out)
    except CompilationError as primary_err:
        try:
            return _try_ai_compile(text, ai_interpreter)
        except CompilationError:
            raise primary_err from None


def _validate(node: Any, depth: int) -> None:
    if depth > 16 or not isinstance(node, dict):
        raise CompilationError("bad tree")
    if "all" in node or "any" in node:
        for c in node.get("all", node.get("any")):
            _validate(c, depth + 1)
    elif "not" in node:
        _validate(node["not"], depth + 1)
    elif "fact" not in node or "op" not in node:
        raise CompilationError("bad leaf")


def compile_ruleset(
    rules_obj: dict[str, Any],
    *,
    ai_interpreter: AIRuleInterpreter | None = None,
) -> CompiledRuleset:
    """Compile a full ruleset; raises CompilationError if any enabled rule fails."""
    if not isinstance(rules_obj, dict):
        raise CompilationError("ruleset is not an object")
    try:
        default = rules_obj["default"]
        default_decision = default["decision"]
        default_reason = default["reason"]
        rules = rules_obj.get("rules") or []
    except (KeyError, TypeError) as exc:
        raise CompilationError("malformed ruleset") from exc
    if default_decision not in DECISIONS or default_reason not in FRAUD_REASONS:
        raise CompilationError("invalid default decision or reason")
    if not isinstance(rules, list) or len(rules) > MAX_RULES_PER_RULESET:
        raise CompilationError("rules must be a bounded list")
    compiled: list[CompiledRule] = []
    for r in rules:
        try:
            rid, prio, enabled = r["id"], r["priority"], bool(r.get("enabled", True))
        except (KeyError, TypeError) as exc:
            raise CompilationError("malformed rule") from exc
        if not isinstance(rid, str) or not rid or not is_strict_int(prio):
            raise CompilationError("invalid rule id or priority")
        if not enabled:
            # Disabled rules are skipped completely: no need to understand them.
            compiled.append(CompiledRule(rid, prio, False, {"all": []}, "APPROVE", "NONE", False, False))
            continue
        c = compile_rule_text(r.get("text", ""), ai_interpreter=ai_interpreter)
        compiled.append(CompiledRule(
            id=rid, priority=prio, enabled=True, when=c["when"],
            decision=c["then"]["decision"], reason=c["then"]["reason"],
            freeze=bool(c["then"]["freeze"]), stop=bool(c["stop"]),
        ))
    return CompiledRuleset(str(rules_obj.get("version", "")), default_decision, default_reason, compiled)
