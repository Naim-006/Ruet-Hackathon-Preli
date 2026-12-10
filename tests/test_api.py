"""End-to-end tests through HTTP (httpx + ASGI) against the real FastAPI app."""

from __future__ import annotations

import asyncio
import copy
import json
import random
import uuid
from pathlib import Path

import httpx
import pytest

from app.main import app

pytestmark = pytest.mark.anyio

NIGHT0 = json.loads((Path(__file__).parent / "fixtures" / "Night_Watch_Night_0.json").read_text())
ACK = {"decision": "ACK", "reason_codes": ["NONE"], "matched_rules": [], "actions": []}


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
async def client():
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://t", timeout=10) as c:
        yield c


def ts(minute: int, hour: int = 22) -> str:
    hour += minute // 60
    minute %= 60
    day = 10 + hour // 24
    return f"2026-12-{day:02d}T{hour % 24:02d}:{minute:02d}:00+06:00"


CUST = {"id": "C-1", "segment": "SALARIED", "age_band": "26-35", "account_age_days": 900,
        "last_active_days": 1, "avg_monthly_out": 30000, "home_geo": "Dhaka"}
CUST2 = dict(CUST, id="C-2", home_geo="Rajshahi")

RULES = {
    "version": "T-1", "default": {"decision": "APPROVE", "reason": "NONE"},
    "rules": [
        {"id": "R-BIG", "priority": 10, "enabled": True,
         "text": "If the amount is 50000 Taka or more, hold it for the analysts as a social engineering scam, and keep checking the rest."},
        {"id": "R-FRZ", "priority": 20, "enabled": True,
         "text": "If the amount is 77777 Taka or more, decline it as an account takeover, freeze the account, and don't check any further rules."},
        {"id": "R-FRAUDCP", "priority": 5, "enabled": True,
         "text": "If the analysts have confirmed the payee as a fraudster, decline it as mule activity and don't check any further rules."},
    ],
}


def start(sid: str, rules=None, accounts=None, cap: int = 5, gap: int = 300) -> dict:
    return {"session_id": sid, "seq": 1, "type": "SESSION_START", "ts": ts(0), "received_at": ts(0),
            "config": {"night_start": ts(0), "night_end": ts(300), "hold_capacity_per_hour": cap,
                       "gap_timeout_ms": gap,
                       "accounts": accounts or [{"account_id": "A-1", "customer_id": "C-1", "balance": 100000},
                                                {"account_id": "A-2", "customer_id": "C-2", "balance": 1000}],
                       "rules": rules or RULES}}


def transfer(sid, seq, amount, minute, cp="X-9", rail="NPSB", acct="A-1", cust=CUST, first_seen=None, memo=None):
    ev = {"session_id": sid, "seq": seq, "type": "TRANSFER", "ts": ts(minute), "received_at": ts(minute),
          "customer": cust, "account_id": acct, "amount": amount, "rail": rail, "device_id": "D-1",
          "geo": "Dhaka", "counterparty": {"account_id": cp, "bank": "B", "name": "N", "first_seen": first_seen}}
    if memo is not None:
        ev["memo"] = memo
    return ev


def simple(sid, seq, typ, minute, **extra):
    ev = {"session_id": sid, "seq": seq, "type": typ, "ts": ts(minute), "received_at": ts(minute)}
    ev.update(extra)
    return ev


async def post(c, ev):
    r = await c.post("/decide", json=ev)
    return r.status_code, r.json()


def new_sid():
    return "S-" + uuid.uuid4().hex[:10]


# --------------------------------------------------------------------------- basics

async def test_health(client):
    r = await client.get("/health")
    assert r.status_code == 200 and r.json() == {"status": "ok"}


