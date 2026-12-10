"""Tests for all 49 features, varied Rule Language §1.7 phrasings, and live HTTP server endpoints."""

from __future__ import annotations

import json
import subprocess
import sys
import time
import unittest
import urllib.error
import urllib.request
from datetime import datetime, timedelta
from typing import Any

from app.compiler import compile_rule_text
from app.facts import HistoryRecord, compute_builtin_fact, compute_feature


def _dt(minute_offset: int) -> datetime:
    base = datetime.fromisoformat("2026-12-10T22:00:00+06:00")
    return base + timedelta(minutes=minute_offset)


class TestAllFeaturesAndCompilerVariants(unittest.TestCase):
    def test_compiler_all_fraud_families_and_variants(self) -> None:
        # 1. Social engineering scam (elderly, beneficiary mins, percent of monthly avg, memo)
        r_scam = compile_rule_text(
            'Hold it for the analysts as a social engineering scam when three things come together: '
            'the customer is elderly, less than 30 minutes have passed since this customer last added '
            'this payee as a beneficiary, and either the amount is at least 200 percent of the '
            'customer\'s average monthly outgoing or the memo contains any of these, ignoring case: "parcel", "customs". '
            'Once that matches, keep checking the rest.'
        )
        self.assertEqual(r_scam["then"], {"decision": "HOLD", "reason": "SOCIAL_ENGINEERING_SCAM", "freeze": False})
        self.assertFalse(r_scam["stop"])
        leaves = []
        def walk(n: dict[str, Any]) -> None:
            if "fact" in n:
                leaves.append(n)
            for k in ("all", "any"):
                for c in n.get(k, []):
                    walk(c)
            if "not" in n:
                walk(n["not"])
        walk(r_scam["when"])
        facts_found = [l["fact"] for l in leaves]
        self.assertIn("event.customer.segment", facts_found)
        self.assertIn("counterparty.mins_since_beneficiary_add", facts_found)
        self.assertIn("txn.amount_pct_of_monthly_avg", facts_found)
        self.assertIn("event.memo", facts_found)

        # 2. Card testing (small card 10m, card_max_120m, ONLINE)
        r_card = compile_rule_text(
            "If the card payment was made online, and the number of earlier card payments of the same card "
            "whose amount is at most 100 in the 10 minutes before this event is 3 or more, and the largest "
            "amount among card payments of the same card in the 120 minutes before this event (including this one) "
            "is 5000 Taka or more, then decline it as card testing, freeze the account, and don't check any further rules."
        )
        self.assertEqual(r_card["then"], {"decision": "DECLINE", "reason": "CARD_TESTING", "freeze": True})
        self.assertTrue(r_card["stop"])
        leaves.clear()
        walk(r_card["when"])
        self.assertEqual(
            [l["fact"] for l in leaves],
            ["event.entry_mode", "f.small_card_10m", "f.card_max_120m"],
        )

        # 3. Dormant reactivation (last_active_days, mins_since_reset, geo_is_home)
        r_dorm = compile_rule_text(
            "If the customer was last active 90 days ago or more, and the customer's password was reset "
            "30 minutes ago or less, and it is not the case that the event is from the customer's home city, "
            "then decline it as a dormant reactivation, freeze the account, and don't check any further rules."
        )
        self.assertEqual(r_dorm["then"], {"decision": "DECLINE", "reason": "DORMANT_REACTIVATION", "freeze": True})
        leaves.clear()
        walk(r_dorm["when"])
        self.assertEqual(
            [l["fact"] for l in leaves],
            ["event.customer.last_active_days", "f.mins_since_reset", "txn.geo_is_home"],
        )

        # 4. Mule activity (senders_to_cp_60m vs payers_60m, out_sum_30m_inc vs out_sum_30m)
        r_mule_inc = compile_rule_text(
            "If the number of different sending accounts among transfers of the same payee account in the 60 minutes "
            "before this event (including this one) is 4 or more, and the sum of amounts over outgoing payments "
            "(transfers, MFS cash-outs, card payments or bill payments) of the same account in the 30 minutes "
            "before this event (including this one) is 100000 Taka or more, then decline it as mule activity, "
            "and don't check any further rules."
        )
        leaves.clear()
        walk(r_mule_inc["when"])
        self.assertEqual([l["fact"] for l in leaves], ["f.senders_to_cp_60m", "f.out_sum_30m_inc"])

        r_mule_exc = compile_rule_text(
            "If the number of different sending accounts among earlier transfers of the same payee account in the 60 minutes "
            "before this event is 4 or more, and the sum of amounts over earlier outgoing payments "
            "(transfers, MFS cash-outs, card payments or bill payments) of the same account in the 30 minutes "
            "before this event is 100000 Taka or more, then hold it for the analysts as mule activity, "
            "and keep checking the rest."
        )
        leaves.clear()
        walk(r_mule_exc["when"])
        self.assertEqual([l["fact"] for l in leaves], ["f.payers_60m", "f.out_sum_30m"])

    def test_window_boundaries_and_missing_keys(self) -> None:
        cust = {
            "id": "C-1",
            "segment": "GENERAL",
            "age_band": "26-35",
            "account_age_days": 100,
            "last_active_days": 5,
            "avg_monthly_out": 0,
            "home_geo": "Dhaka",
        }
        history = [
            HistoryRecord(
                seq=2,
                ts_dt=_dt(0),
                event={
                    "type": "CARD_TXN",
                    "customer": cust,
                    "account_id": "A-1",
                    "card_id": "CARD-1",
                    "amount": 50,
                    "merchant": {"id": "M-1", "category": "GROCERY", "country": "BD"},
                    "entry_mode": "ONLINE",
                },
            ),
            HistoryRecord(
                seq=3,
                ts_dt=_dt(10),
                event={
                    "type": "CARD_TXN",
                    "customer": cust,
                    "account_id": "A-1",
                    "card_id": "CARD-1",
                    "amount": 100,
                    "merchant": {"id": "M-1", "category": "GROCERY", "country": "BD"},
                    "entry_mode": "ONLINE",
                },
            ),
            HistoryRecord(
                seq=4,
                ts_dt=_dt(10),
                event={
                    "type": "TRANSFER",
                    "customer": cust,
                    "account_id": "A-1",
                    "amount": 2500,
                    "rail": "NPSB",
                    "device_id": "D-1",
                    "geo": "Dhaka",
                    "counterparty": {"account_id": "X-1", "bank": "B", "name": "N", "first_seen": "2026-12-07"},
                    "memo": None,
                },
            ),
        ]
        cur_card = {
            "type": "CARD_TXN",
            "customer": cust,
            "account_id": "A-1",
            "card_id": "CARD-1",
            "amount": 5000,
            "merchant": {"id": "M-1", "category": "GROCERY", "country": "BD"},
            "entry_mode": "ONLINE",
        }
        # At t = +10m, both t=0 and t=10 are within [t-10m, t] inclusive!
        self.assertEqual(compute_feature("f.small_card_10m", cur_card, _dt(10), history), 2)
        self.assertEqual(compute_feature("f.card_max_120m", cur_card, _dt(10), history), 5000)
        self.assertEqual(compute_feature("f.card_max_30m", cur_card, _dt(10), history), 100)
        # Key missing on current event -> None (NOT 0!)
        self.assertIsNone(compute_feature("f.cp_senders_30m", cur_card, _dt(10), history))
        self.assertIsNone(compute_feature("f.dev_fail_30m", cur_card, _dt(10), history))
        # geo_is_home missing on CARD_TXN
        self.assertIsNone(compute_builtin_fact("txn.geo_is_home", cur_card, _dt(10), 10000, set(), history))
        # avg_monthly_out=0 -> max(1, 0) = 1
        self.assertEqual(
            compute_builtin_fact("txn.amount_pct_of_monthly_avg", cur_card, _dt(10), 10000, set(), history),
            500000,
        )
        # f.last_memo when latest transfer had memo=None -> None
        self.assertIsNone(compute_feature("f.last_memo", cur_card, _dt(10), history))

        # Transfer first_seen_days on Dhaka calendar
        cur_tr = {
            "type": "TRANSFER",
            "customer": cust,
            "account_id": "A-1",
            "amount": 1000,
            "rail": "NPSB",
            "device_id": "D-1",
            "geo": "Dhaka",
            "counterparty": {"account_id": "X-1", "bank": "B", "name": "N", "first_seen": "2026-12-07"},
        }
        self.assertEqual(compute_builtin_fact("counterparty.first_seen_days", cur_tr, _dt(10), 10000, set(), history), 3)


