"""Extended test suite (110+ additional test cases) covering Rule Language §1.7 variants,
AST strict typing/Unicode, runtime feature/window boundaries, and HTTP API edge cases."""

from __future__ import annotations

import asyncio
import json
import uuid
from datetime import datetime, timedelta, timezone

import httpx
import pytest

from app.compiler import CompilationError, compile_rule_text
from app.engine import eval_condition, eval_leaf, evaluate_ruleset
from app.facts import HistoryRecord, compute_builtin_fact, compute_feature
from app.main import app
from app.validation import CompiledRule, CompiledRuleset

pytestmark = pytest.mark.anyio

TAIL = ", then hold it for the analysts as mule activity, and keep checking the rest."


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
async def client():
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://t", timeout=10) as c:
        yield c


def ts(minute: int, hour: int = 22, day: int = 10) -> str:
    hour += minute // 60
    minute %= 60
    day += hour // 24
    return f"2026-12-{day:02d}T{hour % 24:02d}:{minute:02d}:00+06:00"


CUST = {
    "id": "C-100",
    "segment": "SALARIED",
    "age_band": "26-35",
    "account_age_days": 400,
    "last_active_days": 2,
    "avg_monthly_out": 20000,
    "home_geo": "Dhaka",
}


def start_ev(sid: str, rules=None, accounts=None, cap: int = 5, gap: int = 200, seq: int = 1) -> dict:
    return {
        "session_id": sid,
        "seq": seq,
        "type": "SESSION_START",
        "ts": ts(0),
        "received_at": ts(0),
        "config": {
            "night_start": ts(0),
            "night_end": ts(360),
            "hold_capacity_per_hour": cap,
            "gap_timeout_ms": gap,
            "accounts": accounts
            or [
                {"account_id": "A-1", "customer_id": "C-100", "balance": 100000},
                {"account_id": "A-2", "customer_id": "C-200", "balance": 5000},
            ],
            "rules": rules
            or {"version": "EXT-1", "default": {"decision": "APPROVE", "reason": "NONE"}, "rules": []},
        },
    }


def transfer_ev(
    sid: str,
    seq: int,
    amount: int = 1000,
    minute: int = 1,
    cp: str = "X-1",
    rail: str = "NPSB",
    acct: str = "A-1",
    first_seen: str | None = None,
    memo: str | None = None,
    ts_override: str | None = None,
) -> dict:
    t = ts_override or ts(minute)
    ev: dict = {
        "session_id": sid,
        "seq": seq,
        "type": "TRANSFER",
        "ts": t,
        "received_at": t,
        "customer": dict(CUST),
        "account_id": acct,
        "amount": amount,
        "rail": rail,
        "device_id": "D-1",
        "geo": "Dhaka",
        "counterparty": {"account_id": cp, "bank": "Bank", "name": "Payee", "first_seen": first_seen},
    }
    if memo is not None:
        ev["memo"] = memo
    return ev


async def post(c: httpx.AsyncClient, ev: dict) -> tuple[int, dict]:
    r = await c.post("/decide", json=ev)
    return r.status_code, r.json()


def new_sid() -> str:
    return "EXT-" + uuid.uuid4().hex[:10]


# ===========================================================================
# 1. Extended Compiler Phrase Variants (40 cases)
# ===========================================================================