async def test_night0_exact_replay(client):
    """Every delivery of the official practice night, OOO wave sent concurrently."""
    sid = new_sid()
    deliveries = copy.deepcopy(NIGHT0["deliveries"])
    for d in deliveries:
        d["event"]["session_id"] = sid
    i = 0
    while i < len(deliveries):
        d = deliveries[i]
        if d["wave"] == "ooo":
            wave = [x for x in deliveries[i:] if x["wave"] == "ooo" and x.get("block") == d.get("block")]
            order = NIGHT0["waves"][0]["order"]
            by_seq = {x["event"]["seq"]: x for x in wave}

            async def send(x, delay):
                await asyncio.sleep(delay)
                return x, await post(client, x["event"])

            results = await asyncio.gather(*(send(by_seq[s], 0.02 * k) for k, s in enumerate(order)))
            for x, (st, body) in results:
                assert st == x["status"]
                assert body == x["body"]
            i += len(wave)
            continue
        st, body = await post(client, d["event"])
        assert st == d["status"], d["event"]["seq"]
        exp = d["body"]
        for k in ("decision", "reason_codes", "matched_rules", "actions", "balance_after", "facts"):
            if k in exp:
                assert body.get(k) == exp[k], (d["event"]["seq"], k, body)
        i += 1


# --------------------------------------------------------------------------- validation

async def test_validation_errors(client):
    r = await client.post("/decide", content=b"{not json")
    assert (r.status_code, r.json()) == (400, {"error": "MALFORMED_JSON"})
    r = await client.post("/decide", content=b"[1,2]")
    assert (r.status_code, r.json()) == (400, {"error": "MALFORMED_JSON"})
    sid = new_sid()
    assert await post(client, simple(sid, 2, "SIM_SWAP", 1, customer=CUST)) == (400, {"error": "UNKNOWN_SESSION"})
    assert (await post(client, start(sid)))[0] == 200
    bad = simple(sid, 2, "TELEPORT", 1)
    assert await post(client, bad) == (400, {"error": "UNKNOWN_TYPE"})
    ev = transfer(sid, 2, 100, 1)
    del ev["amount"]
    assert await post(client, ev) == (400, {"error": "MISSING_FIELD"})
    ev = transfer(sid, 2, 100, 1)
    ev["counterparty"]["first_seen"] = None  # present-null first_seen is valid
    ev["memo"] = None                        # optional memo may be null
    ev2 = transfer(sid, 2, 100, 1)
    ev2["amount"] = None
    assert await post(client, ev2) == (400, {"error": "MISSING_FIELD"})
    for field, val in (("amount", 0), ("amount", -5), ("amount", 10.5), ("amount", "100"), ("rail", "SWIFT"), ("ts", "2026-12-10 22:01")):
        e = transfer(sid, 2, 100, 1)
        e[field] = val
        assert await post(client, e) == (400, {"error": "INVALID_FIELD"}), field
    e = transfer(sid, 2, 100, 1)
    del e["counterparty"]["first_seen"]
    assert await post(client, e) == (400, {"error": "MISSING_FIELD"})
    assert await post(client, transfer(sid, 2, 100, 1, acct="A-404")) == (400, {"error": "UNKNOWN_ACCOUNT"})
    assert await post(client, transfer(sid, 2, 100, 1, cp="A-404", rail="INTERNAL")) == (400, {"error": "UNKNOWN_ACCOUNT"})
    # None of the 400s consumed seq 2: a valid seq 2 is processed normally.
    st, body = await post(client, ev)
    assert st == 200 and body["decision"] == "APPROVE" and body["balance_after"] == 99900


# --------------------------------------------------------------------------- idempotency / ordering

async def test_duplicates_and_mismatch(client):
    sid = new_sid()
    await post(client, start(sid))
    ev = transfer(sid, 2, 60000, 1)
    first = await post(client, ev)
    assert first[0] == 200 and first[1]["decision"] == "HOLD" and first[1]["balance_after"] == 40000
    dup = dict(ev, received_at=ts(3))  # network re-delivery
    assert await post(client, dup) == first
    changed = dict(ev, amount=60001)
    assert await post(client, changed) == (409, {"error": "PAYLOAD_MISMATCH"})
    # Rules change; a duplicate still gets the original answer and no second debit.
    upd = simple(sid, 3, "RULES_UPDATE", 2, rules={"version": "x", "default": {"decision": "DECLINE", "reason": "NONE"}, "rules": []})
    assert await post(client, upd) == (200, ACK)
    assert await post(client, ev) == first
    st, body = await post(client, transfer(sid, 4, 10, 3))
    assert body["decision"] == "DECLINE" and body["balance_after"] == 40000


