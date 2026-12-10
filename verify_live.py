"""Smoke & stress verifier against any live deployed Night Watch base URL."""

from __future__ import annotations

import concurrent.futures
import json
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any


def post_json(url: str, payload: Any, timeout: float = 8.0) -> tuple[int, Any, float]:
    t0 = time.perf_counter()
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            dt = time.perf_counter() - t0
            return resp.status, json.loads(resp.read().decode("utf-8")), dt
    except urllib.error.HTTPError as err:
        dt = time.perf_counter() - t0
        body = json.loads(err.read().decode("utf-8"))
        err.close()
        return err.code, body, dt


def main() -> int:
    if len(sys.argv) < 2:
        print("Usage: python verify_live.py <BASE_URL>")
        return 2

    base = sys.argv[1].rstrip("/")
    print(f"Checking {base}/health ...")
    t0 = time.perf_counter()
    with urllib.request.urlopen(f"{base}/health", timeout=90.0) as resp:
        health_body = json.loads(resp.read().decode("utf-8"))
        print(f"GET /health -> {resp.status} {health_body} ({time.perf_counter() - t0:.2f}s)")
        assert resp.status == 200 and health_body.get("status") == "ok"

    night0_path = Path(__file__).resolve().parent / "problem_set" / "Night_Watch_Night_0.json"
    if not night0_path.exists():
        night0_path = Path(__file__).resolve().parent / "tests" / "fixtures" / "Night_Watch_Night_0.json"
    if night0_path.exists():
        data = json.loads(night0_path.read_text(encoding="utf-8"))
        sid = f"LIVE-N0-{int(time.time())}"
        deliveries = data["deliveries"]
        for d in deliveries:
            ev = json.loads(json.dumps(d["event"]))
            ev["session_id"] = sid
            st, body, dt = post_json(f"{base}/decide", ev)
            exp = d["body"]
            assert st == d["status"], f"seq={ev['seq']} status {st} != {d['status']}: {body}"
            for k in ("decision", "reason_codes", "matched_rules", "actions", "balance_after", "facts"):
                if k in exp:
                    assert body.get(k) == exp[k], f"seq={ev['seq']} {k}: {body.get(k)} != {exp[k]}"
            assert dt < 8.0, f"seq={ev['seq']} took {dt:.2f}s >= 8s"
            print(f"Night0 seq={ev['seq']} OK ({dt*1000:.0f}ms)")

    # Rush hour concurrency burst (20 concurrent transfers)
    sid_c = f"LIVE-BURST-{int(time.time())}"
    start_ev = {
        "session_id": sid_c, "seq": 1, "type": "SESSION_START",
        "ts": "2026-12-10T22:00:00+06:00", "received_at": "2026-12-10T22:00:00+06:00",
        "config": {
            "night_start": "2026-12-10T22:00:00+06:00", "night_end": "2026-12-11T04:00:00+06:00",
            "hold_capacity_per_hour": 5, "gap_timeout_ms": 1500,
            "accounts": [{"account_id": "A-1", "customer_id": "C-1", "balance": 50000}],
            "rules": {"version": "R1", "default": {"decision": "APPROVE", "reason": "NONE"}, "rules": []},
        },
    }
    st, _, _ = post_json(f"{base}/decide", start_ev)
    assert st == 200

    def send_tr(seq: int) -> tuple[int, Any, float]:
        return post_json(f"{base}/decide", {
            "session_id": sid_c, "seq": seq, "type": "TRANSFER",
            "ts": f"2026-12-10T22:01:{seq:02d}+06:00", "received_at": f"2026-12-10T22:01:{seq:02d}+06:00",
            "customer": {"id": "C-1", "segment": "SALARIED", "age_band": "26-35", "account_age_days": 500, "last_active_days": 1, "avg_monthly_out": 20000, "home_geo": "Dhaka"},
            "account_id": "A-1", "amount": 10000, "rail": "NPSB", "device_id": "D-1", "geo": "Dhaka",
            "counterparty": {"account_id": "X-1", "bank": "Bank", "name": "Payee", "first_seen": None},
        })

    with concurrent.futures.ThreadPoolExecutor(max_workers=10) as pool:
        results = list(pool.map(send_tr, list(range(2, 12))))

    approves = sum(1 for st, b, _ in results if st == 200 and b["decision"] == "APPROVE")
    declines = sum(1 for st, b, _ in results if st == 200 and b["reason_codes"] == ["INSUFFICIENT_FUNDS"])
    max_dt = max(dt for _, _, dt in results)
    assert approves == 5 and declines == 5, f"Expected 5 APPROVE / 5 INSUFFICIENT_FUNDS, got {approves}/{declines}"
    print(f"Concurrency burst (10x 10k on 50k balance): 5 APPROVE, 5 INSUFFICIENT_FUNDS, max latency={max_dt*1000:.0f}ms")
    print("ALL LIVE CHECKS PASSED!")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