COMPILER_VARIANTS: list[tuple[str, dict]] = [
    # Event fields & enums
    ("the transfer was sent via RTGS", {"fact": "event.rail", "op": "eq", "value": "RTGS"}),
    ("the transfer goes over the BEFTN rail", {"fact": "event.rail", "op": "eq", "value": "BEFTN"}),
    ("the card was used at a point of sale", {"fact": "event.entry_mode", "op": "eq", "value": "POS"}),
    ("the card payment was made in person", {"fact": "event.entry_mode", "op": "eq", "value": "POS"}),
    ("the customer belongs to the student segment", {"fact": "event.customer.segment", "op": "eq", "value": "STUDENT"}),
    ("the customer is from the business segment", {"fact": "event.customer.segment", "op": "eq", "value": "BUSINESS"}),
    ("the customer is an expat family customer", {"fact": "event.customer.segment", "op": "eq", "value": "EXPAT_FAMILY"}),
    ("the customer is aged 18 to 25", {"fact": "event.customer.age_band", "op": "eq", "value": "18-25"}),
    ("the customer's age group is 36-45", {"fact": "event.customer.age_band", "op": "eq", "value": "36-45"}),
    ("the customer's age bracket is 46-59", {"fact": "event.customer.age_band", "op": "eq", "value": "46-59"}),
    ('the payee\'s name is anything other than "Test"', {"fact": "event.counterparty.name", "op": "neq", "value": "Test"}),
    ('the memo includes any of these regardless of case: "urgent", "লাভ"', {"fact": "event.memo", "op": "contains_any", "value": ["urgent", "লাভ"]}),
    ("the payee's account is absent", {"fact": "event.counterparty.account_id", "op": "is_missing", "value": None}),
    ("the date this customer first paid this payee is not present", {"fact": "event.counterparty.first_seen", "op": "is_missing", "value": None}),
    ('the merchant sells "GAMBLING"', {"fact": "event.merchant.category", "op": "eq", "value": "GAMBLING"}),
    ('the password reset was done via "EMAIL"', {"fact": "event.method", "op": "eq", "value": "EMAIL"}),
    ('the device the customer switched to is "D-new"', {"fact": "event.new_device_id", "op": "eq", "value": "D-new"}),
    ('the device they moved from is "D-old"', {"fact": "event.old_device_id", "op": "eq", "value": "D-old"}),
    ('the country the remittance came from is one of "AE", "SA"', {"fact": "event.source_country", "op": "in", "value": ["AE", "SA"]}),
    ('the employer is "TechCorp"', {"fact": "event.source", "op": "eq", "value": "TechCorp"}),
    ('the kind of bill is "WATER"', {"fact": "event.biller_category", "op": "eq", "value": "WATER"}),
    ('the MFS agent is not equal to "AG-1"', {"fact": "event.agent_id", "op": "neq", "value": "AG-1"}),
    ("the login worked", {"fact": "event.success", "op": "eq", "value": True}),
    ("the login was successful", {"fact": "event.success", "op": "eq", "value": True}),
    ("this event is a card payment", {"fact": "event.type", "op": "eq", "value": "CARD_TXN"}),
    ("the event type is none of transfer, bill payment", {"fact": "event.type", "op": "not_in", "value": ["TRANSFER", "BILL_PAY"]}),
    ('the saved payee\'s bank is "City Bank"', {"fact": "event.beneficiary.bank", "op": "eq", "value": "City Bank"}),
    ('the saved payee\'s name is "Karim"', {"fact": "event.beneficiary.name", "op": "eq", "value": "Karim"}),
    ("the referenced seq is 12", {"fact": "event.ref_seq", "op": "eq", "value": 12}),
    ("the verdict says fraud", {"fact": "event.verdict", "op": "eq", "value": "FRAUD"}),
    # Built-ins & features
    ("the spendable funds are at most 500", {"fact": "account.balance", "op": "lte", "value": 500}),
    ("what the customer can still spend is more than 10000", {"fact": "account.balance", "op": "gt", "value": 10000}),
    ("the time of day on a Dhaka clock is at least 22", {"fact": "txn.hour", "op": "gte", "value": 22}),
    ("the transaction took place in the customer's home city", {"fact": "txn.geo_is_home", "op": "eq", "value": True}),
    ("the amount is 250 percent or more of the customer's monthly average outgoing", {"fact": "txn.amount_pct_of_monthly_avg", "op": "gte", "value": 250}),
    ("the customer is paying this payee for the first time", {"fact": "counterparty.is_new", "op": "eq", "value": True}),
    ("days since the customer first paid this payee is more than 10", {"fact": "counterparty.first_seen_days", "op": "gt", "value": 10}),
    ("the payee is a confirmed fraudster", {"fact": "counterparty.confirmed_fraud", "op": "eq", "value": True}),
    ("minutes elapsed since the customer saved this payee as a beneficiary is 60 or less", {"fact": "counterparty.mins_since_beneficiary_add", "op": "lte", "value": 60}),
    ("the number of different accounts that sent transfers to the same payee account in the 60 minutes before this one, not counting this one, is 2 or more", {"fact": "f.payers_60m", "op": "gte", "value": 2}),
]


