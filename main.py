"""Night Watch - real-time rule engine (RUET CSE Fest 2K27, Mission 01).
Run locally:  uvicorn main:app --port 8000
"""
import asyncio
import json
import re
from datetime import datetime

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

import compiler
from engine import run_rules
from features import MONEY_IN, MONEY_OUT, MONEY, parse_ts

app = FastAPI()

TYPES = {"ANALYST_VERDICT", "BENEFICIARY_ADD", "BILL_PAY", "CARD_TXN", "DEVICE_CHANGE", "LOGIN",
         "MFS_CASHOUT", "PASSWORD_RESET", "REMITTANCE_IN", "RULES_UPDATE", "SALARY_CREDIT",
         "SESSION_END", "SESSION_START", "SIM_SWAP", "TRANSFER"}
TS_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\+06:00$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
SEGMENTS = {"STUDENT", "SALARIED", "BUSINESS", "ELDERLY", "EXPAT_FAMILY", "GENERAL"}
AGE_BANDS = {"18-25", "26-35", "36-45", "46-59", "60+"}
RAILS = {"NPSB", "BEFTN", "RTGS", "INTERNAL"}

ACK = {"decision": "ACK", "reason_codes": ["NONE"], "matched_rules": [], "actions": []}

# required fields per type (memo is optional)
FIELDS = {
    "ANALYST_VERDICT": ["ref_seq", "verdict"],
    "BENEFICIARY_ADD": ["customer", "beneficiary"],
    "BILL_PAY": ["customer", "account_id", "amount", "biller_category"],
    "CARD_TXN": ["customer", "account_id", "amount", "card_id", "merchant", "entry_mode"],
    "DEVICE_CHANGE": ["customer", "old_device_id", "new_device_id"],
    "LOGIN": ["customer", "device_id", "geo", "success"],
    "MFS_CASHOUT": ["customer", "account_id", "amount", "agent_id", "geo"],
    "PASSWORD_RESET": ["customer", "device_id", "method"],
    "REMITTANCE_IN": ["customer", "account_id", "amount", "source_country"],
    "RULES_UPDATE": ["rules"],
    "SALARY_CREDIT": ["customer", "account_id", "amount", "source"],
    "SESSION_END": [],
    "SESSION_START": ["config"],
    "SIM_SWAP": ["customer"],
    "TRANSFER": ["customer", "account_id", "amount", "rail", "device_id", "geo", "counterparty"],
}
STRING_FIELDS = {"account_id", "biller_category", "card_id", "old_device_id", "new_device_id",
                 "device_id", "geo", "agent_id", "method", "source_country", "source"}


class BadEvent(Exception):
    def __init__(self, status, code):
        self.status, self.code = status, code


def err(status, code):
    return JSONResponse(status_code=status, content={"error": code})


def is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def need(obj, keys):
    for k in keys:
        if k not in obj or obj[k] is None:
            raise BadEvent(400, "MISSING_FIELD")


def check_ts(v):
    if not isinstance(v, str) or not TS_RE.match(v):
        raise BadEvent(400, "INVALID_FIELD")
    try:
        datetime.fromisoformat(v)
    except ValueError:
        raise BadEvent(400, "INVALID_FIELD")


def check_str(v):
    if not isinstance(v, str):
        raise BadEvent(400, "INVALID_FIELD")


def check_dict(v):
    if not isinstance(v, dict):
        raise BadEvent(400, "INVALID_FIELD")


