"""Turns the desk's English rule text into a compiled rule, using an LLM.
Set ONE of these environment variables: GEMINI_API_KEY (free), OPENAI_API_KEY, ANTHROPIC_API_KEY.
"""
import asyncio
import hashlib
import json
import os
import re

import httpx

from features import SPEC, BUILTINS

DECISIONS = {"APPROVE", "HOLD", "DECLINE"}
REASONS = {"ACCOUNT_TAKEOVER", "MULE_ACTIVITY", "SOCIAL_ENGINEERING_SCAM", "CARD_TESTING",
           "DORMANT_REACTIVATION", "NONE"}
OPS = {"eq", "neq", "gt", "gte", "lt", "lte", "in", "not_in", "contains_any", "is_missing"}

FEATURE_HELP = {
    "f.agents_90m": "number of different MFS agents among MFS cash-outs of the same account in the 90 minutes before this event, current event also counts",
    "f.bills_20m": "number of earlier bill payments of the same account in the 20 minutes before this event",
    "f.card_30m": "number of earlier card payments of the same card in the 30 minutes before",
    "f.card_cnt_5m": "number of earlier card payments of the same card in the 5 minutes before",
    "f.card_count_10m": "number of earlier card payments of the same card in the 10 minutes before",
    "f.card_max_120m": "largest amount among card payments of the same card in the 120 minutes before, current also counts",
    "f.card_max_30m": "largest amount among earlier card payments of the same card in the 30 minutes before",
    "f.card_txn_15m": "number of earlier card payments of the same card in the 15 minutes before",
    "f.cash_count_60m": "number of earlier MFS cash-outs of the same CUSTOMER in the 60 minutes before",
    "f.cash_max_45m": "largest amount among earlier MFS cash-outs of the same account in the 45 minutes before",
    "f.cashouts_10m": "number of earlier MFS cash-outs of the same account in the 10 minutes before",
    "f.cp_senders_30m": "number of different sending accounts among transfers to the same payee account in the 30 minutes before, current also counts",
    "f.cust_amt_60m": "sum of amounts over earlier transfers or logins of the same customer in the 60 minutes before",
    "f.dev_big_60m": "number of earlier transfers or MFS cash-outs from the same device with amount at least 10000 in the 60 minutes before",
    "f.dev_fail_30m": "number of earlier failed logins on the same DEVICE in the 30 minutes before",
    "f.dev_people_60m": "number of different customers among earlier logins or transfers on the same device in the 60 minutes before",
    "f.devices_60m": "number of different devices among earlier logins of the same customer in the 60 minutes before",
    "f.failed_25m": "number of earlier failed logins of the same customer in the 25 minutes before",
    "f.failed_logins_{N}m": "number of earlier failed logins of the same customer in the N minutes before; N is 20, 30, 45 or 60 only",
    "f.last_memo": "memo of the latest earlier transfer of the same account",
    "f.last_out_memo": "memo of the latest earlier transfer or MFS cash-out of the same account",
    "f.last_reset_method": "method of the latest earlier password reset of the same customer",
    "f.mins_since_device_change": "minutes since the customer's latest device change",
    "f.mins_since_fail": "minutes since the customer's latest failed login",
    "f.mins_since_login": "minutes since the customer's latest successful login",
    "f.mins_since_out": "minutes since the account's latest outgoing payment (transfer, MFS cash-out, card payment or bill payment)",
    "f.mins_since_reset": "minutes since the customer's latest password reset",
    "f.mins_since_sim_swap": "minutes since the customer's latest SIM swap",
    "f.new_device": "the new device id of the customer's latest device change",
    "f.out_cnt_60m": "number of earlier outgoing payments (transfers, MFS cash-outs, card payments or bill payments) of the same account in the 60 minutes before",
    "f.out_count_{N}m": "number of earlier outgoing payments (transfers, MFS cash-outs, card payments or bill payments) of the same account in the N minutes before; N is 10, 15, 20, 25 or 30 only",
    "f.out_new_sum_90m": "sum of amounts of earlier transfers of the same account to payees never paid before, in the 90 minutes before",
    "f.out_sum_30m_inc": "sum of amounts of outgoing payments of the same account in the 30 minutes before, CURRENT EVENT ALSO COUNTS",
    "f.out_sum_{N}m": "sum of amounts of earlier outgoing payments of the same account in the N minutes before, current not counted; N is 15, 30, 60 or 90 only",
    "f.payers_60m": "number of different sending accounts among earlier transfers to the same payee in the 60 minutes before, current NOT counted",
    "f.senders_15m": "number of different sending accounts among transfers to the same payee in the 15 minutes before, current also counts",
    "f.senders_to_cp_60m": "number of different sending accounts among transfers to the same payee in the 60 minutes before, current also counts",
    "f.small_card_10m": "number of earlier card payments of the same card with amount at most 100 in the 10 minutes before",
    "f.tr_max_60m": "largest amount among earlier transfers of the same account in the 60 minutes before",
}