@pytest.mark.parametrize("phrase,expected", COMPILER_VARIANTS)
def test_extended_compiler_phrases(phrase: str, expected: dict):
    res = compile_rule_text("If " + phrase + TAIL)
    assert res["when"] == expected


OUTCOME_AND_GROUPING_VARIANTS = [
    (
        "Decline it as card testing and freeze the account when four things hold: "
        "the card payment was made online, the amount is at least 5000, "
        "the number of card payments of 100 Taka or less on the same card in the 10 minutes before this one is 3 or more, "
        "and the customer is elderly. Once that matches, do not check any other rules.",
        {"decision": "DECLINE", "reason": "CARD_TESTING", "freeze": True},
        True,
        4,
    ),
    (
        "Every one of the following is true: the amount is 1000 or more, and the rail is \"NPSB\". "
        "It should be approved without any fraud reason; continue evaluating the rest of the rules.",
        {"decision": "APPROVE", "reason": "NONE", "freeze": False},
        False,
        2,
    ),
    (
        "When at least one of these applies: the customer's SIM was swapped 60 minutes ago or less, "
        "or the customer's password was reset 30 minutes ago or less, "
        "it must be held for the analysts to review as a likely account takeover, and keep checking the rest.",
        {"decision": "HOLD", "reason": "ACCOUNT_TAKEOVER", "freeze": False},
        False,
        2,
    ),
    (
        "If it is not true that the customer is salaried, then decline it as dormant reactivation, "
        "freeze the account, and never check any further rules.",
        {"decision": "DECLINE", "reason": "DORMANT_REACTIVATION", "freeze": True},
        True,
        1,
    ),
]


@pytest.mark.parametrize("text,then_exp,stop_exp,child_count", OUTCOME_AND_GROUPING_VARIANTS)
def test_extended_outcomes_and_groupings(text: str, then_exp: dict, stop_exp: bool, child_count: int):
    c = compile_rule_text(text)
    assert c["then"] == then_exp
    assert c["stop"] is stop_exp
    when = c["when"]
    if "all" in when:
        assert len(when["all"]) == child_count
    elif "any" in when:
        assert len(when["any"]) == child_count
    else:
        assert "not" in when and child_count == 1


@pytest.mark.parametrize(
    "bad_text",
    [
        "",
        "   ",
        "If the amount is 5000 or more, hold it for the analysts as mule activity.",  # missing stop clause
        "If the amount is 5000 or more, hold it for the analysts and keep checking the rest.",  # missing reason
        "If the amount is 5000 or more, as mule activity and keep checking the rest.",  # missing decision
        "If blargle flargle, hold it for the analysts as mule activity, and keep checking the rest.",
    ],
)
def test_extended_invalid_rule_texts_raise(bad_text: str):
    with pytest.raises(CompilationError):
        compile_rule_text(bad_text)


def test_extended_unknown_fact_compiles_to_undefined():
    c = compile_rule_text("If blargle flargle is 10, hold it for the analysts as mule activity, and keep checking the rest.")
    assert c["when"]["fact"].startswith("undefined.")
    assert eval_condition(c["when"], {}) is False


# ===========================================================================
# 2. Strict JSON Typing, Unicode NFC, and Ruleset Evaluation (20 cases)
# ===========================================================================

LEAF_TYPE_CASES = [
    # bool vs int strictness
    (True, "eq", 1, False),
    (False, "eq", 0, False),
    (True, "neq", 1, False),
    (False, "neq", 0, False),
    (True, "gt", 0, False),
    (True, "gte", 1, False),
    (1, "eq", True, False),
    (1, "in", [True, "1"], False),
    (1, "not_in", [True, "1"], True),
    # int vs str strictness
    ("500", "eq", 500, False),
    ("500", "neq", 500, False),
    ("500", "gt", 100, False),
    # None / missing semantics
    (None, "is_missing", None, True),
    ("", "is_missing", None, False),
    (0, "is_missing", None, False),
    (None, "eq", None, False),
    (None, "neq", "x", False),
    (None, "not_in", [], False),
    ("BD", "not_in", [], True),
    # Unicode NFD vs NFC in contains_any
    ("Urgent cafe\u0301 payment", "contains_any", ["CAF\u00c9"], True),
    ("This is \u099c\u09b0\u09c1\u09b0\u09bf notice", "contains_any", ["\u099c\u09b0\u09c1\u09b0\u09bf"], True),
    (12345, "contains_any", ["123"], False),
    ("hello", "contains_any", [], False),
]