def validate(ev):
    """Shape checks that need no session. Raises BadEvent."""
    need(ev, ["session_id", "seq", "type", "ts", "received_at"])
    if not isinstance(ev["type"], str) or ev["type"] not in TYPES:
        raise BadEvent(400, "UNKNOWN_TYPE")
    t = ev["type"]
    need(ev, FIELDS[t])
    # nested required fields
    if "customer" in FIELDS[t]:
        check_dict(ev["customer"])
        need(ev["customer"], ["id", "segment", "age_band", "account_age_days", "last_active_days",
                              "avg_monthly_out", "home_geo"])
    if t == "TRANSFER":
        check_dict(ev["counterparty"])
        need(ev["counterparty"], ["account_id", "bank", "name"])
        if "first_seen" not in ev["counterparty"]:
            raise BadEvent(400, "MISSING_FIELD")
    if t == "CARD_TXN":
        check_dict(ev["merchant"])
        need(ev["merchant"], ["id", "category", "country"])
    if t == "BENEFICIARY_ADD":
        check_dict(ev["beneficiary"])
        need(ev["beneficiary"], ["account_id", "bank", "name"])
    if t == "SESSION_START":
        check_dict(ev["config"])
        need(ev["config"], ["night_start", "night_end", "hold_capacity_per_hour", "gap_timeout_ms",
                            "accounts", "rules"])

    # types / values
    check_str(ev["session_id"])
    if not is_int(ev["seq"]) or ev["seq"] < 1:
        raise BadEvent(400, "INVALID_FIELD")
    check_ts(ev["ts"])
    check_ts(ev["received_at"])
    for k in FIELDS[t]:
        if k in STRING_FIELDS:
            check_str(ev[k])
    if "amount" in FIELDS[t] and (not is_int(ev["amount"]) or ev["amount"] <= 0):
        raise BadEvent(400, "INVALID_FIELD")
    if "customer" in FIELDS[t]:
        c = ev["customer"]
        check_str(c["id"]); check_str(c["home_geo"])
        if c["segment"] not in SEGMENTS or c["age_band"] not in AGE_BANDS:
            raise BadEvent(400, "INVALID_FIELD")
        for k in ("account_age_days", "last_active_days", "avg_monthly_out"):
            if not is_int(c[k]) or c[k] < 0:
                raise BadEvent(400, "INVALID_FIELD")
    if t == "TRANSFER":
        if ev["rail"] not in RAILS:
            raise BadEvent(400, "INVALID_FIELD")
        cp = ev["counterparty"]
        for k in ("account_id", "bank", "name"):
            check_str(cp[k])
        fs = cp["first_seen"]
        if fs is not None:
            if not isinstance(fs, str) or not DATE_RE.match(fs):
                raise BadEvent(400, "INVALID_FIELD")
            try:
                datetime.strptime(fs, "%Y-%m-%d")
            except ValueError:
                raise BadEvent(400, "INVALID_FIELD")
    if t in ("TRANSFER", "MFS_CASHOUT") and ev.get("memo") is not None:
        check_str(ev["memo"])
    if t == "CARD_TXN":
        if ev["entry_mode"] not in ("ONLINE", "POS"):
            raise BadEvent(400, "INVALID_FIELD")
        for k in ("id", "category", "country"):
            check_str(ev["merchant"][k])
    if t == "LOGIN" and not isinstance(ev["success"], bool):
        raise BadEvent(400, "INVALID_FIELD")
    if t == "ANALYST_VERDICT":
        if not is_int(ev["ref_seq"]) or ev["ref_seq"] < 1 or ev["verdict"] not in ("FRAUD", "LEGIT"):
            raise BadEvent(400, "INVALID_FIELD")
    if t == "BENEFICIARY_ADD":
        for k in ("account_id", "bank", "name"):
            check_str(ev["beneficiary"][k])
    if t == "SESSION_START":
        cfg = ev["config"]
        check_ts(cfg["night_start"]); check_ts(cfg["night_end"])
        if not is_int(cfg["hold_capacity_per_hour"]) or cfg["hold_capacity_per_hour"] < 0:
            raise BadEvent(400, "INVALID_FIELD")
        if not is_int(cfg["gap_timeout_ms"]) or cfg["gap_timeout_ms"] < 0:
            raise BadEvent(400, "INVALID_FIELD")
        if not isinstance(cfg["accounts"], list):
            raise BadEvent(400, "INVALID_FIELD")
        check_dict(cfg["rules"])
    if t == "RULES_UPDATE":
        check_dict(ev["rules"])


def norm_payload(ev):
    d = {k: v for k, v in ev.items() if k != "received_at"}
    return json.dumps(d, sort_keys=True, ensure_ascii=False)


