"""Compiler tests: spoken rule texts (Rule Language §1.7 style) -> exact rule trees."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.compiler import CompilationError, compile_rule_text, compile_ruleset

TAIL = ", then hold it for the analysts as mule activity, and keep checking the rest."


def cond(text: str):
    return compile_rule_text("If " + text + TAIL)["when"]


def L(fact, op, value):
    return {"fact": fact, "op": op, "value": value}


# --- every feature of the keyword table, said the way the desk says it -------------
FEATURE_CASES = [
    ("the number of different MFS agents that paid out MFS cash-outs from the same account in the 90 minutes before this one, this one included, is 3 or more", L("f.agents_90m", "gte", 3)),
    ("the number of bill payments from the same account in the 20 minutes before this one is 2 or more", L("f.bills_20m", "gte", 2)),
    ("the number of card payments made with the same card in the 30 minutes before this one is more than 4", L("f.card_30m", "gt", 4)),
    ("the number of card payments made with the same card in the 5 minutes before this one is at least 3", L("f.card_cnt_5m", "gte", 3)),
    ("the same card was used for 3 or more card payments in the 10 minutes before this one", L("f.card_count_10m", "gte", 3)),
    ("the largest amount among card payments on the same card in the 120 minutes before this one, including this one, is 20000 Taka or more", L("f.card_max_120m", "gte", 20000)),
    ("the largest card payment on the same card in the 30 minutes before this one is less than 500", L("f.card_max_30m", "lt", 500)),
    ("the number of card payments with this card in the 15 minutes before this one is 5 or more", L("f.card_txn_15m", "gte", 5)),
    ("the customer made 2 or more MFS cash-outs in the 60 minutes before this one", L("f.cash_count_60m", "gte", 2)),
    ("the largest MFS cash-out from the same account in the 45 minutes before this one is at least 10000 Taka", L("f.cash_max_45m", "gte", 10000)),
    ("the account made 2 or more MFS cash-outs in the 10 minutes before this one", L("f.cashouts_10m", "gte", 2)),
    ("the number of different sending accounts that made transfers to the same payee account in the 30 minutes before this one, this one included, is 3 or more", L("f.cp_senders_30m", "gte", 3)),
    ("the total amount of transfers or logins by the same customer in the 60 minutes before this one is 100000 Taka or more", L("f.cust_amt_60m", "gte", 100000)),
    ("the number of transfers or MFS cash-outs of at least 10000 Taka from the same device in the 60 minutes before this one is 2 or more", L("f.dev_big_60m", "gte", 2)),
    ("the number of failed logins from the same device in the 30 minutes before this one is 3 or more", L("f.dev_fail_30m", "gte", 3)),
    ("the number of different customers seen on logins or transfers from the same device in the 60 minutes before this one is 2 or more", L("f.dev_people_60m", "gte", 2)),
    ("the number of different devices the customer used for logins in the 60 minutes before this one is 3 or more", L("f.devices_60m", "gte", 3)),
    ("the customer failed to log in 3 or more times in the 25 minutes before this one", L("f.failed_25m", "gte", 3)),
    ("the customer has failed to log in 2 or more times in the 20 minutes before this event", L("f.failed_logins_20m", "gte", 2)),
    ("the number of failed logins by the customer in the 30 minutes before this one is at least 2", L("f.failed_logins_30m", "gte", 2)),
    ("the customer has failed to log in 2 or more times in the 45 minutes before this event", L("f.failed_logins_45m", "gte", 2)),
    ("the customer had at least 4 unsuccessful logins in the 60 minutes before this one", L("f.failed_logins_60m", "gte", 4)),
    ('the memo of the latest earlier transfer from the same account contains any of these, ignoring case: "gift", "urgent"', L("f.last_memo", "contains_any", ["gift", "urgent"])),
    ('the memo of the most recent transfer or MFS cash-out from the same account is "rent"', L("f.last_out_memo", "eq", "rent")),
    ('the method of the customer\'s latest password reset is "CALL_CENTER"', L("f.last_reset_method", "eq", "CALL_CENTER")),
    ("the customer's latest device change was 30 minutes ago or less", L("f.mins_since_device_change", "lte", 30)),
    ("the customer's last failed login was less than 10 minutes ago", L("f.mins_since_fail", "lt", 10)),
    ("the customer's latest successful login was 120 minutes ago or more", L("f.mins_since_login", "gte", 120)),
    ("the latest outgoing payment (a transfer, MFS cash-out, card payment or bill payment) from the same account was 5 minutes ago or less", L("f.mins_since_out", "lte", 5)),
    ("the customer's password was reset 60 minutes ago or less", L("f.mins_since_reset", "lte", 60)),
    ("the customer's SIM was swapped 60 minutes ago or less", L("f.mins_since_sim_swap", "lte", 60)),
    ('the new device of the customer\'s latest device change is "D-9"', L("f.new_device", "eq", "D-9")),
    ("the number of outgoing payments (transfers, MFS cash-outs, card payments or bill payments) from the same account in the 60 minutes before this one is 5 or more", L("f.out_cnt_60m", "gte", 5)),
    ("the number of outgoing payments (transfers, MFS cash-outs, card payments or bill payments) from the same account in the 10 minutes before this one is 1 or more", L("f.out_count_10m", "gte", 1)),
    ("the account made at least 3 outgoing payments (transfers, MFS cash-outs, card payments or bill payments) in the 15 minutes before this one", L("f.out_count_15m", "gte", 3)),
    ("the number of outgoing payments (transfers, MFS cash-outs, card payments or bill payments) from the same account in the 20 minutes before this one is 2 or more", L("f.out_count_20m", "gte", 2)),
    ("the number of outgoing payments (transfers, MFS cash-outs, card payments or bill payments) from the same account in the 25 minutes before this one is 2 or more", L("f.out_count_25m", "gte", 2)),
    ("the number of outgoing payments (transfers, MFS cash-outs, card payments or bill payments) from the same account in the 30 minutes before this one is no more than 1", L("f.out_count_30m", "lte", 1)),
    ("the total amount of transfers to payees the customer had never paid before, from the same account in the 90 minutes before this one, is 50000 Taka or more", L("f.out_new_sum_90m", "gte", 50000)),
    ("the total amount of outgoing payments (transfers, MFS cash-outs, card payments or bill payments) from the same account in the 30 minutes before this one, including this one, is 60000 or more", L("f.out_sum_30m_inc", "gte", 60000)),
    ("the total amount of outgoing payments (transfers, MFS cash-outs, card payments or bill payments) from the same account in the 15 minutes before this one is 20000 or more", L("f.out_sum_15m", "gte", 20000)),
    ("the total amount of outgoing payments (transfers, MFS cash-outs, card payments or bill payments) from the same account in the 30 minutes before this one is 20000 or more", L("f.out_sum_30m", "gte", 20000)),
    ("the sum of outgoing payments (transfers, MFS cash-outs, card payments or bill payments) from the same account in the 60 minutes before this one is more than 70000", L("f.out_sum_60m", "gt", 70000)),
    ("the total amount of outgoing payments (transfers, MFS cash-outs, card payments or bill payments) from the same account in the 90 minutes before this one is 90000 or more", L("f.out_sum_90m", "gte", 90000)),
    ("the number of different accounts that sent transfers to the same payee account in the 60 minutes before this one, not counting this one, is 3 or more", L("f.payers_60m", "gte", 3)),
    ("the number of different accounts that sent transfers to the same payee account in the 15 minutes before this one, this one included, is 2 or more", L("f.senders_15m", "gte", 2)),
    ("the number of different accounts that sent transfers to the same payee account in the 60 minutes before this one, including this one, is 4 or more", L("f.senders_to_cp_60m", "gte", 4)),
    ("the number of card payments of 100 Taka or less on the same card in the 10 minutes before this one is 3 or more", L("f.small_card_10m", "gte", 3)),
    ("the largest transfer from the same account in the 60 minutes before this one is 30000 Taka or more", L("f.tr_max_60m", "gte", 30000)),
]

BUILTIN_CASES = [
    ("what the customer could still spend from the account is less than 1000 Taka", L("account.balance", "lt", 1000)),
    ("the available balance is 5000 or less", L("account.balance", "lte", 5000)),
    ("the hour on a Dhaka clock is less than 5", L("txn.hour", "lt", 5)),
    ("the event was made in the customer's home city", L("txn.geo_is_home", "eq", True)),
    ("whether the event was made in the customer's home city is false", L("txn.geo_is_home", "eq", False)),
    ("the amount as a percentage of the customer's average monthly outgoing amount is 300 or more", L("txn.amount_pct_of_monthly_avg", "gte", 300)),
    ("it's a transfer to a payee they have never paid before", L("counterparty.is_new", "eq", True)),
    ("the customer first paid this payee 30 days ago or less", L("counterparty.first_seen_days", "lte", 30)),
    ("the analysts have confirmed the payee as a fraudster", L("counterparty.confirmed_fraud", "eq", True)),
    ("the payee was added as a beneficiary 15 minutes ago or less", L("counterparty.mins_since_beneficiary_add", "lte", 15)),
]

EVENT_FIELD_CASES = [
    ("the amount is 50000 Taka or more", L("event.amount", "gte", 50000)),
    ("the customer's segment is elderly", L("event.customer.segment", "eq", "ELDERLY")),
    ("the customer is elderly", L("event.customer.segment", "eq", "ELDERLY")),
    ("the customer is aged 60 or more", L("event.customer.age_band", "eq", "60+")),
    ("the customer's age band is one of 18-25, 26-35", L("event.customer.age_band", "in", ["18-25", "26-35"])),
    ("the account was opened 30 days ago or less", L("event.customer.account_age_days", "lte", 30)),
    ("the customer was last active 365 days ago or more", L("event.customer.last_active_days", "gte", 365)),
    ("the customer's average monthly outgoing amount is 0", L("event.customer.avg_monthly_out", "eq", 0)),
    ('the customer\'s home city is "Dhaka"', L("event.customer.home_geo", "eq", "Dhaka")),
    ('the place where the event was made is "Chittagong"', L("event.geo", "eq", "Chittagong")),
    ("it's sent by RTGS", L("event.rail", "eq", "RTGS")),
    ("the rail is one of NPSB, BEFTN", L("event.rail", "in", ["NPSB", "BEFTN"])),
    ('the memo contains any of these, ignoring case: "invest", "বোনাস", "Lottery"', L("event.memo", "contains_any", ["invest", "বোনাস", "Lottery"])),
    ("the memo is missing or null", L("event.memo", "is_missing", None)),
    ('the payee\'s bank is "Eastern Bank"', L("event.counterparty.bank", "eq", "Eastern Bank")),
    ('the payee\'s name is something other than "Rakib Traders"', L("event.counterparty.name", "neq", "Rakib Traders")),
    ('the merchant\'s category is one of "GROCERY", "ELECTRONICS"', L("event.merchant.category", "in", ["GROCERY", "ELECTRONICS"])),
    ('the merchant\'s country is none of these: "BD"', L("event.merchant.country", "not_in", ["BD"])),
    ("the card payment was made online", L("event.entry_mode", "eq", "ONLINE")),
    ('the bill category is "ELECTRICITY"', L("event.biller_category", "eq", "ELECTRICITY")),
    ('the MFS agent is "AG-7"', L("event.agent_id", "eq", "AG-7")),
    ("it's an MFS cash-out", L("event.type", "eq", "MFS_CASHOUT")),
    ("the event type is one of transfer, card payment", L("event.type", "in", ["TRANSFER", "CARD_TXN"])),
    ('the device used is "D-ff02"', L("event.device_id", "eq", "D-ff02")),
    ("the amount is equal to the string \"7000\"", L("event.amount", "eq", "7000")),
    ("whether the payee is new equals the number 1", L("counterparty.is_new", "eq", 1)),
    ("the amount is not equal to 500", L("event.amount", "neq", 500)),
    ("the amount is more than -5", L("event.amount", "gt", -5)),
    ("the merchant's category is one of an empty list of values, which is never true", L("event.merchant.category", "in", [])),
    ("the amount is 99999999999 or more", L("event.amount", "gte", 99999999999)),
    ("the payee's account is null", L("event.counterparty.account_id", "eq", None)),
]

UNDEFINED_CASES = [
    "the customer's risk score is 80 or more",
    "the number of outgoing payments (transfers, MFS cash-outs, card payments or bill payments) from the same account in the 45 minutes before this one is 2 or more",
    "the number of failed logins by the customer in the 15 minutes before this one is 2 or more",
]


@pytest.mark.parametrize("text,expected", FEATURE_CASES + BUILTIN_CASES + EVENT_FIELD_CASES)
def test_leaf(text, expected):
    assert cond(text) == expected


@pytest.mark.parametrize("text", UNDEFINED_CASES)
def test_undefined_fact_is_missing_not_failure(text):
    leaf = cond(text)
    assert leaf["fact"].startswith("undefined.")


def test_grouping_forms():
    a = "the amount is 50000 Taka or more"
    b = "the customer's SIM was swapped 60 minutes ago or less"
    c = "it's sent by RTGS"
    la, lb, lc = cond(a), cond(b), cond(c)
    assert cond(f"both {a} and {b}") == {"all": [la, lb]}
    assert cond(f"either {a} or {b}") == {"any": [la, lb]}
    assert cond(f"all of these: {a}, {b}, and {c}") == {"all": [la, lb, lc]}
    assert cond(f"any one of these: {a}, {b}, or {c}") == {"any": [la, lb, lc]}
    assert cond(f"three things come together: {a}, {b}, and {c}") == {"all": [la, lb, lc]}
    assert cond(f"it is not the case that {a}") == {"not": la}
    assert cond(f"it is not the case that either {a} or {b}") == {"not": {"any": [la, lb]}}
    assert cond(f"it is not the case that both {a} and {b}, and {c}") == {"all": [{"not": {"all": [la, lb]}}, lc]}
    assert cond(f"{a}, and either {b} or {c}") == {"all": [la, {"any": [lb, lc]}]}
    assert cond(f"either {a} or both {b} and {c}") == {"any": [la, {"all": [lb, lc]}]}
    assert cond(f"{a}, and {b}, and on top of both of those either {c} or {a}") == {"all": [la, lb, {"any": [lc, la]}]}
    assert cond("all of an empty list of conditions are met, which is always true") == {"all": []}
    assert cond("any of an empty list of conditions is met, which is never true") == {"any": []}
    c_hold_intro = compile_rule_text(
        f"If all of these conditions hold: {a}, {b}, and {c}, then decline it as mule activity and keep checking the rest."
    )
    assert c_hold_intro["then"]["decision"] == "DECLINE"
    assert c_hold_intro["when"] == {"all": [la, lb, lc]}


@pytest.mark.parametrize("text,then,stop", [
    ("If the amount is 5000 or more, decline it as card testing, freeze the account, and don't check any further rules.",
     {"decision": "DECLINE", "reason": "CARD_TESTING", "freeze": True}, True),
    ("Approve it with no fraud reason and keep checking the rest when the amount is 5000 or more.",
     {"decision": "APPROVE", "reason": "NONE", "freeze": False}, False),
    ("Hold it for the analysts as a social engineering scam if the amount is 5000 or more. Don't check any further rules.",
     {"decision": "HOLD", "reason": "SOCIAL_ENGINEERING_SCAM", "freeze": False}, True),
    ("When the amount is 5000 or more, decline it as a dormant reactivation and keep checking the rest.",
     {"decision": "DECLINE", "reason": "DORMANT_REACTIVATION", "freeze": False}, False),
    ("Decline it as an account takeover when the amount is 5000 or more; keep checking the rest.",
     {"decision": "DECLINE", "reason": "ACCOUNT_TAKEOVER", "freeze": False}, False),
])
def test_outcomes(text, then, stop):
    c = compile_rule_text(text)
    assert c["then"] == then
    assert c["stop"] is stop
    assert c["when"] == L("event.amount", "gte", 5000)


def test_night0_rules_match_spec():
    night = json.loads((Path(__file__).parent / "fixtures" / "Night_Watch_Night_0.json").read_text())
    r2 = night["deliveries"][4]["event"]["rules"]
    cr = compile_ruleset(r2)
    ato2, ato3 = cr.rules
    assert ato2.when == {"all": [
        L("f.mins_since_sim_swap", "lte", 60), L("counterparty.is_new", "eq", True),
        {"any": [L("event.amount", "gte", 50000), L("f.out_count_10m", "gte", 1)]}]}
    assert (ato2.decision, ato2.reason, ato2.freeze, ato2.stop) == ("DECLINE", "ACCOUNT_TAKEOVER", True, True)
    assert ato3.when == {"all": [L("f.failed_logins_45m", "gte", 2), L("f.mins_since_sim_swap", "lte", 60)]}
    assert (ato3.decision, ato3.reason, ato3.freeze, ato3.stop) == ("HOLD", "ACCOUNT_TAKEOVER", False, False)
    r1 = compile_ruleset(night["deliveries"][0]["event"]["config"]["rules"])
    assert r1.rules[0].when == ato2.when


def test_unreadable_text_raises():
    with pytest.raises(CompilationError):
        compile_rule_text("Something entirely unrelated happens.")


def test_disabled_rule_not_compiled():
    rs = compile_ruleset({"version": "v", "default": {"decision": "APPROVE", "reason": "NONE"},
                          "rules": [{"id": "X", "priority": 1, "enabled": False, "text": "gibberish"}]})
    assert rs.rules[0].enabled is False