@pytest.mark.parametrize("fval,op,tval,expected", LEAF_TYPE_CASES)
def test_strict_leaf_eval(fval, op, tval, expected):
    assert eval_leaf(fval, op, tval) is expected


def test_ruleset_priority_tiebreak_and_decision_precedence():
    rs = CompiledRuleset(
        version="V",
        default_decision="APPROVE",
        default_reason="NONE",
        rules=[
            CompiledRule("R-B", 10, True, {"all": []}, "HOLD", "MULE_ACTIVITY", False, False),
            CompiledRule("R-A", 10, True, {"all": []}, "APPROVE", "NONE", False, False),
            CompiledRule("R-C", 20, True, {"all": []}, "DECLINE", "ACCOUNT_TAKEOVER", True, True),
            CompiledRule("R-D", 30, True, {"all": []}, "HOLD", "CARD_TESTING", False, False),
        ],
    )
    dec, reasons, matched, freeze = evaluate_ruleset(rs, {})
    assert dec == "DECLINE"
    assert matched == ["R-A", "R-B", "R-C"]  # (10,"R-A") before (10,"R-B"), stopped at R-C
    assert reasons == ["MULE_ACTIVITY", "ACCOUNT_TAKEOVER"]  # NONE excluded, order preserved
    assert freeze is True


# ===========================================================================
# 3. Runtime Window Boundaries & Dhaka Clock (20 cases)
# ===========================================================================

def _dt_dhaka(mins: int) -> datetime:
    return datetime.fromisoformat("2026-12-10T22:00:00+06:00") + timedelta(minutes=mins)


@pytest.mark.parametrize(
    "hist_secs_ago,expected_count",
    [
        (0, 1),       # t - 0s is in [t - 600s, t]
        (599, 1),     # 9m59s ago -> in
        (600, 1),     # exact 10m0s boundary -> inclusive!
        (601, 0),     # 10m01s ago -> out
        (-1, 0),      # future event -> out
    ],
)
def test_window_exact_second_boundaries(hist_secs_ago: int, expected_count: int):
    now = _dt_dhaka(20)
    past = now - timedelta(seconds=hist_secs_ago)
    hist = [
        HistoryRecord(
            seq=2,
            ts_dt=past,
            event={"type": "MFS_CASHOUT", "customer": CUST, "account_id": "A-1", "amount": 500, "agent_id": "AG-1"},
        )
    ]
    cur = {"type": "MFS_CASHOUT", "customer": CUST, "account_id": "A-1", "amount": 500, "agent_id": "AG-2"}
    assert compute_feature("f.cashouts_10m", cur, now, hist) == expected_count


@pytest.mark.parametrize(
    "iso_ts,expected_hour,expected_days",
    [
        ("2026-12-10T17:59:59Z", 23, 3),  # 23:59:59+06:00 on Dec 10 vs 2026-12-07
        ("2026-12-10T18:00:00Z", 0, 4),   # 00:00:00+06:00 on Dec 11 vs 2026-12-07
        ("2026-12-10T23:30:00+06:00", 23, 3),
        ("2026-12-11T00:15:00+06:00", 0, 4),
    ],
)
def test_dhaka_clock_hour_and_first_seen_days(iso_ts: str, expected_hour: int, expected_days: int):
    dt = datetime.fromisoformat(iso_ts)
    ev = {
        "type": "TRANSFER",
        "customer": dict(CUST),
        "account_id": "A-1",
        "amount": 100,
        "counterparty": {"account_id": "X-1", "bank": "B", "name": "N", "first_seen": "2026-12-07"},
    }
    assert compute_builtin_fact("txn.hour", ev, dt, 1000, set(), []) == expected_hour
    assert compute_builtin_fact("counterparty.first_seen_days", ev, dt, 1000, set(), []) == expected_days


