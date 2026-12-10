"""Concurrency (50+ requests), DoS protection, huge-seq, and memory-eviction stress tests."""

from __future__ import annotations

import asyncio
import json
import random
import time
import uuid

import httpx
import pytest

from app import main as app_main
from app.compiler import MAX_RULE_TEXT_LENGTH, MAX_RULES_PER_RULESET, CompilationError, compile_rule_text, compile_ruleset
from app.main import app
from app.session import SessionManager

pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
async def client():
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://t", timeout=15) as c:
        yield c


def ts(minute: int, hour: int = 22) -> str:
    hour += minute // 60
    minute %= 60
    day = 10 + hour // 24
    hour %= 24
    return f"2026-12-{day:02d}T{hour:02d}:{minute:02d}:00+06:00"


def cust(cid: str = "C-1") -> dict:
    return {
        "id": cid,
        "segment": "SALARIED",
        "age_band": "26-35",
        "account_age_days": 500,
        "last_active_days": 1,
        "avg_monthly_out": 20000,
        "home_geo": "Dhaka",
    }


def make_start(sid: str, accounts: list[dict], rules: dict | None = None, cap: int = 10, gap: int = 150) -> dict:
    return {
        "session_id": sid,
        "seq": 1,
        "type": "SESSION_START",
        "ts": ts(0),
        "received_at": ts(0),
        "config": {
            "night_start": ts(0),
            "night_end": ts(240),
            "hold_capacity_per_hour": cap,
            "gap_timeout_ms": gap,
            "accounts": accounts,
            "rules": rules or {"version": "S-1", "default": {"decision": "APPROVE", "reason": "NONE"}, "rules": []},
        },
    }


def make_transfer(sid: str, seq: int, amount: int, minute: int, acct: str = "A-1", cp: str = "A-2", rail: str = "INTERNAL", cid: str = "C-1") -> dict:
    return {
        "session_id": sid,
        "seq": seq,
        "type": "TRANSFER",
        "ts": ts(minute),
        "received_at": ts(minute),
        "customer": cust(cid),
        "account_id": acct,
        "amount": amount,
        "rail": rail,
        "device_id": "D-1",
        "geo": "Dhaka",
        "counterparty": {"account_id": cp, "bank": "Byte City Bank", "name": "Peer", "first_seen": None},
    }


async def post(c: httpx.AsyncClient, ev: dict) -> tuple[int, dict]:
    r = await c.post("/decide", json=ev)
    return r.status_code, r.json()


# ---------------------------------------------------------------------------
# 1 & 2. 50+ concurrent requests across isolated sessions, HOLDs, transfers, dups
# ---------------------------------------------------------------------------