async def test_422_takes_its_turn_and_keeps_rules(client):
    sid = new_sid()
    await post(client, start(sid))
    bad = simple(sid, 2, "RULES_UPDATE", 1, rules={"version": "x", "default": {"decision": "DECLINE", "reason": "NONE"},
                                                    "rules": [{"id": "Q", "priority": 1, "enabled": True, "text": "Purple elephants dance."}]})
    assert await post(client, bad) == (422, {"error": "COMPILATION_FAILED"})
    assert await post(client, bad) == (422, {"error": "COMPILATION_FAILED"})
    st, body = await post(client, transfer(sid, 3, 60000, 2))   # previous rules (R-BIG) still live
    assert body["decision"] == "HOLD" and body["matched_rules"] == ["R-BIG"]


async def test_failed_session_start_uses_default(client):
    sid = new_sid()
    rules = {"version": "x", "default": {"decision": "DECLINE", "reason": "NONE"},
             "rules": [{"id": "Q", "priority": 1, "enabled": True, "text": "Purple elephants dance."}]}
    assert await post(client, start(sid, rules=rules)) == (422, {"error": "COMPILATION_FAILED"})
    st, body = await post(client, transfer(sid, 2, 10, 1))
    assert st == 200 and body["decision"] == "DECLINE" and body["reason_codes"] == ["NONE"]


async def test_out_of_order_and_gap_timeout(client):
    sid = new_sid()
    await post(client, start(sid, gap=300))
    loop = asyncio.get_running_loop()
    t0 = loop.time()
    # seq 2 is lost; 4 and 3 arrive out of order.
    r4, r3 = await asyncio.gather(post(client, transfer(sid, 4, 1000, 4)), post(client, transfer(sid, 3, 1000, 3)))
    assert loop.time() - t0 >= 0.25  # waited for seq 2 before giving it up
    assert r3[1]["balance_after"] == 99000 and r4[1]["balance_after"] == 98000
    # Late copy of the given-up seq 2.
    assert await post(client, transfer(sid, 2, 1000, 2)) == (409, {"error": "STALE_SEQ"})
    # Next in-order event flows straight through.
    st, body = await post(client, transfer(sid, 5, 1000, 5))
    assert body["balance_after"] == 97000


async def test_several_missing_seqs_given_up_together(client):
    sid = new_sid()
    await post(client, start(sid, gap=300))
    loop = asyncio.get_running_loop()
    t0 = loop.time()
    st, body = await post(client, transfer(sid, 6, 1000, 6))   # 2..5 all lost
    assert st == 200 and body["balance_after"] == 99000
    assert loop.time() - t0 < 1.0
    for s in (2, 3, 4, 5):
        assert (await post(client, transfer(sid, s, 1000, s)))[1] == {"error": "STALE_SEQ"}


async def test_duplicate_while_buffered(client):
    sid = new_sid()
    await post(client, start(sid, gap=2000))
    ev3 = transfer(sid, 3, 500, 3)
    task_a = asyncio.create_task(post(client, ev3))
    await asyncio.sleep(0.05)
    task_b = asyncio.create_task(post(client, ev3))
    await asyncio.sleep(0.05)
    await post(client, transfer(sid, 2, 500, 2))
    a, b = await asyncio.gather(task_a, task_b)
    assert a == b and a[1]["balance_after"] == 99000


# --------------------------------------------------------------------------- ledger