@pytest.mark.parametrize(
    "secs_ago,expected_mins",
    [
        (0, 0),
        (59, 0),
        (60, 1),
        (119, 1),
        (3600, 60),
    ],
)
def test_mins_since_floor_division(secs_ago: int, expected_mins: int):
    now = _dt_dhaka(120)
    hist = [HistoryRecord(2, now - timedelta(seconds=secs_ago), {"type": "SIM_SWAP", "customer": CUST})]
    cur = {"type": "TRANSFER", "customer": CUST, "account_id": "A-1", "amount": 100}
    assert compute_feature("f.mins_since_sim_swap", cur, now, hist) == expected_mins


def test_max_features_empty_window_and_last_memo_override():
    now = _dt_dhaka(30)
    cur_card = {"type": "CARD_TXN", "customer": CUST, "account_id": "A-1", "card_id": "C-9", "amount": 500}
    assert compute_feature("f.card_max_30m", cur_card, now, []) is None
    assert compute_feature("f.tr_max_60m", cur_card, now, []) is None
    assert compute_feature("f.cash_max_45m", cur_card, now, []) is None

    # Latest transfer has memo=None even though older one had memo="urgent" -> None!
    hist = [
        HistoryRecord(2, _dt_dhaka(1), {"type": "TRANSFER", "customer": CUST, "account_id": "A-1", "amount": 100, "memo": "urgent"}),
        HistoryRecord(3, _dt_dhaka(2), {"type": "TRANSFER", "customer": CUST, "account_id": "A-1", "amount": 100, "memo": None}),
    ]
    cur_tr = {"type": "TRANSFER", "customer": CUST, "account_id": "A-1", "amount": 100}
    assert compute_feature("f.last_memo", cur_tr, now, hist) is None
    assert compute_feature("f.last_out_memo", cur_tr, now, hist) is None


# ===========================================================================
# 4. Extended HTTP Validation, Ledger, OOO, Midnight & Freeze (25 cases)
# ===========================================================================

@pytest.mark.parametrize(
    "raw_body,expected_code",
    [
        (b"", "MALFORMED_JSON"),
        (b"123", "MALFORMED_JSON"),
        (b'"hello"', "MALFORMED_JSON"),
        (b"null", "MALFORMED_JSON"),
        (b"[]", "MALFORMED_JSON"),
    ],
)
async def test_http_malformed_json_bodies(client: httpx.AsyncClient, raw_body: bytes, expected_code: str):
    r = await client.post("/decide", content=raw_body, headers={"Content-Type": "application/json"})
    assert r.status_code == 400
    assert r.json() == {"error": expected_code}


@pytest.mark.parametrize(
    "mutator,expected_error",
    [
        (lambda e: e.pop("session_id"), "MISSING_FIELD"),
        (lambda e: e.__setitem__("session_id", ""), "INVALID_FIELD"),
        (lambda e: e.__setitem__("seq", 0), "INVALID_FIELD"),
        (lambda e: e.__setitem__("seq", True), "INVALID_FIELD"),
        (lambda e: e.__setitem__("seq", "2"), "INVALID_FIELD"),
        (lambda e: e.__setitem__("type", 99), "INVALID_FIELD"),
        (lambda e: e.__setitem__("type", "UNKNOWN_X"), "UNKNOWN_TYPE"),
        (lambda e: e.__setitem__("ts", "2026-02-30T10:00:00+06:00"), "INVALID_FIELD"),
        (lambda e: e.__setitem__("received_at", "bad"), "INVALID_FIELD"),
        (lambda e: e.__setitem__("amount", True), "INVALID_FIELD"),
        (lambda e: e.__setitem__("memo", 123), "INVALID_FIELD"),
        (lambda e: e["customer"].__setitem__("segment", "VIP"), "INVALID_FIELD"),
        (lambda e: e["customer"].__setitem__("age_band", "99+"), "INVALID_FIELD"),
        (lambda e: e["counterparty"].__setitem__("first_seen", "2026-02-29"), "INVALID_FIELD"),
    ],
)
async def test_http_validation_400_matrix(client: httpx.AsyncClient, mutator, expected_error: str):
    sid = new_sid()
    assert (await post(client, start_ev(sid)))[0] == 200
    ev = transfer_ev(sid, 2, amount=500, minute=1)
    mutator(ev)
    st, body = await post(client, ev)
    assert st == 400
    assert body == {"error": expected_error}