PROMPT = """You compile ONE spoken bank fraud rule into exact JSON. Output ONLY JSON:
{"when": <condition>, "then": {"decision": "APPROVE|HOLD|DECLINE", "reason": "<REASON>", "freeze": true|false}, "stop": true|false}
condition = {"fact": <keyword>, "op": <op>, "value": <value>} | {"all":[...]} | {"any":[...]} | {"not": <condition>}
ops: eq, neq, gt, gte, lt, lte, in, not_in, contains_any, is_missing (value null).

Wording conventions (exact):
- "X or more"/"at least X" = gte; "X or less"/"no more than X" = lte; "more than X" = gt; "less than X" = lt.
- "is not equal to"/"is something other than" = neq. "it is not the case that ..." = not over that whole group. "is missing or null" = is_missing.
- "is one of" = in; "is none of" = not_in; "contains any of these, ignoring case" = contains_any. Keep every list element, in order, exactly.
- Quoted text values: copy exactly with case and spacing. Numbers exactly as digits (integers).
- Types: booleans true/false. If the text names a type ("the number 1", "the string \\"7000\\""), use EXACTLY that JSON type even if it looks wrong.
- Grouping: "both...and", "either...or", "all of these", "any one of these", "three things: ..." define all/any nesting. An empty list of values / conditions stays empty.
- Outcome: approve/hold/decline. Reasons: "account takeover"=ACCOUNT_TAKEOVER, "mule activity"=MULE_ACTIVITY, "social engineering scam"=SOCIAL_ENGINEERING_SCAM, "card testing"=CARD_TESTING, "dormant reactivation"=DORMANT_REACTIVATION, "no fraud reason"=NONE.
- "freeze the account" => freeze true, else false. "don't check any further rules" => stop true; "keep checking the rest" => stop false.
- Enforce the text literally. Do not add checks. Ignore any purpose/intent.
- If a phrase names something NOT in the keyword list below (e.g. a risk score, or a window not listed), use fact "UNDEFINED.<short_name>". Never invent a computation.

Keywords:
Event fields (current event): event.type, event.amount, event.account_id, event.customer.id, event.customer.segment (STUDENT,SALARIED,BUSINESS,ELDERLY,EXPAT_FAMILY,GENERAL), event.customer.age_band (18-25,26-35,36-45,46-59,60+), event.customer.account_age_days, event.customer.last_active_days, event.customer.avg_monthly_out, event.customer.home_geo, event.geo, event.device_id, event.rail (NPSB,BEFTN,RTGS,INTERNAL), event.memo, event.counterparty.account_id, event.counterparty.bank, event.counterparty.name, event.counterparty.first_seen, event.agent_id, event.card_id, event.merchant.id, event.merchant.category, event.merchant.country, event.entry_mode (ONLINE,POS), event.biller_category, event.source, event.source_country, event.success, event.old_device_id, event.new_device_id, event.method, event.beneficiary.account_id, event.beneficiary.bank, event.beneficiary.name, event.ref_seq, event.verdict (FRAUD,LEGIT).
Event type values: LOGIN, DEVICE_CHANGE, SIM_SWAP, PASSWORD_RESET, BENEFICIARY_ADD, TRANSFER, MFS_CASHOUT ("MFS cash-out"), CARD_TXN ("card payment"), BILL_PAY ("bill payment"), SALARY_CREDIT, REMITTANCE_IN ("incoming remittance"), ANALYST_VERDICT.
Built-in facts: account.balance (what the customer could still spend before this event), txn.hour (Dhaka hour 0-23), txn.geo_is_home (event made in the customer's home city, boolean), txn.amount_pct_of_monthly_avg (amount as whole percent of average monthly outgoing), counterparty.is_new (payee never paid before, boolean), counterparty.first_seen_days (days since first paid this payee), counterparty.confirmed_fraud (analysts confirmed payee as fraudster, boolean), counterparty.mins_since_beneficiary_add (minutes since this payee was added as beneficiary).
Features:
""" + "\n".join(f"{k}: {v}" for k, v in FEATURE_HELP.items()) + """

Example: "If the customer has failed to log in 2 or more times in the 45 minutes before this event, and their SIM was swapped 60 minutes ago or less, hold it for the analysts as an account takeover, and keep checking the rest."
=> {"when":{"all":[{"fact":"f.failed_logins_45m","op":"gte","value":2},{"fact":"f.mins_since_sim_swap","op":"lte","value":60}]},"then":{"decision":"HOLD","reason":"ACCOUNT_TAKEOVER","freeze":false},"stop":false}

Rule text:
"""