async def test_60_concurrent_requests_multi_session_isolation_holds_transfers_dups(client: httpx.AsyncClient):
    sids = [f"CONC-{uuid.uuid4().hex[:8]}" for _ in range(3)]
    rules = {
        "version": "C-1",
        "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": [
            {
                "id": "R-HOLD-2K",
                "priority": 10,
                "enabled": True,
                "text": "If the amount is 2000 or more, hold it for the analysts as mule activity and keep checking the rest.",
            }
        ],
    }

    await asyncio.gather(
        *(
            post(
                client,
                make_start(
                    sid,
                    accounts=[
                        {"account_id": "A-1", "customer_id": "C-1", "balance": 10000},
                        {"account_id": "A-2", "customer_id": "C-2", "balance": 0},
                    ],
                    rules=rules,
                    cap=2,  # first 2 HOLDs per session; 3rd+ hits HOLD_CAPACITY_EXCEEDED -> APPROVE
                ),
            )
            for sid in sids
        )
    )

    # 3 sessions * (15 transfers + 5 duplicate replays) = 60 concurrent HTTP requests!
    # Transfers seq 2..16 of 1000 Taka each on 10000 balance (plus seq 2..3 are 2000 Taka HOLDs -> wait:
    # let's make seq 2,3 = 2000 (HOLD, total 4000), seq 4..16 = 1000 (APPROVE up to remaining 6000 -> seq 4..9 APPROVE, seq 10..16 INSUFFICIENT_FUNDS)).
    requests: list[tuple[str, dict]] = []
    for sid in sids:
        txs = []
        for s in range(2, 17):
            amt = 2000 if s in (2, 3) else 1000
            txs.append(make_transfer(sid, s, amt, s, acct="A-1", cp="A-2", rail="INTERNAL"))
        dups = [dict(tx, received_at=ts(50 + idx)) for idx, tx in enumerate(txs[:5])]
        for ev in txs + dups:
            requests.append((sid, ev))

    assert len(requests) == 60
    random.Random(99).shuffle(requests)

    responses = await asyncio.gather(*(post(client, ev) for _, ev in requests))

    per_session: dict[str, dict[int, list[dict]]] = {sid: {} for sid in sids}
    for (sid, ev), (st, body) in zip(requests, responses):
        assert st == 200
        per_session[sid].setdefault(ev["seq"], []).append(body)

    for sid in sids:
        by_seq = per_session[sid]
        # Every duplicate replay returned the exact same body
        for seq, bodies in by_seq.items():
            for b in bodies[1:]:
                assert b == bodies[0], (sid, seq)

        assert by_seq[2][0]["decision"] == "HOLD" and by_seq[2][0]["balance_after"] == 8000
        assert by_seq[3][0]["decision"] == "HOLD" and by_seq[3][0]["balance_after"] == 6000
        for s in range(4, 10):
            assert by_seq[s][0]["decision"] == "APPROVE"
            assert by_seq[s][0]["balance_after"] == 6000 - (s - 3) * 1000
        for s in range(10, 17):
            assert by_seq[s][0]["decision"] == "DECLINE"
            assert by_seq[s][0]["reason_codes"] == ["INSUFFICIENT_FUNDS"]
            assert by_seq[s][0]["balance_after"] == 0

        # Release HOLD seq 2 as LEGIT -> A-2 gets +2000 (total 6000 approved + 2000 released = 8000)
        # Release HOLD seq 3 as FRAUD -> A-1 refunded +2000 (total A-1 = 2000, A-2 = 8000, sum = 10000!)
        await post(client, {"session_id": sid, "seq": 17, "type": "ANALYST_VERDICT", "ts": ts(20), "received_at": ts(20), "ref_seq": 2, "verdict": "LEGIT"})
        await post(client, {"session_id": sid, "seq": 18, "type": "ANALYST_VERDICT", "ts": ts(21), "received_at": ts(21), "ref_seq": 3, "verdict": "FRAUD"})

        # Check conserved balances via bill pay on A-2 and A-1
        _, b_a2 = await post(client, {"session_id": sid, "seq": 19, "type": "BILL_PAY", "ts": ts(22), "received_at": ts(22), "customer": cust("C-2"), "account_id": "A-2", "amount": 8000, "biller_category": "GAS"})
        assert b_a2["decision"] == "APPROVE" and b_a2["balance_after"] == 0
        _, b_a1 = await post(client, {"session_id": sid, "seq": 20, "type": "BILL_PAY", "ts": ts(23), "received_at": ts(23), "customer": cust("C-1"), "account_id": "A-1", "amount": 2000, "biller_category": "GAS"})
        assert b_a1["decision"] == "APPROVE" and b_a1["balance_after"] == 0


# ---------------------------------------------------------------------------
# 3. DoS protections: MAX_REQUEST_BYTES, ReDoS, rule length/nesting bounds
# ---------------------------------------------------------------------------

async def test_max_request_bytes_rejects_oversized_payload(client: httpx.AsyncClient, monkeypatch):
    monkeypatch.setattr(app_main, "MAX_REQUEST_BYTES", 512)
    big = json.dumps({"session_id": "S-BIG", "seq": 1, "pad": "x" * 1024}).encode("utf-8")

    # With Content-Length header
    r1 = await client.post("/decide", content=big, headers={"Content-Type": "application/json"})
    assert r1.status_code == 413 and r1.json() == {"error": "PAYLOAD_TOO_LARGE"}

    # Streamed without Content-Length (async generator body)
    async def gen():
        yield b'{"pad":"'
        yield b"a" * 600
        yield b'"}'

    r2 = await client.post("/decide", content=gen(), headers={"Content-Type": "application/json"})
    assert r2.status_code == 413 and r2.json() == {"error": "PAYLOAD_TOO_LARGE"}


def test_compiler_redos_resistance_and_length_nesting_bounds():
    # Previous ReDoS trigger: trailing spaces/commas before non-filler must complete instantaneously
    t0 = time.perf_counter()
    with pytest.raises(CompilationError):
        compile_rule_text("If the amount is" + " " * 80 + "x, hold it for the analysts as mule activity and keep checking the rest.")
    with pytest.raises(CompilationError):
        compile_rule_text("If " + "," * 80 + "x, hold it for the analysts as mule activity and keep checking the rest.")
    assert time.perf_counter() - t0 < 0.25

    # Exceeding MAX_RULE_TEXT_LENGTH rejected
    too_long = "If the amount is 1 or more " + ("and the amount is 1 or more " * 350) + ", hold it for the analysts as mule activity and keep checking the rest."
    assert len(too_long) > MAX_RULE_TEXT_LENGTH
    with pytest.raises(CompilationError):
        compile_rule_text(too_long)

    # Exceeding MAX_RULES_PER_RULESET rejected
    one_rule = "If the amount is 1 or more, hold it for the analysts as mule activity and keep checking the rest."
    many_rules = [{"id": f"R-{i}", "priority": i, "enabled": True, "text": one_rule} for i in range(MAX_RULES_PER_RULESET + 1)]
    with pytest.raises(CompilationError):
        compile_ruleset({"version": "V", "default": {"decision": "APPROVE", "reason": "NONE"}, "rules": many_rules})

    # Deep nesting > 12 rejected
    deep_cond = "(" * 15 + "the amount is 1 or more" + ")" * 15
    with pytest.raises(CompilationError):
        compile_rule_text(f"If {deep_cond}, hold it for the analysts as mule activity and keep checking the rest.")