async def test_session_start_seq_not_1_rejected_400(client: httpx.AsyncClient):
    sid = new_sid()
    st, body = await post(client, start_ev(sid, seq=2))
    assert (st, body) == (400, {"error": "INVALID_FIELD"})
    # Session was not created, so subsequent event gets UNKNOWN_SESSION
    st2, body2 = await post(client, transfer_ev(sid, 2))
    assert (st2, body2) == (400, {"error": "UNKNOWN_SESSION"})


async def test_z_timestamps_and_midnight_hold_capacity_reset(client: httpx.AsyncClient):
    sid = new_sid()
    rules = {
        "version": "M-1",
        "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": [
            {
                "id": "R-HOLD-10K",
                "priority": 1,
                "enabled": True,
                "text": "If the amount is 10000 or more, hold it for the analysts as mule activity and keep checking the rest.",
            }
        ],
    }
    await post(client, start_ev(sid, rules=rules, cap=1))
    # 17:50Z = 23:50+06:00 -> uses 1/1 capacity for hour 23
    st1, b1 = await post(client, transfer_ev(sid, 2, amount=10000, ts_override="2026-12-10T17:50:00Z"))
    assert st1 == 200 and b1["decision"] == "HOLD"
    # 17:59Z = 23:59+06:00 -> same Dhaka hour -> HOLD_CAPACITY_EXCEEDED
    st2, b2 = await post(client, transfer_ev(sid, 3, amount=10000, ts_override="2026-12-10T17:59:00Z"))
    assert st2 == 200 and b2["decision"] == "APPROVE" and b2["reason_codes"] == ["HOLD_CAPACITY_EXCEEDED"]
    # 18:00Z = 00:00+06:00 next Dhaka day/hour -> capacity resets!
    st3, b3 = await post(client, transfer_ev(sid, 4, amount=10000, ts_override="2026-12-10T18:00:00Z"))
    assert st3 == 200 and b3["decision"] == "HOLD"


async def test_rules_update_422_idempotency_and_mismatch(client: httpx.AsyncClient):
    sid = new_sid()
    await post(client, start_ev(sid))
    bad_upd = {
        "session_id": sid,
        "seq": 2,
        "type": "RULES_UPDATE",
        "ts": ts(1),
        "received_at": ts(1),
        "rules": {
            "version": "BAD",
            "default": {"decision": "APPROVE", "reason": "NONE"},
            "rules": [{"id": "X", "priority": 1, "enabled": True, "text": "Nonsense text."}],
        },
    }
    assert await post(client, bad_upd) == (422, {"error": "COMPILATION_FAILED"})
    # Duplicate with different received_at still returns 422
    dup = dict(bad_upd, received_at=ts(5))
    assert await post(client, dup) == (422, {"error": "COMPILATION_FAILED"})
    # Different payload on same seq -> 409 PAYLOAD_MISMATCH
    changed = dict(bad_upd, rules={"version": "OTHER", "default": {"decision": "APPROVE", "reason": "NONE"}, "rules": []})
    assert await post(client, changed) == (409, {"error": "PAYLOAD_MISMATCH"})


async def test_session_end_and_non_money_events_on_frozen_account(client: httpx.AsyncClient):
    sid = new_sid()
    rules = {
        "version": "F-1",
        "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": [
            {
                "id": "R-FRZ",
                "priority": 1,
                "enabled": True,
                "text": "If the amount is 5000 or more, decline it as card testing, freeze the account, and don't check any further rules.",
            }
        ],
    }
    await post(client, start_ev(sid, rules=rules))
    # Freeze A-1 via seq 2
    st2, b2 = await post(client, transfer_ev(sid, 2, amount=5000, minute=1))
    assert b2["decision"] == "DECLINE" and b2["actions"] == [{"type": "FREEZE", "account_id": "A-1"}]
    # Non-money event SIM_SWAP works cleanly
    st3, b3 = await post(client, {"session_id": sid, "seq": 3, "type": "SIM_SWAP", "ts": ts(2), "received_at": ts(2), "customer": CUST})
    assert (st3, b3) == (200, {"decision": "ACK", "reason_codes": ["NONE"], "matched_rules": [], "actions": []})
    # Transfer exceeding balance on frozen account returns ACCOUNT_FROZEN (Step 2 before Step 3)
    st4, b4 = await post(client, transfer_ev(sid, 4, amount=9999999, minute=3))
    assert b4["decision"] == "DECLINE" and b4["reason_codes"] == ["ACCOUNT_FROZEN"]
    # SESSION_END ACKs and replays idempotently
    end_ev = {"session_id": sid, "seq": 5, "type": "SESSION_END", "ts": ts(4), "received_at": ts(4)}
    assert await post(client, end_ev) == (200, {"decision": "ACK", "reason_codes": ["NONE"], "matched_rules": [], "actions": []})
    assert await post(client, dict(end_ev, received_at=ts(9))) == (200, {"decision": "ACK", "reason_codes": ["NONE"], "matched_rules": [], "actions": []})