async def test_hold_verdicts_internal_and_confirmed_fraud(client):
    sid = new_sid()
    await post(client, start(sid))
    # Held INTERNAL transfer: receiver is credited only on LEGIT.
    st, b = await post(client, transfer(sid, 2, 50000, 1, cp="A-2", rail="INTERNAL"))
    assert b["decision"] == "HOLD" and b["balance_after"] == 50000
    st, b = await post(client, simple(sid, 3, "ANALYST_VERDICT", 2, ref_seq=2, verdict="LEGIT"))
    assert (st, b) == (200, ACK)
    st, b = await post(client, simple(sid, 4, "SALARY_CREDIT", 3, customer=CUST2, account_id="A-2", amount=1, source="ACME"))
    assert b["decision"] == "APPROVE" and b["balance_after"] == 51001
    # Repeat verdict: no more money effect.
    await post(client, simple(sid, 5, "ANALYST_VERDICT", 4, ref_seq=2, verdict="FRAUD"))
    st, b = await post(client, simple(sid, 6, "REMITTANCE_IN", 5, customer=CUST, account_id="A-1", amount=1, source_country="AE"))
    assert b["balance_after"] == 50001
    # Held external transfer refunded on FRAUD, and its payee becomes confirmed fraud.
    st, b = await post(client, transfer(sid, 7, 50000, 6, cp="X-BAD"))
    assert b["decision"] == "HOLD" and b["balance_after"] == 1
    await post(client, simple(sid, 8, "ANALYST_VERDICT", 7, ref_seq=7, verdict="FRAUD"))
    st, b = await post(client, transfer(sid, 9, 10, 8, cp="X-BAD"))
    assert b["decision"] == "DECLINE" and b["matched_rules"] == ["R-FRAUDCP"]
    assert b["reason_codes"] == ["MULE_ACTIVITY"] and b["balance_after"] == 50001
    assert b["facts"]["counterparty.confirmed_fraud"] is True


async def test_approved_internal_transfer_conserves_money(client):
    sid = new_sid()
    await post(client, start(sid))
    st, b = await post(client, transfer(sid, 2, 30000, 1, cp="A-2", rail="INTERNAL"))
    assert b["decision"] == "APPROVE" and b["balance_after"] == 70000
    st, b = await post(client, simple(sid, 3, "BILL_PAY", 2, customer=CUST2, account_id="A-2", amount=31000, biller_category="GAS"))
    assert b["decision"] == "APPROVE" and b["balance_after"] == 0


async def test_freeze_and_insufficient_funds(client):
    sid = new_sid()
    await post(client, start(sid, accounts=[{"account_id": "A-1", "customer_id": "C-1", "balance": 200000},
                                            {"account_id": "A-2", "customer_id": "C-2", "balance": 1000}]))
    st, b = await post(client, transfer(sid, 2, 80000, 1))
    assert b["decision"] == "DECLINE" and b["matched_rules"] == ["R-BIG", "R-FRZ"]
    assert b["actions"] == [{"type": "FREEZE", "account_id": "A-1"}] and b["balance_after"] == 200000
    assert b["reason_codes"] == ["SOCIAL_ENGINEERING_SCAM", "ACCOUNT_TAKEOVER"]
    st, b = await post(client, transfer(sid, 3, 10, 2))
    assert (b["decision"], b["reason_codes"], b["matched_rules"], b["actions"]) == ("DECLINE", ["ACCOUNT_FROZEN"], [], [])
    st, b = await post(client, simple(sid, 4, "SALARY_CREDIT", 3, customer=CUST, account_id="A-1", amount=5, source="X"))
    assert b["decision"] == "APPROVE" and b["balance_after"] == 200005
    st, b = await post(client, simple(sid, 5, "MFS_CASHOUT", 4, customer=CUST2, account_id="A-2", amount=1001, agent_id="AG", geo="Dhaka"))
    assert (b["decision"], b["reason_codes"], b["balance_after"]) == ("DECLINE", ["INSUFFICIENT_FUNDS"], 1000)


async def test_hold_capacity_per_dhaka_hour(client):
    sid = new_sid()
    await post(client, start(sid, cap=1, accounts=[{"account_id": "A-1", "customer_id": "C-1", "balance": 1000000},
                                                   {"account_id": "A-2", "customer_id": "C-2", "balance": 0}]))
    st, b = await post(client, transfer(sid, 2, 50000, 10, cp="X-1"))
    assert b["decision"] == "HOLD"
    await post(client, simple(sid, 3, "ANALYST_VERDICT", 11, ref_seq=2, verdict="FRAUD"))  # capacity does not come back
    st, b = await post(client, transfer(sid, 4, 50000, 20))
    assert (b["decision"], b["reason_codes"], b["matched_rules"]) == ("APPROVE", ["HOLD_CAPACITY_EXCEEDED"], ["R-BIG"])
    st, b = await post(client, transfer(sid, 5, 50000, 61))    # next Dhaka hour (23:01)
    assert b["decision"] == "HOLD"


