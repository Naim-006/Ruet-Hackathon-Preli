"""Per-session isolated state, OOO ordering, gap timeout, idempotency, and ledger."""

from __future__ import annotations

import asyncio
import json
import os
import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from app.compiler import compile_ruleset
from app.engine import collect_referenced_facts, evaluate_ruleset
from app.facts import DHAKA_TZ, HistoryRecord, resolve_fact
from app.keywords import DECISIONS, FRAUD_REASONS, MONEY_IN_TYPES, MONEY_OUT_TYPES
from app.validation import (
    CompiledRuleset,
    ValidationError,
    validate_envelope,
    validate_event_body,
)

ACK_BODY: dict[str, Any] = {
    "decision": "ACK",
    "reason_codes": ["NONE"],
    "matched_rules": [],
    "actions": [],
}


def canonical_json(obj: Any) -> str:
    """Identity of a delivery for duplicate detection.

    ``received_at`` is excluded: it is network delay, not part of the event
    (Problem Statement §7.2), so a re-delivery may carry a different value.
    """
    if isinstance(obj, dict) and "received_at" in obj:
        obj = {k: v for k, v in obj.items() if k != "received_at"}
    return json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


@dataclass(slots=True)
class OpenHold:
    seq: int
    account_id: str
    amount: int
    ev_type: str
    rail: str | None
    counterparty_account_id: str | None


@dataclass(slots=True)
class StoredResult:
    payload_canonical: str
    status_code: int
    body: dict[str, Any]


@dataclass(slots=True)
class PendingSlot:
    seq: int
    payload_canonical: str
    payload: dict[str, Any]
    ts_dt: datetime
    arrived_at: float
    future: asyncio.Future[tuple[int, dict[str, Any]]]


