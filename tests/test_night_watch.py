"""Comprehensive test suite for Night Watch API, compiler, facts, features, OOO, concurrency, and ledger."""

from __future__ import annotations

import asyncio
import json
import unittest
from pathlib import Path
from typing import Any

from app.compiler import CompilationError, compile_rule_text
from app.engine import eval_condition
from app.session import SessionManager


def make_customer(cid: str = "C-1", home_geo: str = "Dhaka", avg_out: int = 20000) -> dict[str, Any]:
    return {
        "id": cid,
        "segment": "SALARIED",
        "age_band": "26-35",
        "account_age_days": 500,
        "last_active_days": 2,
        "avg_monthly_out": avg_out,
        "home_geo": home_geo,
    }


def make_start(
    session_id: str,
    rules: list[dict[str, Any]],
    accounts: list[dict[str, Any]] | None = None,
    hold_cap: int = 2,
    gap_ms: int = 200,
    default_dec: str = "APPROVE",
    default_rsn: str = "NONE",
) -> dict[str, Any]:
    if accounts is None:
        accounts = [
            {"account_id": "A-1", "customer_id": "C-1", "balance": 100000},
            {"account_id": "A-2", "customer_id": "C-2", "balance": 50000},
        ]
    return {
        "session_id": session_id,
        "seq": 1,
        "type": "SESSION_START",
        "ts": "2026-12-10T22:00:00+06:00",
        "received_at": "2026-12-10T22:00:00+06:00",
        "config": {
            "night_start": "2026-12-10T22:00:00+06:00",
            "night_end": "2026-12-11T04:00:00+06:00",
            "hold_capacity_per_hour": hold_cap,
            "gap_timeout_ms": gap_ms,
            "accounts": accounts,
            "rules": {
                "version": "R-1",
                "default": {"decision": default_dec, "reason": default_rsn},
                "rules": rules,
            },
        },
    }