async def test_analyst_verdict_unknown_ref_and_double_verdict_noop(client: httpx.AsyncClient):
    sid = new_sid()
    rules = {
        "version": "H-1",
        "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": [
            {
                "id": "R-HOLD",
                "priority": 1,
                "enabled": True,
                "text": "If the amount is 5000 or more, hold it for the analysts as mule activity and keep checking the rest.",
            }
        ],
    }
    await post(client, start_ev(sid, rules=rules))
    # Verdict referencing non-existent seq -> 200 ACK no-op
    st2, b2 = await post(client, {"session_id": sid, "seq": 2, "type": "ANALYST_VERDICT", "ts": ts(1), "received_at": ts(1), "ref_seq": 999, "verdict": "FRAUD"})
    assert (st2, b2) == (200, {"decision": "ACK", "reason_codes": ["NONE"], "matched_rules": [], "actions": []})
    # Hold 5000 on seq 3 -> A-1 balance becomes 95000
    st3, b3 = await post(client, transfer_ev(sid, 3, amount=5000, minute=2, cp="A-2", rail="INTERNAL"))
    assert b3["decision"] == "HOLD" and b3["balance_after"] == 95000
    # Verdict FRAUD twice on ref_seq=3 -> refunds only ONCE (+5000 -> 100000)
    await post(client, {"session_id": sid, "seq": 4, "type": "ANALYST_VERDICT", "ts": ts(3), "received_at": ts(3), "ref_seq": 3, "verdict": "FRAUD"})
    await post(client, {"session_id": sid, "seq": 5, "type": "ANALYST_VERDICT", "ts": ts(4), "received_at": ts(4), "ref_seq": 3, "verdict": "FRAUD"})
    st6, b6 = await post(client, transfer_ev(sid, 6, amount=100, minute=5))
    assert b6["balance_after"] == 99900


# ===========================================================================
# 5. Regression tests for compiler/validation/session hardening
# ===========================================================================

@pytest.mark.parametrize(
    "phrase,expected",
    [
        ("the amount is greater than or equal to 5000", {"fact": "event.amount", "op": "gte", "value": 5000}),
        ("the amount is less than or equal to 250", {"fact": "event.amount", "op": "lte", "value": 250}),
        ("the login failed", {"fact": "event.success", "op": "eq", "value": False}),
        ("the login did not succeed", {"fact": "event.success", "op": "eq", "value": False}),
        ("the event was made outside the customer's home city", {"fact": "txn.geo_is_home", "op": "eq", "value": False}),
        ("outside the customer's usual city", {"fact": "txn.geo_is_home", "op": "eq", "value": False}),
    ],
)
def test_hardened_compiler_phrases(phrase: str, expected: dict):
    assert compile_rule_text("If " + phrase + TAIL)["when"] == expected


def test_compile_ruleset_rejects_invalid_default_and_metadata():
    from app.compiler import compile_ruleset

    with pytest.raises(CompilationError):
        compile_ruleset({"version": "1", "default": {"decision": "MAYBE", "reason": "NONE"}, "rules": []})
    with pytest.raises(CompilationError):
        compile_ruleset({"version": "1", "default": {"decision": "APPROVE", "reason": "BAD_RSN"}, "rules": []})
    with pytest.raises(CompilationError):
        compile_ruleset(
            {
                "version": "1",
                "default": {"decision": "APPROVE", "reason": "NONE"},
                "rules": [{"id": "", "priority": 1, "enabled": True, "text": "If the amount is 1 or more, hold it for the analysts as mule activity and keep checking the rest."}],
            }
        )
    with pytest.raises(CompilationError):
        compile_ruleset(
            {
                "version": "1",
                "default": {"decision": "APPROVE", "reason": "NONE"},
                "rules": [{"id": "R1", "priority": True, "enabled": True, "text": "If the amount is 1 or more, hold it for the analysts as mule activity and keep checking the rest."}],
            }
        )


