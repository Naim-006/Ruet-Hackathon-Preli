"""Replays Night_Watch_Night_0.json against the server and compares each answer.

Usage:
  python test_night0.py Night_Watch_Night_0.json                 # in-process, LLM replaced by known answers
  python test_night0.py Night_Watch_Night_0.json http://localhost:8000   # real server (needs API key)
"""
import asyncio
import json
import sys

import httpx

KNOWN = {  # Rule Language 1.7: what the P-03 rules compile to (only for offline testing)
    "R-ATO-02": {"when": {"all": [
        {"fact": "f.mins_since_sim_swap", "op": "lte", "value": 60},
        {"fact": "counterparty.is_new", "op": "eq", "value": True},
        {"any": [{"fact": "event.amount", "op": "gte", "value": 50000},
                 {"fact": "f.out_count_10m", "op": "gte", "value": 1}]}]},
        "then": {"decision": "DECLINE", "reason": "ACCOUNT_TAKEOVER", "freeze": True}, "stop": True},
    "R-ATO-03": {"when": {"all": [
        {"fact": "f.failed_logins_45m", "op": "gte", "value": 2},
        {"fact": "f.mins_since_sim_swap", "op": "lte", "value": 60}]},
        "then": {"decision": "HOLD", "reason": "ACCOUNT_TAKEOVER", "freeze": False}, "stop": False},
}


def make_client(base):
    if base:
        return httpx.AsyncClient(base_url=base, timeout=10)
    import compiler
    import main

    async def fake(rs, timeout=6.5):
        return {"default": rs["default"], "rules": [
            {"id": r["id"], "priority": r["priority"], "enabled": r["enabled"], **KNOWN[r["id"]]}
            for r in rs["rules"]]}
    compiler.compile_ruleset = fake
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="http://t", timeout=10)


def compare(exp_status, exp_body, status, body):
    bad = []
    if status != exp_status:
        bad.append(f"status {status} != {exp_status}")
    for k, v in exp_body.items():
        if k == "explanation":
            continue
        if k == "facts":
            for fk, fv in v.items():
                if (body.get("facts") or {}).get(fk, "<absent>") != fv:
                    bad.append(f"facts.{fk}: got {(body.get('facts') or {}).get(fk, '<absent>')} want {fv}")
        elif body.get(k) != v:
            bad.append(f"{k}: got {body.get(k)} want {v}")
    return bad


async def main():
    night = json.load(open(sys.argv[1]))
    base = sys.argv[2] if len(sys.argv) > 2 else None
    client = make_client(base)
    dels = night["deliveries"]
    results = {}

    async def send(i, delay=0.0):
        await asyncio.sleep(delay)
        r = await client.post("/decide", json=dels[i]["event"])
        results[i] = (r.status_code, r.json())

    i = 0
    while i < len(dels):
        if dels[i]["wave"] == "seq":
            await send(i)
            i += 1
        else:  # out-of-order wave: same block sent together
            blk = [j for j in range(i, len(dels)) if dels[j]["wave"] != "seq" and dels[j].get("block") == dels[i].get("block")]
            await asyncio.gather(*[send(j, 0.05 * k) for k, j in enumerate(blk)])
            i = blk[-1] + 1

    ok = 0
    for i, d in enumerate(dels):
        st, body = results[i]
        bad = compare(d["status"], d["body"], st, body)
        tag = "PASS" if not bad else "FAIL"
        ok += not bad
        print(f"seq {d['event']['seq']:>3} {d['event']['type']:<15} {tag} {'; '.join(bad)}")
    print(f"\n{ok}/{len(dels)} deliveries match")

asyncio.run(main())