@dataclass
class SessionState:
    session_id: str
    gap_timeout_ms: int
    hold_capacity_per_hour: int
    accounts: dict[str, int]
    account_ids: set[str]
    frozen_accounts: set[str] = field(default_factory=set)
    confirmed_fraud_payees: set[str] = field(default_factory=set)
    open_holds: dict[int, OpenHold] = field(default_factory=dict)
    holds_per_hour: dict[tuple[str, int], int] = field(default_factory=dict)
    history: list[HistoryRecord] = field(default_factory=list)
    processed_events: dict[int, dict[str, Any]] = field(default_factory=dict)
    ruleset: CompiledRuleset = field(
        default_factory=lambda: CompiledRuleset(
            version="", default_decision="APPROVE", default_reason="NONE", rules=[]
        )
    )
    next_expected_seq: int = 1
    completed: dict[int, StoredResult] = field(default_factory=dict)
    pending: dict[int, PendingSlot] = field(default_factory=dict)
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    gap_task: asyncio.Task[None] | None = None
    ended: bool = False
    last_activity_at: float = field(default_factory=time.monotonic)

    def _cancel_gap_task(self) -> None:
        if self.gap_task is not None and not self.gap_task.done():
            self.gap_task.cancel()
        self.gap_task = None

    def _ensure_gap_task(self) -> None:
        if not self.pending:
            self._cancel_gap_task()
            return
        if self.gap_task is not None and not self.gap_task.done():
            return
        target_seq = self.next_expected_seq
        self.gap_task = asyncio.create_task(self._run_gap_timer(target_seq))

    async def _run_gap_timer(self, target_seq: int) -> None:
        try:
            # Cap cumulative wait so buffered events never breach the 8s HTTP timeout
            max_wait_s = float(os.environ.get("NW_MAX_GAP_WAIT_S", "5.5"))
            now = time.monotonic()
            oldest_wait = max((now - slot.arrived_at) for slot in self.pending.values()) if self.pending else 0.0
            remaining_budget = max(0.05, max_wait_s - oldest_wait)
            timeout_s = min(self.gap_timeout_ms / 1000.0, remaining_budget)
            await asyncio.sleep(timeout_s)
        except asyncio.CancelledError:
            return

        async with self.lock:
            if not self.pending or self.next_expected_seq != target_seq:
                return
            # O(1) advancement past every missing seq below the earliest buffered one:
            # any seq < next_expected_seq not in completed gets 409 STALE_SEQ.
            self.next_expected_seq = min(self.pending)
            await self._drain_pending_locked()
            self.last_activity_at = time.monotonic()
            self.gap_task = None
            if self.pending:
                self._ensure_gap_task()

    async def _drain_pending_locked(self) -> None:
        while self.next_expected_seq in self.pending:
            slot = self.pending.pop(self.next_expected_seq)
            status, body = await self._execute_in_order_locked(
                slot.seq, slot.payload, slot.ts_dt, slot.payload_canonical
            )
            if not slot.future.done():
                slot.future.set_result((status, body))
            self.next_expected_seq += 1

    async def _execute_in_order_locked(
        self,
        seq: int,
        payload: dict[str, Any],
        ts_dt: datetime,
        payload_canon: str,
    ) -> tuple[int, dict[str, Any]]:
        ev_type = payload["type"]

        if ev_type == "SESSION_START":
            rules_raw = payload["config"]["rules"]
            # Store default even if compilation fails (Rule Language §1.8)
            raw_def = rules_raw.get("default") if isinstance(rules_raw, dict) else None
            default_dec = raw_def.get("decision", "APPROVE") if isinstance(raw_def, dict) else "APPROVE"
            default_rsn = raw_def.get("reason", "NONE") if isinstance(raw_def, dict) else "NONE"
            try:
                compiled = await asyncio.to_thread(compile_ruleset, rules_raw)
                self.ruleset = compiled
                status, body = 200, dict(ACK_BODY)
            except Exception:  # noqa: BLE001 - any failure to compile is a 422
                self.ruleset = CompiledRuleset(
                    version=str(rules_raw.get("version", "")) if isinstance(rules_raw, dict) else "",
                    default_decision=default_dec if default_dec in DECISIONS else "APPROVE",
                    default_reason=default_rsn if default_rsn in FRAUD_REASONS else "NONE",
                    rules=[],
                )
                status, body = 422, {"error": "COMPILATION_FAILED"}

            self.completed[seq] = StoredResult(payload_canon, status, body)
            return status, body

        if ev_type == "RULES_UPDATE":
            rules_raw = payload["rules"]
            try:
                compiled = await asyncio.to_thread(compile_ruleset, rules_raw)
                self.ruleset = compiled
                status, body = 200, dict(ACK_BODY)
            except Exception:  # noqa: BLE001
                # Previous ruleset stays in force (Rule Language §1.8)
                status, body = 422, {"error": "COMPILATION_FAILED"}

            self.completed[seq] = StoredResult(payload_canon, status, body)
            return status, body

        if ev_type == "SESSION_END":
            self.ended = True
            status, body = 200, dict(ACK_BODY)
            self.completed[seq] = StoredResult(payload_canon, status, body)
            return status, body

        if ev_type == "ANALYST_VERDICT":
            ref_seq = payload["ref_seq"]
            verdict = payload["verdict"]
            ref_ev = self.processed_events.get(ref_seq)
            if ref_ev is not None:
                if verdict == "FRAUD" and ref_ev.get("type") == "TRANSFER":
                    cp = ref_ev.get("counterparty")
                    if isinstance(cp, dict) and isinstance(cp.get("account_id"), str):
                        self.confirmed_fraud_payees.add(cp["account_id"])
                if ref_seq in self.open_holds:
                    hold = self.open_holds.pop(ref_seq)
                    if verdict == "FRAUD":
                        self.accounts[hold.account_id] += hold.amount
                    elif verdict == "LEGIT":
                        if (
                            hold.ev_type == "TRANSFER"
                            and hold.rail == "INTERNAL"
                            and hold.counterparty_account_id is not None
                        ):
                            self.accounts[hold.counterparty_account_id] += hold.amount

            self.processed_events[seq] = payload
            self.history.append(HistoryRecord(seq=seq, ts_dt=ts_dt, event=payload))
            status, body = 200, dict(ACK_BODY)
            self.completed[seq] = StoredResult(payload_canon, status, body)
            return status, body

        # Non-money domain events
        if ev_type not in MONEY_IN_TYPES and ev_type not in MONEY_OUT_TYPES:
            self.processed_events[seq] = payload
            self.history.append(HistoryRecord(seq=seq, ts_dt=ts_dt, event=payload))
            status, body = 200, dict(ACK_BODY)
            self.completed[seq] = StoredResult(payload_canon, status, body)
            return status, body

        # --- Money events pipeline (Problem Statement §10.2) ---
        account_id = payload["account_id"]
        amount = payload["amount"]

        # Step 1: Money coming in (always credited, even if frozen; no rules)
        if ev_type in MONEY_IN_TYPES:
            self.accounts[account_id] += amount
            bal_after = self.accounts[account_id]
            self.processed_events[seq] = payload
            self.history.append(HistoryRecord(seq=seq, ts_dt=ts_dt, event=payload))
            body = {
                "decision": "APPROVE",
                "reason_codes": ["NONE"],
                "matched_rules": [],
                "actions": [],
                "balance_after": bal_after,
                "explanation": f"Approved incoming {ev_type} of {amount} Taka.",
            }
            self.completed[seq] = StoredResult(payload_canon, 200, body)
            return 200, body

        # Money-out events: Step 2 (Frozen)
        if account_id in self.frozen_accounts:
            bal_after = self.accounts[account_id]
            self.processed_events[seq] = payload
            self.history.append(HistoryRecord(seq=seq, ts_dt=ts_dt, event=payload))
            body = {
                "decision": "DECLINE",
                "reason_codes": ["ACCOUNT_FROZEN"],
                "matched_rules": [],
                "actions": [],
                "balance_after": bal_after,
                "explanation": f"Declined because account {account_id} is frozen.",
            }
            self.completed[seq] = StoredResult(payload_canon, 200, body)
            return 200, body

        # Step 3: Insufficient funds
        avail_before = self.accounts[account_id]
        if avail_before < amount:
            self.processed_events[seq] = payload
            self.history.append(HistoryRecord(seq=seq, ts_dt=ts_dt, event=payload))
            body = {
                "decision": "DECLINE",
                "reason_codes": ["INSUFFICIENT_FUNDS"],
                "matched_rules": [],
                "actions": [],
                "balance_after": avail_before,
                "explanation": f"Declined because available balance ({avail_before}) is less than amount ({amount}).",
            }
            self.completed[seq] = StoredResult(payload_canon, 200, body)
            return 200, body

        # Step 4: Rule engine
        all_facts_needed, graded_facts_needed = collect_referenced_facts(self.ruleset)
        facts_eval: dict[str, Any] = {}
        for kw in all_facts_needed:
            try:
                facts_eval[kw] = resolve_fact(
                    kw,
                    payload,
                    ts_dt,
                    avail_before,
                    self.confirmed_fraud_payees,
                    self.history,
                )
            except Exception:  # noqa: BLE001 - a fact that cannot be computed is missing
                facts_eval[kw] = None

        facts_out: dict[str, Any] = {kw: facts_eval[kw] for kw in graded_facts_needed}
        decision, reason_codes, matched_rules, freeze_on_decline = evaluate_ruleset(
            self.ruleset, facts_eval
        )

        # Step 5: Hold capacity (Dhaka clock)
        dhaka_dt = ts_dt.astimezone(DHAKA_TZ)
        hour_key = (dhaka_dt.date().isoformat(), dhaka_dt.hour)
        if decision == "HOLD":
            used = self.holds_per_hour.get(hour_key, 0)
            if used >= self.hold_capacity_per_hour:
                decision = "APPROVE"
                reason_codes = ["HOLD_CAPACITY_EXCEEDED"]
            else:
                self.holds_per_hour[hour_key] = used + 1

        # Step 6: Freeze
        actions: list[dict[str, str]] = []
        if decision == "DECLINE" and freeze_on_decline:
            actions = [{"type": "FREEZE", "account_id": account_id}]
            self.frozen_accounts.add(account_id)

        # Step 7: Apply and store
        if decision == "APPROVE":
            self.accounts[account_id] -= amount
            if ev_type == "TRANSFER" and payload.get("rail") == "INTERNAL":
                cp_acct = payload["counterparty"]["account_id"]
                self.accounts[cp_acct] += amount
        elif decision == "HOLD":
            self.accounts[account_id] -= amount
            cp_acct = payload["counterparty"]["account_id"] if ev_type == "TRANSFER" else None
            self.open_holds[seq] = OpenHold(
                seq=seq,
                account_id=account_id,
                amount=amount,
                ev_type=ev_type,
                rail=payload.get("rail"),
                counterparty_account_id=cp_acct,
            )

        bal_after = self.accounts[account_id]
        self.processed_events[seq] = payload
        self.history.append(HistoryRecord(seq=seq, ts_dt=ts_dt, event=payload))

        rules_str = ", ".join(matched_rules) if matched_rules else "default"
        reasons_str = ", ".join(reason_codes)
        facts_str = ", ".join(f"{k}={json.dumps(v)}" for k, v in facts_out.items())
        explanation = f"{decision} by {rules_str} ({reasons_str})" + (
            f"; facts: {facts_str}." if facts_str else "."
        )

        body = {
            "decision": decision,
            "reason_codes": reason_codes,
            "matched_rules": matched_rules,
            "actions": actions,
            "balance_after": bal_after,
            "facts": facts_out,
            "explanation": explanation,
        }
        self.completed[seq] = StoredResult(payload_canon, 200, body)
        return 200, body