# --------------------------------------------------------------------------- features across a rules update

async def test_features_see_history_from_before_update(client):
    sid = new_sid()
    await post(client, start(sid, rules={"version": "0", "default": {"decision": "APPROVE", "reason": "NONE"}, "rules": []}))
    for i, m in enumerate((1, 2, 3)):
        await post(client, simple(sid, 2 + i, "MFS_CASHOUT", m, customer=CUST, account_id="A-1", amount=100 * (i + 1), agent_id=f"AG-{i % 2}", geo="Dhaka"))
    rules = {"version": "1", "default": {"decision": "APPROVE", "reason": "NONE"}, "rules": [
        {"id": "R1", "priority": 1, "enabled": True,
         "text": "If the account made 3 or more MFS cash-outs in the 10 minutes before this one, hold it for the analysts as mule activity, and keep checking the rest."},
        {"id": "R2", "priority": 2, "enabled": True,
         "text": "If the number of different MFS agents that paid out cash-outs from the same account in the 90 minutes before this one, including this one, is 2 or more, decline it as mule activity and keep checking the rest."},
        {"id": "R3", "priority": 3, "enabled": False,
         "text": "If the amount is 1 or more, decline it as card testing and keep checking the rest."}]}
    await post(client, simple(sid, 5, "RULES_UPDATE", 4, rules=rules))
    st, b = await post(client, simple(sid, 6, "MFS_CASHOUT", 5, customer=CUST, account_id="A-1", amount=50, agent_id="AG-9", geo="Dhaka"))
    assert b["facts"] == {"f.cashouts_10m": 3, "f.agents_90m": 3}
    assert b["decision"] == "DECLINE" and b["matched_rules"] == ["R1", "R2"]
    assert b["reason_codes"] == ["MULE_ACTIVITY"]


# --------------------------------------------------------------------------- concurrency / isolation

async def test_rush_of_30_on_one_account_never_overspends(client):
    sid = new_sid()
    await post(client, start(sid, accounts=[{"account_id": "A-1", "customer_id": "C-1", "balance": 10000},
                                            {"account_id": "A-2", "customer_id": "C-2", "balance": 0}],
                             rules={"version": "0", "default": {"decision": "APPROVE", "reason": "NONE"}, "rules": []}))
    evs = [transfer(sid, s, 1000, s, cp="A-2", rail="INTERNAL") for s in range(2, 32)]
    random.Random(7).shuffle(evs)
    res = await asyncio.gather(*(post(client, e) for e in evs + evs[:5]))  # plus 5 duplicates
    by_seq: dict[int, dict] = {}
    for e, (st, b) in zip(evs + evs[:5], res):
        assert st == 200
        if e["seq"] in by_seq:
            assert by_seq[e["seq"]] == b
        by_seq[e["seq"]] = b
    approved = [s for s, b in by_seq.items() if b["decision"] == "APPROVE"]
    assert sorted(approved) == list(range(2, 12))   # exactly the first 10, in seq order
    assert all(by_seq[s]["reason_codes"] == ["INSUFFICIENT_FUNDS"] for s in range(12, 32))
    st, b = await post(client, simple(sid, 32, "BILL_PAY", 40, customer=CUST2, account_id="A-2", amount=10000, biller_category="GAS"))
    assert b["decision"] == "APPROVE" and b["balance_after"] == 0   # internal credits conserved money


async def test_sessions_are_isolated(client):
    sids = [new_sid() for _ in range(6)]
    await asyncio.gather(*(post(client, start(s)) for s in sids))
    res = await asyncio.gather(*(post(client, transfer(s, 2, 1000 * (i + 1), 1)) for i, s in enumerate(sids)))
    for i, (st, b) in enumerate(res):
        assert b["balance_after"] == 100000 - 1000 * (i + 1)