class Session:
    def __init__(self, ev):
        cfg = ev["config"]
        self.id = ev["session_id"]
        self.lock = asyncio.Lock()
        self.gap = cfg["gap_timeout_ms"] / 1000.0
        self.capacity = cfg["hold_capacity_per_hour"]
        self.balance = {}      # available balance
        self.owner = {}
        for a in cfg["accounts"]:
            self.balance[a["account_id"]] = a["balance"]
            self.owner[a["account_id"]] = a.get("customer_id")
        self.frozen = set()
        self.holds = {}        # seq -> {acc, amount, to, open}
        self.hold_used = {}    # "YYYY-MM-DDTHH" -> count
        self.fraud_payees = set()
        self.history = []      # processed events in seq order
        self.by_seq = {}
        self.stored = {}       # seq -> (status, body, normalized payload)
        self.pending = {}      # seq -> (event, future)
        self.next_seq = 2
        self.gap_target = None
        self.ruleset = {"default": cfg["rules"].get("default") or {"decision": "APPROVE", "reason": "NONE"},
                        "rules": []}

    # ---------------- ordering ----------------
    async def drain(self):
        while self.next_seq in self.pending:
            ev, fut = self.pending.pop(self.next_seq)
            try:
                status, body = await self.process(ev)
            except Exception as e:  # never crash a night
                print("process error", repr(e))
                status, body = 200, dict(ACK)
            self.stored[ev["seq"]] = (status, body, norm_payload(ev))
            if not fut.done():
                fut.set_result((status, body))
            self.next_seq += 1
        if self.pending and self.gap_target != self.next_seq:
            self.gap_target = self.next_seq
            asyncio.create_task(self.gap_timer(self.next_seq))

    async def gap_timer(self, target):
        await asyncio.sleep(self.gap)
        async with self.lock:
            if self.next_seq == target and target not in self.pending and self.pending:
                self.next_seq += 1  # give up the missing seq
                self.gap_target = None
                await self.drain()
            elif self.gap_target == target:
                self.gap_target = None
                if self.pending:
                    await self.drain()

    async def submit(self, ev):
        seq = ev["seq"]
        async with self.lock:
            if seq in self.stored:
                st, body, p = self.stored[seq]
                if p != norm_payload(ev):
                    return 409, {"error": "PAYLOAD_MISMATCH"}
                return st, body
            if seq < self.next_seq:
                return 409, {"error": "STALE_SEQ"}
            if seq in self.pending:
                if norm_payload(self.pending[seq][0]) != norm_payload(ev):
                    return 409, {"error": "PAYLOAD_MISMATCH"}
                fut = self.pending[seq][1]
            else:
                fut = asyncio.get_running_loop().create_future()
                self.pending[seq] = (ev, fut)
                await self.drain()
        return await asyncio.shield(fut)

    # ---------------- processing ----------------
    async def process(self, ev):
        t = ev["type"]
        if t == "RULES_UPDATE":
            try:
                self.ruleset = await compiler.compile_ruleset(ev["rules"])
                res = (200, dict(ACK))
            except Exception as e:
                print("compile failed", repr(e))
                res = (422, {"error": "COMPILATION_FAILED"})  # previous ruleset stays
            self._remember(ev)
            return res
        if t == "ANALYST_VERDICT":
            self.verdict(ev)
            self._remember(ev)
            return 200, dict(ACK)
        if t in MONEY:
            body = self.money(ev)
            self._remember(ev)
            return 200, body
        self._remember(ev)
        return 200, dict(ACK)

    def _remember(self, ev):
        self.history.append(ev)
        self.by_seq[ev["seq"]] = ev

    def verdict(self, ev):
        ref = ev["ref_seq"]
        h = self.holds.get(ref)
        if h and h["open"]:
            h["open"] = False
            if ev["verdict"] == "FRAUD":
                self.balance[h["acc"]] += h["amount"]          # released
            else:
                if h["to"]:
                    self.balance[h["to"]] += h["amount"]      # captured, credit internal receiver
        ref_ev = self.by_seq.get(ref)
        if ev["verdict"] == "FRAUD" and ref_ev and ref_ev["type"] == "TRANSFER":
            self.fraud_payees.add(ref_ev["counterparty"]["account_id"])

    def money(self, ev):
        acc, amt, t = ev["account_id"], ev["amount"], ev["type"]
        if t in MONEY_IN:
            self.balance[acc] += amt
            return {"decision": "APPROVE", "reason_codes": ["NONE"], "matched_rules": [], "actions": [],
                    "balance_after": self.balance[acc],
                    "explanation": f"Money in: {amt} credited to {acc}."}
        avail = self.balance[acc]
        if acc in self.frozen:
            return {"decision": "DECLINE", "reason_codes": ["ACCOUNT_FROZEN"], "matched_rules": [],
                    "actions": [], "balance_after": avail, "explanation": f"{acc} is frozen."}
        if avail < amt:
            return {"decision": "DECLINE", "reason_codes": ["INSUFFICIENT_FUNDS"], "matched_rules": [],
                    "actions": [], "balance_after": avail,
                    "explanation": f"Available {avail} is lower than amount {amt}."}

        ctx = {"available_before": avail, "fraud_payees": self.fraud_payees, "history": self.history}
        decision, reasons, matched, freeze, facts = run_rules(self.ruleset, ev, ctx)

        if decision == "HOLD":
            hk = ev["ts"][:13]
            if self.hold_used.get(hk, 0) >= self.capacity:
                decision, reasons = "APPROVE", ["HOLD_CAPACITY_EXCEEDED"]
            else:
                self.hold_used[hk] = self.hold_used.get(hk, 0) + 1

        actions = []
        if decision == "DECLINE" and freeze:
            actions = [{"type": "FREEZE", "account_id": acc}]
            self.frozen.add(acc)

        to = None
        if t == "TRANSFER" and ev["rail"] == "INTERNAL":
            to = ev["counterparty"]["account_id"]
        if decision == "APPROVE":
            self.balance[acc] -= amt
            if to:
                self.balance[to] += amt
        elif decision == "HOLD":
            self.balance[acc] -= amt
            self.holds[ev["seq"]] = {"acc": acc, "amount": amt, "to": to, "open": True}

        fact_txt = ", ".join(f"{k}={json.dumps(v)}" for k, v in facts.items())
        expl = (f"{decision} by {', '.join(matched)} ({', '.join(reasons)}); facts: {fact_txt}."
                if matched else f"{decision} by default ({', '.join(reasons)}); facts: {fact_txt}.")
        return {"decision": decision, "reason_codes": reasons, "matched_rules": matched,
                "actions": actions, "balance_after": self.balance[acc], "facts": facts,
                "explanation": expl}