class SessionManager:
    """Manages isolated sessions and routes events."""

    def __init__(
        self,
        max_sessions: int = 1024,
        session_ttl_s: float | None = None,
        max_pending_per_session: int = 4096,
    ) -> None:
        self._sessions: dict[str, SessionState] = {}
        self._max_sessions = max_sessions
        self._session_ttl_s = (
            session_ttl_s
            if session_ttl_s is not None
            else float(os.environ.get("NW_SESSION_TTL_S", "300.0"))
        )
        self._max_pending_per_session = max_pending_per_session
        self._global_lock = asyncio.Lock()

    def _evict_ended_if_needed_locked(self) -> None:
        if len(self._sessions) < self._max_sessions:
            return
        now = time.monotonic()
        expired = [
            (st.last_activity_at, sid)
            for sid, st in self._sessions.items()
            if st.ended
            and not st.pending
            and st.gap_task is None
            and (now - st.last_activity_at) >= self._session_ttl_s
        ]
        expired.sort()
        for _, sid in expired:
            if len(self._sessions) < self._max_sessions:
                break
            del self._sessions[sid]

    async def handle_event(self, payload: Any) -> tuple[int, dict[str, Any]]:
        try:
            session_id, seq, ev_type, ts_dt = validate_envelope(payload)
        except ValidationError as err:
            return err.status_code, {"error": err.code}

        payload_canon = canonical_json(payload)

        async with self._global_lock:
            session = self._sessions.get(session_id)
            if session is None:
                if ev_type != "SESSION_START":
                    return 400, {"error": "UNKNOWN_SESSION"}
                # Validate SESSION_START body BEFORE creating session!
                try:
                    validate_event_body(payload, ev_type, None)
                    if seq != 1:
                        raise ValidationError("INVALID_FIELD", 400, "SESSION_START must have seq=1")
                except ValidationError as err:
                    return err.status_code, {"error": err.code}

                self._evict_ended_if_needed_locked()
                cfg = payload["config"]
                accounts = {a["account_id"]: a["balance"] for a in cfg["accounts"]}
                session = SessionState(
                    session_id=session_id,
                    gap_timeout_ms=cfg["gap_timeout_ms"],
                    hold_capacity_per_hour=cfg["hold_capacity_per_hour"],
                    accounts=accounts,
                    account_ids=set(accounts.keys()),
                )
                self._sessions[session_id] = session
            else:
                if ev_type == "SESSION_START" and seq != 1:
                    return 400, {"error": "INVALID_FIELD"}
                # Validate event body against existing session's accounts
                try:
                    validate_event_body(payload, ev_type, session.account_ids)
                except ValidationError as err:
                    return err.status_code, {"error": err.code}

        # Now operate under the per-session lock
        wait_future: asyncio.Future[tuple[int, dict[str, Any]]] | None = None

        async with session.lock:
            session.last_activity_at = time.monotonic()
            # 1. Duplicate check in completed
            if seq in session.completed:
                stored = session.completed[seq]
                if stored.payload_canonical == payload_canon:
                    return stored.status_code, stored.body
                return 409, {"error": "PAYLOAD_MISMATCH"}

            # 2. Duplicate check in pending buffer
            if seq in session.pending:
                slot = session.pending[seq]
                if slot.payload_canonical == payload_canon:
                    wait_future = slot.future
                else:
                    return 409, {"error": "PAYLOAD_MISMATCH"}
            elif seq < session.next_expected_seq:
                # 3. Stale seq (slot already passed without it)
                return 409, {"error": "STALE_SEQ"}
            elif seq == session.next_expected_seq:
                # 4. Expected next seq arrived!
                session._cancel_gap_task()
                status, body = await session._execute_in_order_locked(
                    seq, payload, ts_dt, payload_canon
                )
                session.next_expected_seq += 1
                await session._drain_pending_locked()
                if session.pending:
                    session._ensure_gap_task()
                return status, body
            else:
                # 5. Future seq (OOO) -> buffer and wait
                if len(session.pending) >= self._max_pending_per_session:
                    return 503, {"error": "SESSION_OVERLOADED"}
                loop = asyncio.get_running_loop()
                fut: asyncio.Future[tuple[int, dict[str, Any]]] = loop.create_future()
                session.pending[seq] = PendingSlot(
                    seq=seq,
                    payload_canonical=payload_canon,
                    payload=payload,
                    ts_dt=ts_dt,
                    arrived_at=time.monotonic(),
                    future=fut,
                )
                session._ensure_gap_task()
                wait_future = fut

        assert wait_future is not None
        return await wait_future
