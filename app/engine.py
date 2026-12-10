"""Rule AST evaluator and Night Watch bank decision pipeline."""

from __future__ import annotations

import unicodedata
from typing import Any

from app.keywords import GRADED_FACT_KEYWORDS
from app.validation import CompiledRule, CompiledRuleset, is_strict_int


def strict_json_type_tag(val: Any) -> str:
    if val is None:
        return "null"
    if isinstance(val, bool):
        return "bool"
    if isinstance(val, int):
        return "int"
    if isinstance(val, float):
        return "float"
    if isinstance(val, str):
        return "str"
    if isinstance(val, list):
        return "list"
    if isinstance(val, dict):
        return "dict"
    return "other"


def strict_json_equal(a: Any, b: Any) -> bool:
    tag_a = strict_json_type_tag(a)
    tag_b = strict_json_type_tag(b)
    if tag_a != tag_b:
        return False
    return a == b


def collect_referenced_facts(ruleset: CompiledRuleset) -> tuple[list[str], list[str]]:
    """Return (all_facts_in_enabled_rules, graded_facts_in_enabled_rules) preserving order."""
    all_seen: dict[str, None] = {}
    graded_seen: dict[str, None] = {}

    def walk(node: dict[str, Any]) -> None:
        if "all" in node:
            for c in node["all"]:
                walk(c)
        elif "any" in node:
            for c in node["any"]:
                walk(c)
        elif "not" in node:
            walk(node["not"])
        elif "fact" in node:
            f = node["fact"]
            all_seen[f] = None
            if f in GRADED_FACT_KEYWORDS:
                graded_seen[f] = None

    for rule in ruleset.rules:
        if rule.enabled:
            walk(rule.when)

    return list(all_seen.keys()), list(graded_seen.keys())


def eval_leaf(fact_val: Any, op: str, target_val: Any) -> bool:
    if op == "is_missing":
        return fact_val is None

    if fact_val is None:
        return False

    if op == "eq":
        return strict_json_equal(fact_val, target_val)

    if op == "neq":
        if strict_json_type_tag(fact_val) != strict_json_type_tag(target_val):
            return False
        return fact_val != target_val

    if op in ("gt", "gte", "lt", "lte"):
        if not is_strict_int(fact_val) or not is_strict_int(target_val):
            return False
        if op == "gt":
            return fact_val > target_val
        if op == "gte":
            return fact_val >= target_val
        if op == "lt":
            return fact_val < target_val
        return fact_val <= target_val

    if op == "in":
        if not isinstance(target_val, list):
            return False
        return any(strict_json_equal(fact_val, item) for item in target_val)

    if op == "not_in":
        if not isinstance(target_val, list):
            return False
        return not any(strict_json_equal(fact_val, item) for item in target_val)

    if op == "contains_any":
        if not isinstance(fact_val, str) or not isinstance(target_val, list):
            return False
        norm_fact = unicodedata.normalize("NFC", fact_val).lower()
        for elem in target_val:
            if isinstance(elem, str):
                norm_elem = unicodedata.normalize("NFC", elem).lower()
                if norm_elem in norm_fact:
                    return True
        return False

    return False


def eval_condition(node: dict[str, Any], facts: dict[str, Any]) -> bool:
    if "all" in node:
        return all(eval_condition(child, facts) for child in node["all"])
    if "any" in node:
        return any(eval_condition(child, facts) for child in node["any"])
    if "not" in node:
        return not eval_condition(node["not"], facts)
    if "fact" in node:
        return eval_leaf(facts.get(node["fact"]), node["op"], node.get("value"))
    return False


def evaluate_ruleset(
    ruleset: CompiledRuleset,
    facts: dict[str, Any],
) -> tuple[str, list[str], list[str], bool]:
    """Evaluate enabled rules in (priority, id) order.

    Returns (decision, reason_codes, matched_rules, freeze_on_decline).
    """
    enabled_rules: list[CompiledRule] = [r for r in ruleset.rules if r.enabled]
    enabled_rules.sort(key=lambda r: (r.priority, r.id))

    matched_rules: list[str] = []
    matched_decisions: list[str] = []
    matched_reasons: list[str] = []
    freeze_on_decline = False

    for rule in enabled_rules:
        if eval_condition(rule.when, facts):
            matched_rules.append(rule.id)
            matched_decisions.append(rule.decision)
            matched_reasons.append(rule.reason)
            if rule.decision == "DECLINE" and rule.freeze:
                freeze_on_decline = True
            if rule.stop:
                break

    if not matched_rules:
        return ruleset.default_decision, [ruleset.default_reason], [], False

    if "DECLINE" in matched_decisions:
        decision = "DECLINE"
    elif "HOLD" in matched_decisions:
        decision = "HOLD"
    else:
        decision = "APPROVE"

    non_none: list[str] = []
    for rsn in matched_reasons:
        if rsn != "NONE" and rsn not in non_none:
            non_none.append(rsn)
    reason_codes = non_none if non_none else ["NONE"]

    return decision, reason_codes, matched_rules, freeze_on_decline