async def test_duplicate_accounts_and_late_session_start_rejected(client: httpx.AsyncClient):
    sid_dup = new_sid()
    st_dup, body_dup = await post(
        client,
        start_ev(
            sid_dup,
            accounts=[
                {"account_id": "A-1", "customer_id": "C-1", "balance": 100},
                {"account_id": "A-1", "customer_id": "C-2", "balance": 200},
            ],
        ),
    )
    assert (st_dup, body_dup) == (400, {"error": "INVALID_FIELD"})

    sid = new_sid()
    assert (await post(client, start_ev(sid)))[0] == 200
    # Late SESSION_START with seq=2 must be rejected 400 INVALID_FIELD
    st_late, body_late = await post(client, start_ev(sid, seq=2))
    assert (st_late, body_late) == (400, {"error": "INVALID_FIELD"})

    # Malformed default on SESSION_START returns 422 without crashing and falls back safely
    sid_bad_def = new_sid()
    st_def, body_def = await post(
        client,
        start_ev(sid_bad_def, rules={"version": "X", "default": {"decision": "BOGUS", "reason": "NONE"}, "rules": []}),
    )
    assert (st_def, body_def) == (422, {"error": "COMPILATION_FAILED"})
    st_tr, body_tr = await post(client, transfer_ev(sid_bad_def, 2, amount=10, minute=1))
    assert st_tr == 200 and body_tr["decision"] == "APPROVE"


async def test_session_manager_evicts_ended_sessions_only():
    from app.session import SessionManager

    mgr = SessionManager(max_sessions=2)
    await mgr.handle_event(start_ev("E-1"))
    await mgr.handle_event({"session_id": "E-1", "seq": 2, "type": "SESSION_END", "ts": ts(1), "received_at": ts(1)})
    await mgr.handle_event(start_ev("E-2"))  # active (not ended)
    await mgr.handle_event(start_ev("E-3"))  # triggers eviction of ended E-1
    assert "E-1" not in mgr._sessions
    assert "E-2" in mgr._sessions and "E-3" in mgr._sessions


async def test_concurrent_hold_reservation_and_capacity_race(client: httpx.AsyncClient):
    import random

    sid = new_sid()
    rules = {
        "version": "RACE-1",
        "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": [
            {
                "id": "R-HOLD-ALL",
                "priority": 1,
                "enabled": True,
                "text": "If the amount is 3000 or more, hold it for the analysts as mule activity and keep checking the rest.",
            }
        ],
    }
    await post(
        client,
        start_ev(
            sid,
            rules=rules,
            cap=2,
            accounts=[
                {"account_id": "A-1", "customer_id": "C-100", "balance": 10000},
                {"account_id": "A-2", "customer_id": "C-200", "balance": 0},
            ],
        ),
    )
    evs = [transfer_ev(sid, s, amount=3000, minute=s, cp="A-2", rail="INTERNAL") for s in range(2, 12)]
    random.Random(42).shuffle(evs)
    res = await asyncio.gather(*(post(client, e) for e in evs))
    by_seq = {e["seq"]: body for e, (st, body) in zip(evs, res) if st == 200}
    assert len(by_seq) == 10
    assert by_seq[2]["decision"] == "HOLD" and by_seq[2]["balance_after"] == 7000
    assert by_seq[3]["decision"] == "HOLD" and by_seq[3]["balance_after"] == 4000
    assert by_seq[4]["decision"] == "APPROVE" and by_seq[4]["reason_codes"] == ["HOLD_CAPACITY_EXCEEDED"]
    assert by_seq[4]["balance_after"] == 1000
    for s in range(5, 12):
        assert by_seq[s]["decision"] == "DECLINE" and by_seq[s]["reason_codes"] == ["INSUFFICIENT_FUNDS"]
        assert by_seq[s]["balance_after"] == 1000