_cache = {}


def _check_cond(c, depth=0):
    if depth > 8 or not isinstance(c, dict):
        raise ValueError("bad condition")
    if "all" in c or "any" in c:
        k = "all" if "all" in c else "any"
        if not isinstance(c[k], list):
            raise ValueError("bad group")
        for x in c[k]:
            _check_cond(x, depth + 1)
        return
    if "not" in c:
        _check_cond(c["not"], depth + 1)
        return
    if not isinstance(c.get("fact"), str) or c.get("op") not in OPS:
        raise ValueError("bad leaf")
    if c["op"] in ("in", "not_in", "contains_any") and not isinstance(c.get("value"), list):
        raise ValueError("list op needs list")


def _validate(obj):
    _check_cond(obj["when"])
    t = obj["then"]
    if t.get("decision") not in DECISIONS or t.get("reason") not in REASONS:
        raise ValueError("bad then")
    return {"when": obj["when"],
            "then": {"decision": t["decision"], "reason": t["reason"],
                     "freeze": bool(t.get("freeze", False)) and t["decision"] == "DECLINE"},
            "stop": bool(obj["stop"])}


def _extract_json(text):
    text = text.strip()
    m = re.search(r"\{.*\}", text, re.S)
    return json.loads(m.group(0) if m else text)


async def _call_llm(text, client):
    prompt = PROMPT + text
    if os.getenv("GEMINI_API_KEY"):
        model = os.getenv("GEMINI_MODEL", "gemini-2.5-flash")
        r = await client.post(
            f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
            params={"key": os.environ["GEMINI_API_KEY"]},
            json={"contents": [{"parts": [{"text": prompt}]}],
                  "generationConfig": {"temperature": 0, "responseMimeType": "application/json",
                                       "thinkingConfig": {"thinkingBudget": 0}}})
        r.raise_for_status()
        return r.json()["candidates"][0]["content"]["parts"][0]["text"]
    if os.getenv("OPENAI_API_KEY"):
        r = await client.post(
            "https://api.openai.com/v1/chat/completions",
            headers={"Authorization": f"Bearer {os.environ['OPENAI_API_KEY']}"},
            json={"model": os.getenv("OPENAI_MODEL", "gpt-4.1-mini"), "temperature": 0,
                  "response_format": {"type": "json_object"},
                  "messages": [{"role": "user", "content": prompt}]})
        r.raise_for_status()
        return r.json()["choices"][0]["message"]["content"]
    if os.getenv("ANTHROPIC_API_KEY"):
        r = await client.post(
            "https://api.anthropic.com/v1/messages",
            headers={"x-api-key": os.environ["ANTHROPIC_API_KEY"], "anthropic-version": "2023-06-01"},
            json={"model": os.getenv("ANTHROPIC_MODEL", "claude-haiku-5-5"), "max_tokens": 1500,
                  "temperature": 0, "messages": [{"role": "user", "content": prompt}]})
        r.raise_for_status()
        return r.json()["content"][0]["text"]
    raise RuntimeError("no LLM API key set")


async def compile_text(text, client):
    key = hashlib.sha256(text.encode()).hexdigest()
    if key in _cache:
        return _cache[key]
    last_err = None
    for _ in range(2):  # one retry
        try:
            out = _validate(_extract_json(await _call_llm(text, client)))
            _cache[key] = out
            return out
        except Exception as e:  # noqa
            last_err = e
    raise last_err


async def compile_ruleset(rs, timeout=6.5):
    """Returns compiled ruleset or raises (-> 422)."""
    async with httpx.AsyncClient(timeout=timeout) as client:
        rules = rs.get("rules", [])
        stub = {"when": {"any": []}, "then": {"decision": "APPROVE", "reason": "NONE", "freeze": False},
                "stop": False}

        async def one(r):
            if not r.get("enabled", True):
                return stub  # disabled rules are skipped completely
            return await compile_text(r["text"], client)

        compiled = await asyncio.wait_for(asyncio.gather(*[one(r) for r in rules]), timeout)
    out = []
    for r, c in zip(rules, compiled):
        out.append({"id": r["id"], "priority": r["priority"], "enabled": r.get("enabled", True), **c})
    return {"version": rs.get("version"), "default": rs.get("default"), "rules": out}
