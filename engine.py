"""Condition evaluation (Rule Language sections 1.3-1.4)."""
import unicodedata
from features import MISSING, fact_value

SEVERITY = {"APPROVE": 0, "HOLD": 1, "DECLINE": 2}


def _is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def _same_type(a, b):
    if isinstance(a, bool) or isinstance(b, bool):
        return isinstance(a, bool) and isinstance(b, bool)
    if _is_int(a) or isinstance(a, float):
        return _is_int(b) or isinstance(b, float)
    return type(a) is type(b)


def _norm(s):
    return unicodedata.normalize("NFC", s).lower()


def leaf(fv, op, val):
    if op == "is_missing":
        return fv is MISSING
    if fv is MISSING:
        return False
    if op in ("eq", "neq"):
        if not _same_type(fv, val):
            return False
        return (fv == val) if op == "eq" else (fv != val)
    if op in ("gt", "gte", "lt", "lte"):
        if not (_is_int(fv) or isinstance(fv, float)) or not (_is_int(val) or isinstance(val, float)):
            return False
        return {"gt": fv > val, "gte": fv >= val, "lt": fv < val, "lte": fv <= val}[op]
    if op in ("in", "not_in"):
        if not isinstance(val, list):
            return False
        hit = any(_same_type(fv, x) and fv == x for x in val)
        return hit if op == "in" else not hit
    if op == "contains_any":
        if not isinstance(fv, str) or not isinstance(val, list):
            return False
        f = _norm(fv)
        return any(isinstance(x, str) and _norm(x) in f for x in val)
    return False


def evaluate(cond, get):
    if not isinstance(cond, dict):
        return False
    if "all" in cond:
        return all(evaluate(c, get) for c in cond["all"])
    if "any" in cond:
        return any(evaluate(c, get) for c in cond["any"])
    if "not" in cond:
        return not evaluate(cond["not"], get)
    return leaf(get(cond.get("fact")), cond.get("op"), cond.get("value"))


def facts_read(cond, out):
    if not isinstance(cond, dict):
        return
    for k in ("all", "any"):
        if k in cond:
            for c in cond[k]:
                facts_read(c, out)
            return
    if "not" in cond:
        facts_read(cond["not"], out)
        return
    f = cond.get("fact")
    if isinstance(f, str) and f not in out:
        out.append(f)


def run_rules(ruleset, ev, ctx):
    """ruleset: {"default":{...}, "rules":[compiled rules with priority/enabled]}.
    Returns decision, reason_codes, matched, freeze, facts."""
    rules = [r for r in ruleset.get("rules", []) if r.get("enabled", True)]
    rules.sort(key=lambda r: (r["priority"], r["id"]))

    cache = {}

    def get(name):
        if name not in cache:
            cache[name] = fact_value(name, ev, ctx)
        return cache[name]

    # facts every enabled rule reads (not event.*)
    names = []
    for r in rules:
        facts_read(r.get("when"), names)
    facts = {}
    for n in names:
        if n.startswith("event."):
            continue
        v = get(n)
        facts[n] = None if v is MISSING else v

    matched = []
    for r in rules:
        if evaluate(r.get("when"), get):
            matched.append(r)
            if r.get("stop"):
                break

    if not matched:
        d = ruleset.get("default") or {"decision": "APPROVE", "reason": "NONE"}
        return d["decision"], [d.get("reason", "NONE")], [], False, facts

    # ASSUMPTION: with several matches the most severe decision wins.
    decision = max((r["then"]["decision"] for r in matched), key=lambda d: SEVERITY[d])
    reasons = []
    for r in matched:
        rc = r["then"].get("reason", "NONE")
        if rc != "NONE" and rc not in reasons:
            reasons.append(rc)
    if not reasons:
        reasons = ["NONE"]
    freeze = decision == "DECLINE" and any(
        r["then"]["decision"] == "DECLINE" and r["then"].get("freeze") for r in matched)
    return decision, reasons, [r["id"] for r in matched], freeze, facts