# ---------------------------------------------------------------------------
# 5 & 6. Huge sequence numbers (O(1) gap jump), adversarial & malformed payloads
# ---------------------------------------------------------------------------

async def test_huge_sequence_number_gap_timeout_and_stale_seq(client: httpx.AsyncClient):
    sid = f"HUGE-{uuid.uuid4().hex[:8]}"
    assert (await post(client, make_start(sid, accounts=[{"account_id": "A-1", "customer_id": "C-1", "balance": 10000}], gap=100)))[0] == 200

    huge_seq = 10_000_000_000  # 10 billion — must NOT hang or OOM!
    t0 = time.perf_counter()
    ev_huge = make_transfer(sid, huge_seq, amount=500, minute=1, cp="X-EXT", rail="NPSB")
    st, body = await post(client, ev_huge)
    elapsed = time.perf_counter() - t0
    assert st == 200 and body["balance_after"] == 9500
    assert elapsed < 1.5

    # Late arrivals for skipped seqs below huge_seq return 409 STALE_SEQ in O(1)
    for stale in (2, 1000, huge_seq - 1):
        st_s, b_s = await post(client, make_transfer(sid, stale, amount=500, minute=1, cp="X-EXT", rail="NPSB"))
        assert (st_s, b_s) == (409, {"error": "STALE_SEQ"})

    # Idempotent replay of huge_seq still returns exact original body
    st_dup, b_dup = await post(client, dict(ev_huge, received_at=ts(9)))
    assert (st_dup, b_dup) == (200, body)


async def test_adversarial_deep_json_and_invalid_content_length(client: httpx.AsyncClient):
    # Deeply nested JSON returns 400 cleanly without crashing
    deep_json = b'{"a":' * 1200 + b"1" + b"}" * 1200
    r = await client.post("/decide", content=deep_json, headers={"Content-Type": "application/json"})
    assert r.status_code == 400 and r.json()["error"] in ("MALFORMED_JSON", "MISSING_FIELD")

    # Invalid Content-Length header rejected cleanly
    r2 = await client.post("/decide", content=b"{}", headers={"Content-Type": "application/json", "Content-Length": "abc"})
    assert r2.status_code == 400 and r2.json() == {"error": "MALFORMED_JSON"}

    # Invalid UTF-8 bytes
    r3 = await client.post("/decide", content=b"\xff\xfe\xfd", headers={"Content-Type": "application/json"})
    assert r3.status_code == 400 and r3.json() == {"error": "MALFORMED_JSON"}


# ---------------------------------------------------------------------------
# 4 & 6. Bounded SessionStore eviction & memory-growth safety
# ---------------------------------------------------------------------------

async def test_session_eviction_respects_ttl_and_preserves_active_and_replay():
    # With TTL=300s, recently ended sessions are NOT evicted even if max_sessions is reached
    mgr_ttl = SessionManager(max_sessions=2, session_ttl_s=300.0)
    await mgr_ttl.handle_event(make_start("S-1", [{"account_id": "A-1", "customer_id": "C-1", "balance": 1000}]))
    end_ev = {"session_id": "S-1", "seq": 2, "type": "SESSION_END", "ts": ts(1), "received_at": ts(1)}
    await mgr_ttl.handle_event(end_ev)
    await mgr_ttl.handle_event(make_start("S-2", [{"account_id": "A-1", "customer_id": "C-1", "balance": 1000}]))
    await mgr_ttl.handle_event(make_start("S-3", [{"account_id": "A-1", "customer_id": "C-1", "balance": 1000}]))
    assert "S-1" in mgr_ttl._sessions  # preserved for duplicate replay within TTL
    assert await mgr_ttl.handle_event(dict(end_ev, received_at=ts(5))) == (
        200,
        {"decision": "ACK", "reason_codes": ["NONE"], "matched_rules": [], "actions": []},
    )

    # With TTL=0s, 150 sequential ended sessions stay bounded under max_sessions=20,
    # while active sessions are NEVER evicted!
    mgr_bounded = SessionManager(max_sessions=20, session_ttl_s=0.0)
    await mgr_bounded.handle_event(make_start("ACTIVE-KEEP", [{"account_id": "A-1", "customer_id": "C-1", "balance": 5000}]))
    for i in range(150):
        sid = f"ENDED-{i}"
        await mgr_bounded.handle_event(make_start(sid, [{"account_id": "A-1", "customer_id": "C-1", "balance": 1000}]))
        await mgr_bounded.handle_event({"session_id": sid, "seq": 2, "type": "SESSION_END", "ts": ts(1), "received_at": ts(1)})
    assert len(mgr_bounded._sessions) <= 20
    assert "ACTIVE-KEEP" in mgr_bounded._sessions