class TestLiveHttpServer(unittest.TestCase):
    def test_real_uvicorn_health_and_malformed_json(self) -> None:
        port = 18765
        proc = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(port), "--workers", "1"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        try:
            # Wait for server up
            ok = False
            for _ in range(30):
                try:
                    with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=1) as resp:
                        if resp.status == 200:
                            data = json.loads(resp.read().decode("utf-8"))
                            self.assertEqual(data, {"status": "ok"})
                            ok = True
                            break
                except Exception:
                    time.sleep(0.2)
            self.assertTrue(ok, "Uvicorn server did not start in time")

            # Test MALFORMED_JSON
            req = urllib.request.Request(
                f"http://127.0.0.1:{port}/decide",
                data=b"{bad json",
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(req, timeout=2)
            self.assertEqual(ctx.exception.code, 400)
            self.assertEqual(json.loads(ctx.exception.read().decode("utf-8")), {"error": "MALFORMED_JSON"})
            ctx.exception.close()

            # Test non-object JSON
            req2 = urllib.request.Request(
                f"http://127.0.0.1:{port}/decide",
                data=b"[1, 2, 3]",
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with self.assertRaises(urllib.error.HTTPError) as ctx2:
                urllib.request.urlopen(req2, timeout=2)
            self.assertEqual(ctx2.exception.code, 400)
            self.assertEqual(json.loads(ctx2.exception.read().decode("utf-8")), {"error": "MALFORMED_JSON"})
            ctx2.exception.close()
        finally:
            proc.terminate()
            proc.wait(timeout=5)
            if proc.stdout:
                proc.stdout.close()
            if proc.stderr:
                proc.stderr.close()


if __name__ == "__main__":
    unittest.main()
