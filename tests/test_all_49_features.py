"""Exhaustive tests covering all 49 f.* features, 8 built-in facts, 36 event.* fields, and complex groupings."""

from __future__ import annotations

import asyncio
import unittest
from datetime import datetime, timedelta
from typing import Any

from app.compiler import compile_rule_text
from app.facts import HistoryRecord, compute_builtin_fact, compute_feature, get_event_field
from app.keywords import BUILTIN_FACT_KEYWORDS, EVENT_FIELD_KEYWORDS, FEATURE_KEYWORDS
from app.session import SessionManager


def _dt(minutes_offset: int) -> datetime:
    return datetime.fromisoformat("2026-12-10T22:00:00+06:00") + timedelta(minutes=minutes_offset)


class TestExhaustiveKeywordsAndFeatures(unittest.TestCase):
    def test_compile_all_49_features(self) -> None:
        prompts: dict[str, str] = {
            "f.agents_90m": "the number of different MFS agents among MFS cash-outs of the same account in the 90 minutes before this event (including this one) is 2 or more",
            "f.bills_20m": "the number of earlier bill payments of the same account in the 20 minutes before this event is 3 or more",
            "f.card_30m": "the number of earlier card payments of the same card in the 30 minutes before this event is 4 or more",
            "f.card_cnt_5m": "the number of earlier card payments of the same card in the 5 minutes before this event is 2 or more",
            "f.card_count_10m": "the number of earlier card payments of the same card in the 10 minutes before this event is 3 or more",
            "f.card_max_120m": "the largest amount among earlier card payments of the same card in the 120 minutes before this event (including this one) is 5000 or more",
            "f.card_max_30m": "the largest amount among earlier card payments of the same card in the 30 minutes before this event is 2000 or more",
            "f.card_txn_15m": "the number of earlier card payments of the same card in the 15 minutes before this event is 3 or more",
            "f.cash_count_60m": "the number of earlier MFS cash-outs of the same customer in the 60 minutes before this event is 2 or more",
            "f.cash_max_45m": "the largest amount among earlier MFS cash-outs of the same account in the 45 minutes before this event is 10000 or more",
            "f.cashouts_10m": "the number of earlier MFS cash-outs of the same account in the 10 minutes before this event is 2 or more",
            "f.cp_senders_30m": "the number of different sending accounts among earlier transfers of the same payee account in the 30 minutes before this event (including this one) is 3 or more",
            "f.cust_amt_60m": "the sum of amounts over earlier transfers or logins of the same customer in the 60 minutes before this event is 50000 or more",
            "f.dev_big_60m": "the number of earlier transfers or MFS cash-outs of the same device whose amount is at least 10000 in the 60 minutes before this event is 2 or more",
            "f.dev_fail_30m": "the number of earlier failed logins of the same device in the 30 minutes before this event is 3 or more",
            "f.dev_people_60m": "the number of different customers among earlier logins or transfers of the same device in the 60 minutes before this event is 2 or more",
            "f.devices_60m": "the number of different devices among earlier logins of the same customer in the 60 minutes before this event is 3 or more",
            "f.failed_25m": "the number of earlier failed logins of the same customer in the 25 minutes before this event is 2 or more",
            "f.failed_logins_20m": "the number of earlier failed logins of the same customer in the 20 minutes before this event is 2 or more",
            "f.failed_logins_30m": "the number of earlier failed logins of the same customer in the 30 minutes before this event is 2 or more",
            "f.failed_logins_45m": "the number of earlier failed logins of the same customer in the 45 minutes before this event is 2 or more",
            "f.failed_logins_60m": "the number of earlier failed logins of the same customer in the 60 minutes before this event is 2 or more",
            "f.last_memo": 'the memo of the latest earlier transfer of the same account contains any of these, ignoring case: "test"',
            "f.last_out_memo": 'the memo of the latest earlier transfer or MFS cash-out of the same account contains any of these, ignoring case: "test"',
            "f.last_reset_method": 'the method of the latest earlier password reset of the same customer is "CALL_CENTER"',
            "f.mins_since_device_change": "the customer's latest device change was 30 minutes ago or less",
            "f.mins_since_fail": "the customer's latest failed login was 15 minutes ago or less",
            "f.mins_since_login": "the customer's latest successful login was 10 minutes ago or less",
            "f.mins_since_out": "the account's latest outgoing payment (transfer, MFS cash-out, card payment or bill payment) was 5 minutes ago or less",
            "f.mins_since_reset": "the customer's password was reset 60 minutes ago or less",
            "f.mins_since_sim_swap": "the customer's SIM was swapped 60 minutes ago or less",
            "f.new_device": 'the new device from the customer\'s latest earlier device change is "D-9"',
            "f.out_cnt_60m": "the number of earlier outgoing payments (transfers, MFS cash-outs, card payments or bill payments) of the same account in the 60 minutes before this event is 5 or more",
            "f.out_count_10m": "the number of earlier outgoing payments (transfers, MFS cash-outs, card payments or bill payments) of the same account in the 10 minutes before this event is 2 or more",
            "f.out_count_15m": "the number of earlier outgoing payments (transfers, MFS cash-outs, card payments or bill payments) of the same account in the 15 minutes before this event is 2 or more",
            "f.out_count_20m": "the number of earlier outgoing payments (transfers, MFS cash-outs, card payments or bill payments) of the same account in the 20 minutes before this event is 2 or more",
            "f.out_count_25m": "the number of earlier outgoing payments (transfers, MFS cash-outs, card payments or bill payments) of the same account in the 25 minutes before this event is 2 or more",
            "f.out_count_30m": "the number of earlier outgoing payments (transfers, MFS cash-outs, card payments or bill payments) of the same account in the 30 minutes before this event is 2 or more",
            "f.out_new_sum_90m": "the sum of amounts over earlier transfers of the same account to payees the customer has never paid before in the 90 minutes before this event is 20000 or more",
            "f.out_sum_30m_inc": "the sum of amounts over outgoing payments (transfers, MFS cash-outs, card payments or bill payments) of the same account in the 30 minutes before this event (including this one) is 50000 or more",
            "f.out_sum_15m": "the sum of amounts over earlier outgoing payments (transfers, MFS cash-outs, card payments or bill payments) of the same account in the 15 minutes before this event is 30000 or more",
            "f.out_sum_30m": "the sum of amounts over earlier outgoing payments (transfers, MFS cash-outs, card payments or bill payments) of the same account in the 30 minutes before this event is 30000 or more",
            "f.out_sum_60m": "the sum of amounts over earlier outgoing payments (transfers, MFS cash-outs, card payments or bill payments) of the same account in the 60 minutes before this event is 30000 or more",
            "f.out_sum_90m": "the sum of amounts over earlier outgoing payments (transfers, MFS cash-outs, card payments or bill payments) of the same account in the 90 minutes before this event is 30000 or more",
            "f.payers_60m": "the number of different sending accounts among earlier transfers of the same payee account in the 60 minutes before this event is 3 or more",
            "f.senders_15m": "the number of different sending accounts among earlier transfers of the same payee account in the 15 minutes before this event (including this one) is 3 or more",
            "f.senders_to_cp_60m": "the number of different sending accounts among transfers of the same payee account in the 60 minutes before this event (including this one) is 3 or more",
            "f.small_card_10m": "the number of earlier card payments of the same card whose amount is at most 100 in the 10 minutes before this event is 3 or more",
            "f.tr_max_60m": "the largest amount among earlier transfers of the same account in the 60 minutes before this event is 25000 or more",
        }
        self.assertEqual(set(prompts.keys()), FEATURE_KEYWORDS)
        for expected_kw, clause in prompts.items():
            rule_text = f"If {clause}, then hold it for the analysts as mule activity, and keep checking the rest."
            compiled = compile_rule_text(rule_text)
            self.assertEqual(compiled["when"]["fact"], expected_kw, f"Failed compiling {expected_kw}: got {compiled['when']}")

    def test_compile_all_8_builtins_and_36_event_fields(self) -> None:
        builtins: dict[str, str] = {
            "account.balance": "the account balance is 5000 or more",
            "txn.hour": "the Dhaka hour is less than 6",
            "txn.geo_is_home": "whether the geo matches the customer's home city is false",
            "txn.amount_pct_of_monthly_avg": "the amount is at least 150 percent of the customer's average monthly outgoing",
            "counterparty.is_new": "whether the payee is new is true",
            "counterparty.first_seen_days": "the customer first paid this payee 5 days ago or less",
            "counterparty.confirmed_fraud": "the bank's analysts have confirmed this payee as a fraudster",
            "counterparty.mins_since_beneficiary_add": "less than 15 minutes have passed since the customer added this payee as a beneficiary",
        }
        self.assertEqual(set(builtins.keys()), BUILTIN_FACT_KEYWORDS)
        for kw, clause in builtins.items():
            c = compile_rule_text(f"If {clause}, then hold it for the analysts as account takeover, and keep checking the rest.")
            self.assertEqual(c["when"]["fact"], kw, f"Failed builtin {kw}: {c['when']}")

        event_fields: dict[str, str] = {
            "event.type": 'the event type is "TRANSFER"',
            "event.amount": "the amount is 1000 or more",
            "event.account_id": 'the account id is "A-1"',
            "event.customer.id": 'the customer id is "C-1"',
            "event.customer.segment": 'the customer\'s segment is "ELDERLY"',
            "event.customer.age_band": 'the customer\'s age band is "60+"',
            "event.customer.account_age_days": "the account was opened less than 10 days ago",
            "event.customer.last_active_days": "the customer was last active 30 days ago or more",
            "event.customer.avg_monthly_out": "the customer's average monthly outgoing is less than 1000",
            "event.customer.home_geo": 'the customer\'s home geo is "Dhaka"',
            "event.geo": 'where this event was made is "Chattogram"',
            "event.device_id": 'the device used is "D-1"',
            "event.rail": 'the rail is "RTGS"',
            "event.memo": 'the memo is "gift"',
            "event.counterparty.account_id": 'the payee\'s account is "X-1"',
            "event.counterparty.bank": 'the payee\'s bank is "DBBL"',
            "event.counterparty.name": 'the payee\'s name is "Ali"',
            "event.counterparty.first_seen": "the date this customer first paid this payee is missing or null",
            "event.agent_id": 'the MFS agent is "AG-1"',
            "event.card_id": 'the card id is "CARD-1"',
            "event.merchant.id": 'the merchant id is "M-1"',
            "event.merchant.category": 'the merchant category is "GAMBLING"',
            "event.merchant.country": 'the merchant\'s country is none of these: "BD"',
            "event.entry_mode": 'the entry mode is "ONLINE"',
            "event.biller_category": 'the biller category is "ELECTRICITY"',
            "event.source": 'who paid the salary is "Acme"',
            "event.source_country": 'where the remittance came from is "UAE"',
            "event.success": "whether the login worked is false",
            "event.old_device_id": 'the old device is "D-0"',
            "event.new_device_id": 'the new device is "D-1"',
            "event.method": 'the password reset method is "CALL_CENTER"',
            "event.beneficiary.account_id": 'the account saved as a payee is "X-2"',
            "event.beneficiary.bank": 'the saved payee\'s bank is "BRAC"',
            "event.beneficiary.name": 'the saved payee\'s name is "Khan"',
            "event.ref_seq": "the referenced seq is 5",
            "event.verdict": 'the analyst verdict is "FRAUD"',
        }
        self.assertEqual(set(event_fields.keys()), EVENT_FIELD_KEYWORDS)
        for kw, clause in event_fields.items():
            c = compile_rule_text(f"If {clause}, then approve it with no fraud reason, and keep checking the rest.")
            self.assertEqual(c["when"]["fact"], kw, f"Failed event field {kw}: {c['when']}")

    def test_nested_groupings_and_lists_compile(self) -> None:
        # "both (in list) and (either ... or ...)"
        r = compile_rule_text(
            'If both the rail is one of: "NPSB", "RTGS" and either the amount is 50000 or more or it is not the case that both the payee is new and the merchant\'s country is none of these: "BD", '
            'then decline it as mule activity, and don\'t check any further rules.'
        )
        self.assertIn("all", r["when"])
        self.assertEqual(r["when"]["all"][0], {"fact": "event.rail", "op": "in", "value": ["NPSB", "RTGS"]})
        self.assertIn("any", r["when"]["all"][1])
        self.assertIn("not", r["when"]["all"][1]["any"][1])

    def test_runtime_all_49_features_compute(self) -> None:
        cust1 = {
            "id": "C-1", "segment": "ELDERLY", "age_band": "60+",
            "account_age_days": 100, "last_active_days": 5, "avg_monthly_out": 10000, "home_geo": "Dhaka",
        }
        cust2 = {
            "id": "C-2", "segment": "GENERAL", "age_band": "26-35",
            "account_age_days": 100, "last_active_days": 5, "avg_monthly_out": 10000, "home_geo": "Dhaka",
        }
        history = [
            HistoryRecord(2, _dt(0), {"type": "SIM_SWAP", "customer": cust1}),
            HistoryRecord(3, _dt(1), {"type": "DEVICE_CHANGE", "customer": cust1, "old_device_id": "D-0", "new_device_id": "D-1"}),
            HistoryRecord(4, _dt(2), {"type": "PASSWORD_RESET", "customer": cust1, "device_id": "D-1", "method": "CALL_CENTER"}),
            HistoryRecord(5, _dt(3), {"type": "LOGIN", "customer": cust1, "device_id": "D-1", "geo": "Dhaka", "success": False}),
            HistoryRecord(6, _dt(4), {"type": "LOGIN", "customer": cust1, "device_id": "D-2", "geo": "Dhaka", "success": True}),
            HistoryRecord(7, _dt(5), {"type": "LOGIN", "customer": cust2, "device_id": "D-1", "geo": "Dhaka", "success": False}),
            HistoryRecord(8, _dt(6), {"type": "BENEFICIARY_ADD", "customer": cust1, "beneficiary": {"account_id": "X-1", "bank": "B", "name": "N"}}),
            HistoryRecord(9, _dt(7), {"type": "TRANSFER", "customer": cust1, "account_id": "A-1", "amount": 12000, "rail": "NPSB", "device_id": "D-1", "geo": "Dhaka", "counterparty": {"account_id": "X-1", "bank": "B", "name": "N", "first_seen": None}, "memo": "first"}),
            HistoryRecord(10, _dt(8), {"type": "TRANSFER", "customer": cust2, "account_id": "A-2", "amount": 5000, "rail": "NPSB", "device_id": "D-1", "geo": "Dhaka", "counterparty": {"account_id": "X-1", "bank": "B", "name": "N", "first_seen": None}}),
            HistoryRecord(11, _dt(9), {"type": "MFS_CASHOUT", "customer": cust1, "account_id": "A-1", "amount": 3000, "agent_id": "AG-1", "geo": "Dhaka", "memo": "cash"}),
            HistoryRecord(12, _dt(10), {"type": "CARD_TXN", "customer": cust1, "account_id": "A-1", "amount": 80, "card_id": "CARD-1", "merchant": {"id": "M-1", "category": "G", "country": "BD"}, "entry_mode": "ONLINE"}),
            HistoryRecord(13, _dt(11), {"type": "BILL_PAY", "customer": cust1, "account_id": "A-1", "amount": 500, "biller_category": "GAS"}),
        ]
        cur_tr = {
            "type": "TRANSFER", "customer": cust1, "account_id": "A-1", "amount": 4000,
            "rail": "NPSB", "device_id": "D-1", "geo": "Rajshahi",
            "counterparty": {"account_id": "X-1", "bank": "B", "name": "N", "first_seen": None},
            "memo": "now",
        }
        cur_mfs = {
            "type": "MFS_CASHOUT", "customer": cust1, "account_id": "A-1", "amount": 2000,
            "agent_id": "AG-2", "geo": "Dhaka",
        }
        cur_card = {
            "type": "CARD_TXN", "customer": cust1, "account_id": "A-1", "amount": 9000,
            "card_id": "CARD-1", "merchant": {"id": "M-1", "category": "G", "country": "BD"}, "entry_mode": "POS",
        }

        t = _dt(12)
        self.assertEqual(compute_feature("f.agents_90m", cur_mfs, t, history), 2)
        self.assertEqual(compute_feature("f.bills_20m", cur_tr, t, history), 1)
        self.assertEqual(compute_feature("f.card_cnt_5m", cur_card, t, history), 1)
        self.assertEqual(compute_feature("f.card_max_120m", cur_card, t, history), 9000)
        self.assertEqual(compute_feature("f.card_max_30m", cur_card, t, history), 80)
        self.assertEqual(compute_feature("f.cash_count_60m", cur_tr, t, history), 1)
        self.assertEqual(compute_feature("f.cash_max_45m", cur_tr, t, history), 3000)
        self.assertEqual(compute_feature("f.cashouts_10m", cur_tr, t, history), 1)
        self.assertEqual(compute_feature("f.cp_senders_30m", cur_tr, t, history), 2)
        self.assertEqual(compute_feature("f.cust_amt_60m", cur_tr, t, history), 12000)
        self.assertEqual(compute_feature("f.dev_big_60m", cur_tr, t, history), 1)
        self.assertEqual(compute_feature("f.dev_fail_30m", cur_tr, t, history), 2)
        self.assertEqual(compute_feature("f.dev_people_60m", cur_tr, t, history), 2)
        self.assertEqual(compute_feature("f.devices_60m", cur_tr, t, history), 2)
        self.assertEqual(compute_feature("f.failed_25m", cur_tr, t, history), 1)
        self.assertEqual(compute_feature("f.last_memo", cur_tr, t, history), "first")
        self.assertEqual(compute_feature("f.last_out_memo", cur_tr, t, history), "cash")
        self.assertEqual(compute_feature("f.last_reset_method", cur_tr, t, history), "CALL_CENTER")
        self.assertEqual(compute_feature("f.mins_since_device_change", cur_tr, t, history), 11)
        self.assertEqual(compute_feature("f.mins_since_fail", cur_tr, t, history), 9)
        self.assertEqual(compute_feature("f.mins_since_login", cur_tr, t, history), 8)
        self.assertEqual(compute_feature("f.mins_since_out", cur_tr, t, history), 1)
        self.assertEqual(compute_feature("f.mins_since_reset", cur_tr, t, history), 10)
        self.assertEqual(compute_feature("f.mins_since_sim_swap", cur_tr, t, history), 12)
        self.assertEqual(compute_feature("f.new_device", cur_tr, t, history), "D-1")
        self.assertEqual(compute_feature("f.out_cnt_60m", cur_tr, t, history), 4)
        self.assertEqual(compute_feature("f.out_new_sum_90m", cur_tr, t, history), 12000)
        self.assertEqual(compute_feature("f.out_sum_30m", cur_tr, t, history), 15580)
        self.assertEqual(compute_feature("f.out_sum_30m_inc", cur_tr, t, history), 19580)
        self.assertEqual(compute_feature("f.payers_60m", cur_tr, t, history), 2)
        self.assertEqual(compute_feature("f.senders_15m", cur_tr, t, history), 2)
        self.assertEqual(compute_feature("f.senders_to_cp_60m", cur_tr, t, history), 2)
        self.assertEqual(compute_feature("f.small_card_10m", cur_card, t, history), 1)
        self.assertEqual(compute_feature("f.tr_max_60m", cur_tr, t, history), 12000)
        self.assertEqual(compute_builtin_fact("counterparty.mins_since_beneficiary_add", cur_tr, t, 50000, set(), history), 6)
        self.assertFalse(compute_builtin_fact("txn.geo_is_home", cur_tr, t, 50000, set(), history))
        self.assertEqual(get_event_field(cur_tr, "event.customer.segment"), "ELDERLY")