class TestNightWatch(unittest.IsolatedAsyncioTestCase):
    async def test_night_0_exact_replay_with_ooo(self) -> None:
        night0_path = Path(__file__).resolve().parent.parent / "problem_set" / "Night_Watch_Night_0.json"
        if not night0_path.exists():
            night0_path = Path(__file__).resolve().parent / "fixtures" / "Night_Watch_Night_0.json"
        data = json.loads(night0_path.read_text(encoding="utf-8"))
        mgr = SessionManager()

        deliveries = data["deliveries"]
        # Deliver seq 1 alone first as grader does
        st, body = await mgr.handle_event(deliveries[0]["event"])
        self.assertEqual(st, deliveries[0]["status"])
        self.assertEqual(body, deliveries[0]["body"])

        # Deliver seq 2
        st, body = await mgr.handle_event(deliveries[1]["event"])
        self.assertEqual(st, deliveries[1]["status"])
        self.assertEqual(body, deliveries[1]["body"])

        # Deliver OOO wave: seq 4 arrives BEFORE seq 3 (stagger 40ms)
        async def send_delayed(ev: dict[str, Any], delay: float) -> tuple[int, dict[str, Any]]:
            await asyncio.sleep(delay)
            return await mgr.handle_event(ev)

        res4, res3 = await asyncio.gather(
            send_delayed(deliveries[3]["event"], 0.0),   # seq 4 first!
            send_delayed(deliveries[2]["event"], 0.04),  # seq 3 arrives 40ms later!
        )
        self.assertEqual(res3[0], deliveries[2]["status"])
        self.assertEqual(res3[1], deliveries[2]["body"])
        self.assertEqual(res4[0], deliveries[3]["status"])
        self.assertEqual(res4[1], deliveries[3]["body"])

        # Deliver remaining seq 5, 6, 7
        for d in deliveries[4:]:
            st, body = await mgr.handle_event(d["event"])
            self.assertEqual(st, d["status"])
            exp = d["body"]
            for k in ("decision", "reason_codes", "matched_rules", "actions", "balance_after", "facts"):
                if k in exp:
                    self.assertEqual(body.get(k), exp[k], f"Mismatch on seq={d['event']['seq']} field={k}")
            if "explanation" in exp:
                self.assertIsInstance(body.get("explanation"), str)
                self.assertTrue(len(body["explanation"]) > 0)

    async def test_compiler_night0_exact_asts(self) -> None:
        r1 = compile_rule_text(
            "If the customer's SIM was swapped 60 minutes ago or less, and it's a transfer to a payee "
            "they have never paid before, and on top of both of those either the amount is 50000 Taka "
            "or more or the account has already sent 1 or more outgoing payments (transfers, MFS cash-outs, "
            "card payments or bill payments) in the 10 minutes before this one, then decline it as an "
            "account takeover, freeze the account, and don't check any further rules."
        )
        self.assertEqual(r1["then"], {"decision": "DECLINE", "reason": "ACCOUNT_TAKEOVER", "freeze": True})
        self.assertTrue(r1["stop"])
        self.assertTrue(
            eval_condition(
                r1["when"],
                {
                    "f.mins_since_sim_swap": 30,
                    "counterparty.is_new": True,
                    "event.amount": 1000,
                    "f.out_count_10m": 1,
                },
            )
        )
        self.assertFalse(
            eval_condition(
                r1["when"],
                {
                    "f.mins_since_sim_swap": 30,
                    "counterparty.is_new": True,
                    "event.amount": 1000,
                    "f.out_count_10m": 0,
                },
            )
        )

        r2 = compile_rule_text(
            "Decline it as an account takeover and freeze the account when three things come together: "
            "the customer's latest SIM swap was 60 minutes ago or less, it's a transfer to a payee this "
            "customer has never paid before, and either the amount is at least 50000 Taka or this account "
            "already made at least 1 outgoing payment (a transfer, MFS cash-out, card payment or bill payment) "
            "in the 10 minutes before this one. Once that matches, don't check any further rules."
        )
        self.assertEqual(r2["then"], {"decision": "DECLINE", "reason": "ACCOUNT_TAKEOVER", "freeze": True})
        self.assertTrue(r2["stop"])

        r3 = compile_rule_text(
            "If the customer has failed to log in 2 or more times in the 45 minutes before this event, "
            "and their SIM was swapped 60 minutes ago or less, hold it for the analysts as an account takeover, "
            "and keep checking the rest."
        )
        self.assertEqual(r3["then"], {"decision": "HOLD", "reason": "ACCOUNT_TAKEOVER", "freeze": False})
        self.assertFalse(r3["stop"])
        self.assertEqual(
            r3["when"],
            {
                "all": [
                    {"fact": "f.failed_logins_45m", "op": "gte", "value": 2},
                    {"fact": "f.mins_since_sim_swap", "op": "lte", "value": 60},
                ]
            },
        )

    async def test_compiler_operators_types_unicode_and_unknown_facts(self) -> None:
        # Strict type mismatch: "the number 1" on boolean fact
        c_type = compile_rule_text(
            'If whether the payee is new is equal to the number 1, then hold it for the analysts as mule activity, and keep checking the rest.'
        )
        self.assertEqual(c_type["when"], {"fact": "counterparty.is_new", "op": "eq", "value": 1})
        self.assertFalse(eval_condition(c_type["when"], {"counterparty.is_new": True}))

        # contains_any with Bangla & case-insensitive + not
        c_memo = compile_rule_text(
            'If the memo contains any of these, ignoring case: "Invest", "জরুরি", and it is not the case that the merchant\'s country is none of these: "BD", then hold it for the analysts as a social engineering scam, and keep checking the rest.'
        )
        self.assertTrue(
            eval_condition(
                c_memo["when"],
                {"event.memo": "INVEST bonus", "event.merchant.country": "BD"},
            )
        )
        self.assertFalse(
            eval_condition(
                c_memo["when"],
                {"event.memo": "INVEST bonus", "event.merchant.country": "US"},
            )
        )

        # Unknown fact does NOT raise CompilationError and evaluates to False (or True under not / is_missing)
        c_unk = compile_rule_text(
            "If the customer's risk score is 80 or more, then decline it as card testing, and don't check any further rules."
        )
        self.assertTrue(c_unk["when"]["fact"].startswith(("unknown.", "undefined.")))
        self.assertFalse(eval_condition(c_unk["when"], {}))

        # Empty list of conditions
        c_empty = compile_rule_text(
            "If all of an empty list of conditions are met, which is always true, then approve it with no fraud reason, and keep checking the rest."
        )
        self.assertEqual(c_empty["when"], {"all": []})
        self.assertTrue(eval_condition(c_empty["when"], {}))

    async def test_dropped_event_gap_timeout_and_stale_seq(self) -> None:
        mgr = SessionManager()
        st, _ = await mgr.handle_event(make_start("S-GAP", [], gap_ms=150))
        self.assertEqual(st, 200)

        # seq 2 is dropped! Send seq 3
        st3, body3 = await mgr.handle_event({
            "session_id": "S-GAP",
            "seq": 3,
            "type": "SALARY_CREDIT",
            "ts": "2026-12-10T22:05:00+06:00",
            "received_at": "2026-12-10T22:05:00+06:00",
            "customer": make_customer(),
            "account_id": "A-1",
            "amount": 5000,
            "source": "Acme",
        })
        self.assertEqual(st3, 200)
        self.assertEqual(body3["balance_after"], 105000)

        # Late copy of seq 2 arrives -> 409 STALE_SEQ
        st2, body2 = await mgr.handle_event({
            "session_id": "S-GAP",
            "seq": 2,
            "type": "SIM_SWAP",
            "ts": "2026-12-10T22:02:00+06:00",
            "received_at": "2026-12-10T22:06:00+06:00",
            "customer": make_customer(),
        })
        self.assertEqual(st2, 409)
        self.assertEqual(body2, {"error": "STALE_SEQ"})

    async def test_concurrency_no_double_spend_and_idempotency(self) -> None:
        mgr = SessionManager()
        # Balance 100000, send 5 concurrent 30000 transfers -> 3 approve (10000 left), 2 INSUFFICIENT_FUNDS
        await mgr.handle_event(
            make_start(
                "S-CONC",
                [],
                accounts=[{"account_id": "A-1", "customer_id": "C-1", "balance": 100000}],
            )
        )

        def make_tr(seq: int, amount: int = 30000) -> dict[str, Any]:
            return {
                "session_id": "S-CONC",
                "seq": seq,
                "type": "TRANSFER",
                "ts": f"2026-12-10T22:00:{seq:02d}+06:00",
                "received_at": f"2026-12-10T22:00:{seq:02d}+06:00",
                "customer": make_customer(),
                "account_id": "A-1",
                "amount": amount,
                "rail": "NPSB",
                "device_id": "D-1",
                "geo": "Dhaka",
                "counterparty": {
                    "account_id": "X-1",
                    "bank": "Bank",
                    "name": "Payee",
                    "first_seen": None,
                },
            }

        results = await asyncio.gather(*(mgr.handle_event(make_tr(s)) for s in [6, 4, 2, 5, 3]))
        decisions = [r[1]["decision"] for r in results]
        reasons = [r[1]["reason_codes"] for r in results]
        self.assertEqual(decisions.count("APPROVE"), 3)
        self.assertEqual(decisions.count("DECLINE"), 2)
        self.assertEqual(reasons.count(["INSUFFICIENT_FUNDS"]), 2)

        # Idempotent replay of seq 2
        st_dup, body_dup = await mgr.handle_event(make_tr(2))
        self.assertEqual(st_dup, 200)
        self.assertEqual(body_dup["balance_after"], 70000)

        # Payload mismatch on seq 2
        bad = make_tr(2, amount=30001)
        st_mis, body_mis = await mgr.handle_event(bad)
        self.assertEqual(st_mis, 409)
        self.assertEqual(body_mis, {"error": "PAYLOAD_MISMATCH"})

    async def test_hold_capacity_analyst_verdict_internal_and_freeze(self) -> None:
        mgr = SessionManager()
        rules = [
            {
                "id": "R-HOLD",
                "priority": 10,
                "enabled": True,
                "text": "If the amount is 10000 Taka or more, then hold it for the analysts as mule activity, and keep checking the rest.",
            },
            {
                "id": "R-FRAUD-PAYEE",
                "priority": 5,
                "enabled": True,
                "text": "If the bank's analysts have confirmed this payee as a fraudster, then decline it as mule activity, freeze the account, and don't check any further rules.",
            },
        ]
        await mgr.handle_event(make_start("S-BANK", rules, hold_cap=1))

        # seq 2: INTERNAL transfer 15000 from A-1 to A-2 -> HOLD (uses 1/1 capacity for hour 22)
        st2, b2 = await mgr.handle_event({
            "session_id": "S-BANK",
            "seq": 2,
            "type": "TRANSFER",
            "ts": "2026-12-10T22:10:00+06:00",
            "received_at": "2026-12-10T22:10:00+06:00",
            "customer": make_customer(),
            "account_id": "A-1",
            "amount": 15000,
            "rail": "INTERNAL",
            "device_id": "D-1",
            "geo": "Dhaka",
            "counterparty": {"account_id": "A-2", "bank": "Byte City Bank", "name": "B", "first_seen": None},
        })
        self.assertEqual(b2["decision"], "HOLD")
        self.assertEqual(b2["balance_after"], 85000)

        # seq 3: another transfer in same hour -> HOLD_CAPACITY_EXCEEDED -> APPROVE!
        st3, b3 = await mgr.handle_event({
            "session_id": "S-BANK",
            "seq": 3,
            "type": "TRANSFER",
            "ts": "2026-12-10T22:15:00+06:00",
            "received_at": "2026-12-10T22:15:00+06:00",
            "customer": make_customer(),
            "account_id": "A-1",
            "amount": 10000,
            "rail": "NPSB",
            "device_id": "D-1",
            "geo": "Dhaka",
            "counterparty": {"account_id": "X-99", "bank": "Other", "name": "Bad", "first_seen": None},
        })
        self.assertEqual(b3["decision"], "APPROVE")
        self.assertEqual(b3["reason_codes"], ["HOLD_CAPACITY_EXCEEDED"])
        self.assertEqual(b3["matched_rules"], ["R-HOLD"])
        self.assertEqual(b3["balance_after"], 75000)

        # seq 4: ANALYST_VERDICT LEGIT on seq 2 -> A-2 gets +15000!
        await mgr.handle_event({
            "session_id": "S-BANK",
            "seq": 4,
            "type": "ANALYST_VERDICT",
            "ts": "2026-12-10T22:20:00+06:00",
            "received_at": "2026-12-10T22:20:00+06:00",
            "ref_seq": 2,
            "verdict": "LEGIT",
        })

        # seq 5: ANALYST_VERDICT FRAUD on seq 3 (even though seq 3 was APPROVE!) -> X-99 confirmed_fraud = True!
        await mgr.handle_event({
            "session_id": "S-BANK",
            "seq": 5,
            "type": "ANALYST_VERDICT",
            "ts": "2026-12-10T22:21:00+06:00",
            "received_at": "2026-12-10T22:21:00+06:00",
            "ref_seq": 3,
            "verdict": "FRAUD",
        })

        # seq 6: Transfer to X-99 -> DECLINE + FREEZE!
        st6, b6 = await mgr.handle_event({
            "session_id": "S-BANK",
            "seq": 6,
            "type": "TRANSFER",
            "ts": "2026-12-10T22:25:00+06:00",
            "received_at": "2026-12-10T22:25:00+06:00",
            "customer": make_customer(),
            "account_id": "A-1",
            "amount": 500,
            "rail": "NPSB",
            "device_id": "D-1",
            "geo": "Dhaka",
            "counterparty": {"account_id": "X-99", "bank": "Other", "name": "Bad", "first_seen": None},
        })
        self.assertEqual(b6["decision"], "DECLINE")
        self.assertEqual(b6["actions"], [{"type": "FREEZE", "account_id": "A-1"}])
        self.assertTrue(b6["facts"]["counterparty.confirmed_fraud"])

        # seq 7: Salary credit into frozen A-1 still succeeds!
        st7, b7 = await mgr.handle_event({
            "session_id": "S-BANK",
            "seq": 7,
            "type": "SALARY_CREDIT",
            "ts": "2026-12-10T22:26:00+06:00",
            "received_at": "2026-12-10T22:26:00+06:00",
            "customer": make_customer(),
            "account_id": "A-1",
            "amount": 5000,
            "source": "Corp",
        })
        self.assertEqual(b7["decision"], "APPROVE")
        self.assertEqual(b7["balance_after"], 80000)

        # seq 8: Bill pay on frozen A-1 -> ACCOUNT_FROZEN
        st8, b8 = await mgr.handle_event({
            "session_id": "S-BANK",
            "seq": 8,
            "type": "BILL_PAY",
            "ts": "2026-12-10T22:27:00+06:00",
            "received_at": "2026-12-10T22:27:00+06:00",
            "customer": make_customer(),
            "account_id": "A-1",
            "amount": 100,
            "biller_category": "ELECTRICITY",
        })
        self.assertEqual(b8["decision"], "DECLINE")
        self.assertEqual(b8["reason_codes"], ["ACCOUNT_FROZEN"])

    async def test_validation_and_422_handling(self) -> None:
        mgr = SessionManager()
        # Unknown session
        st, b = await mgr.handle_event({
            "session_id": "NOPE",
            "seq": 2,
            "type": "SESSION_END",
            "ts": "2026-12-10T22:00:00+06:00",
            "received_at": "2026-12-10T22:00:00+06:00",
        })
        self.assertEqual((st, b), (400, {"error": "UNKNOWN_SESSION"}))

        # Start with uncompilable rule -> 422, takes seq 1, duplicate gives 422, session still exists with default!
        bad_start = make_start(
            "S-422",
            [{"id": "R-BAD", "priority": 1, "enabled": True, "text": "gibberish rule without stop"}],
            default_dec="HOLD",
            default_rsn="MULE_ACTIVITY",
        )
        st1, b1 = await mgr.handle_event(bad_start)
        self.assertEqual((st1, b1), (422, {"error": "COMPILATION_FAILED"}))
        st1_dup, b1_dup = await mgr.handle_event(bad_start)
        self.assertEqual((st1_dup, b1_dup), (422, {"error": "COMPILATION_FAILED"}))

        # Invalid 400 at seq 2 does NOT take seq 2's turn
        st_bad, b_bad = await mgr.handle_event({
            "session_id": "S-422",
            "seq": 2,
            "type": "BILL_PAY",
            "ts": "2026-12-10T22:05:00+06:00",
            "received_at": "2026-12-10T22:05:00+06:00",
            "customer": make_customer(),
            "account_id": "A-1",
            "amount": -5,
            "biller_category": "GAS",
        })
        self.assertEqual((st_bad, b_bad), (400, {"error": "INVALID_FIELD"}))

        # Valid seq 2 still works and gets default decision from failed SESSION_START
        st2, b2 = await mgr.handle_event({
            "session_id": "S-422",
            "seq": 2,
            "type": "BILL_PAY",
            "ts": "2026-12-10T22:05:00+06:00",
            "received_at": "2026-12-10T22:05:00+06:00",
            "customer": make_customer(),
            "account_id": "A-1",
            "amount": 500,
            "biller_category": "GAS",
        })
        self.assertEqual(st2, 200)
        self.assertEqual(b2["decision"], "HOLD")
        self.assertEqual(b2["reason_codes"], ["MULE_ACTIVITY"])


if __name__ == "__main__":
    unittest.main()