SESSIONS = {}
CREATE_LOCK = asyncio.Lock()


@app.get("/health")
async def health():
    return {"status": "ok"}


@app.post("/decide")
async def decide(request: Request):
    raw = await request.body()
    try:
        ev = json.loads(raw)
    except Exception:
        return err(400, "MALFORMED_JSON")
    if not isinstance(ev, dict):
        return err(400, "MALFORMED_JSON")
    try:
        validate(ev)
        sid = ev["session_id"]
        if ev["type"] == "SESSION_START":
            async with CREATE_LOCK:
                s = SESSIONS.get(sid)
                fresh = s is None
                if fresh:
                    if ev["seq"] != 1:
                        raise BadEvent(400, "INVALID_FIELD")
                    s = Session(ev)
                    SESSIONS[sid] = s
            if fresh or 1 not in s.stored:
                async with s.lock:
                    if 1 not in s.stored:
                        try:
                            s.ruleset = await compiler.compile_ruleset(ev["config"]["rules"])
                            res = (200, dict(ACK))
                        except Exception as e:
                            print("compile failed", repr(e))
                            res = (422, {"error": "COMPILATION_FAILED"})
                        s._remember(ev)
                        s.stored[1] = (res[0], res[1], norm_payload(ev))
            status, body = await s.submit(ev)
            return JSONResponse(status_code=status, content=body)

        s = SESSIONS.get(sid)
        if s is None:
            raise BadEvent(400, "UNKNOWN_SESSION")
        if ev["type"] in MONEY:
            if ev["account_id"] not in s.balance:
                raise BadEvent(400, "UNKNOWN_ACCOUNT")
            if ev["type"] == "TRANSFER" and ev["rail"] == "INTERNAL" \
                    and ev["counterparty"]["account_id"] not in s.balance:
                raise BadEvent(400, "UNKNOWN_ACCOUNT")
        status, body = await s.submit(ev)
        return JSONResponse(status_code=status, content=body)
    except BadEvent as b:
        return err(b.status, b.code)