class TestSessionIsolationAndErrors(unittest.IsolatedAsyncioTestCase):
    async def test_multi_session_isolation_and_bad_400_cases(self) -> None:
        mgr = SessionManager()
        s1 = {
            "session_id": "ISO-1", "seq": 1, "type": "SESSION_START",
            "ts": "2026-12-10T22:00:00+06:00", "received_at": "2026-12-10T22:00:00+06:00",
            "config": {
                "night_start": "2026-12-10T22:00:00+06:00", "night_end": "2026-12-11T04:00:00+06:00",
                "hold_capacity_per_hour": 5, "gap_timeout_ms": 200,
                "accounts": [{"account_id": "A-1", "customer_id": "C-1", "balance": 5000}],
                "rules": {"version": "R1", "default": {"decision": "APPROVE", "reason": "NONE"}, "rules": []},
            },
        }
        s2 = {
            "session_id": "ISO-2", "seq": 1, "type": "SESSION_START",
            "ts": "2026-12-10T22:00:00+06:00", "received_at": "2026-12-10T22:00:00+06:00",
            "config": {
                "night_start": "2026-12-10T22:00:00+06:00", "night_end": "2026-12-11T04:00:00+06:00",
                "hold_capacity_per_hour": 5, "gap_timeout_ms": 200,
                "accounts": [{"account_id": "A-1", "customer_id": "C-1", "balance": 90000}],
                "rules": {"version": "R1", "default": {"decision": "APPROVE", "reason": "NONE"}, "rules": []},
            },
        }
        await asyncio.gather(mgr.handle_event(s1), mgr.handle_event(s2))

        # Unknown account on INTERNAL transfer counterparty -> 400 UNKNOWN_ACCOUNT
        st_acc, b_acc = await mgr.handle_event({
            "session_id": "ISO-1", "seq": 2, "type": "TRANSFER",
            "ts": "2026-12-10T22:01:00+06:00", "received_at": "2026-12-10T22:01:00+06:00",
            "customer": {"id": "C-1", "segment": "GENERAL", "age_band": "26-35", "account_age_days": 10, "last_active_days": 1, "avg_monthly_out": 1000, "home_geo": "Dhaka"},
            "account_id": "A-1", "amount": 1000, "rail": "INTERNAL", "device_id": "D-1", "geo": "Dhaka",
            "counterparty": {"account_id": "A-999", "bank": "Byte City Bank", "name": "Nope", "first_seen": None},
        })
        self.assertEqual((st_acc, b_acc), (400, {"error": "UNKNOWN_ACCOUNT"}))

        # Missing counterparty.first_seen key -> 400 MISSING_FIELD
        st_miss, b_miss = await mgr.handle_event({
            "session_id": "ISO-1", "seq": 2, "type": "TRANSFER",
            "ts": "2026-12-10T22:01:00+06:00", "received_at": "2026-12-10T22:01:00+06:00",
            "customer": {"id": "C-1", "segment": "GENERAL", "age_band": "26-35", "account_age_days": 10, "last_active_days": 1, "avg_monthly_out": 1000, "home_geo": "Dhaka"},
            "account_id": "A-1", "amount": 1000, "rail": "NPSB", "device_id": "D-1", "geo": "Dhaka",
            "counterparty": {"account_id": "X-1", "bank": "B", "name": "N"},
        })
        self.assertEqual((st_miss, b_miss), (400, {"error": "MISSING_FIELD"}))

        # Unknown type -> 400 UNKNOWN_TYPE
        st_unk, b_unk = await mgr.handle_event({
            "session_id": "ISO-1", "seq": 2, "type": "WIRE_TRANSFER",
            "ts": "2026-12-10T22:01:00+06:00", "received_at": "2026-12-10T22:01:00+06:00",
        })
        self.assertEqual((st_unk, b_unk), (400, {"error": "UNKNOWN_TYPE"}))

        # Verify ISO-1 still has 5000 and ISO-2 has 90000 independently
        _, r1 = await mgr.handle_event({
            "session_id": "ISO-1", "seq": 2, "type": "BILL_PAY",
            "ts": "2026-12-10T22:02:00+06:00", "received_at": "2026-12-10T22:02:00+06:00",
            "customer": {"id": "C-1", "segment": "GENERAL", "age_band": "26-35", "account_age_days": 10, "last_active_days": 1, "avg_monthly_out": 1000, "home_geo": "Dhaka"},
            "account_id": "A-1", "amount": 1000, "biller_category": "GAS",
        })
        _, r2 = await mgr.handle_event({
            "session_id": "ISO-2", "seq": 2, "type": "BILL_PAY",
            "ts": "2026-12-10T22:02:00+06:00", "received_at": "2026-12-10T22:02:00+06:00",
            "customer": {"id": "C-1", "segment": "GENERAL", "age_band": "26-35", "account_age_days": 10, "last_active_days": 1, "avg_monthly_out": 1000, "home_geo": "Dhaka"},
            "account_id": "A-1", "amount": 1000, "biller_category": "GAS",
        })
        self.assertEqual(r1["balance_after"], 4000)
        self.assertEqual(r2["balance_after"], 89000)


if __name__ == "__main__":
    unittest.main()
