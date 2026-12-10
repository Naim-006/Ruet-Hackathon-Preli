"""Fact and windowed feature computation for Night Watch."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Any

from app.keywords import (
    BUILTIN_FACT_KEYWORDS,
    FEATURE_KEYWORDS,
    MONEY_OUT_TYPES,
)
from app.validation import is_strict_int

DHAKA_TZ = timezone(timedelta(hours=6))
OUTGOING_TYPES = frozenset({"TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY"})


@dataclass(slots=True)
class HistoryRecord:
    seq: int
    ts_dt: datetime
    event: dict[str, Any]


def get_event_field(event: dict[str, Any], keyword: str) -> Any:
    """Resolve an `event.<path>` keyword against the current event."""
    if not keyword.startswith("event."):
        return None
    parts = keyword.split(".")[1:]
    cur: Any = event
    for p in parts:
        if not isinstance(cur, dict) or p not in cur:
            return None
        cur = cur[p]
    return cur


def _key_account(ev: dict[str, Any]) -> Any:
    return ev.get("account_id")


def _key_customer(ev: dict[str, Any]) -> Any:
    c = ev.get("customer")
    return c.get("id") if isinstance(c, dict) else None


def _key_card(ev: dict[str, Any]) -> Any:
    return ev.get("card_id")


def _key_device(ev: dict[str, Any]) -> Any:
    return ev.get("device_id")


def _key_counterparty(ev: dict[str, Any]) -> Any:
    cp = ev.get("counterparty")
    return cp.get("account_id") if isinstance(cp, dict) else None


def _strict_val_key(val: Any) -> tuple[type, Any]:
    return (type(val), val)


def compute_builtin_fact(
    keyword: str,
    event: dict[str, Any],
    ts_dt: datetime,
    account_balance: int | None,
    confirmed_fraud_payees: set[str],
    history: list[HistoryRecord],
) -> Any:
    """Compute a built-in fact for the current event."""
    ev_type = event.get("type")
    if keyword == "account.balance":
        return account_balance if ev_type in MONEY_OUT_TYPES else None

    if keyword == "txn.hour":
        return ts_dt.astimezone(DHAKA_TZ).hour if ev_type in MONEY_OUT_TYPES else None

    if keyword == "txn.geo_is_home":
        if ev_type not in MONEY_OUT_TYPES:
            return None
        geo = event.get("geo")
        cust = event.get("customer")
        home_geo = cust.get("home_geo") if isinstance(cust, dict) else None
        if geo is None or home_geo is None:
            return None
        return geo == home_geo

    if keyword == "txn.amount_pct_of_monthly_avg":
        if ev_type not in MONEY_OUT_TYPES:
            return None
        amount = event.get("amount")
        cust = event.get("customer")
        avg_out = cust.get("avg_monthly_out") if isinstance(cust, dict) else None
        if not is_strict_int(amount) or not is_strict_int(avg_out):
            return None
        return (amount * 100) // max(1, avg_out)

    if keyword == "counterparty.is_new":
        if ev_type != "TRANSFER":
            return None
        cp = event.get("counterparty")
        if not isinstance(cp, dict):
            return None
        return cp.get("first_seen") is None

    if keyword == "counterparty.first_seen_days":
        if ev_type != "TRANSFER":
            return None
        cp = event.get("counterparty")
        fs = cp.get("first_seen") if isinstance(cp, dict) else None
        if not isinstance(fs, str):
            return None
        try:
            fs_date = date.fromisoformat(fs)
        except ValueError:
            return None
        return (ts_dt.astimezone(DHAKA_TZ).date() - fs_date).days

    if keyword == "counterparty.confirmed_fraud":
        if ev_type != "TRANSFER":
            return None
        cp_acct = _key_counterparty(event)
        return cp_acct in confirmed_fraud_payees if cp_acct is not None else False

    if keyword == "counterparty.mins_since_beneficiary_add":
        if ev_type != "TRANSFER":
            return None
        cust_id = _key_customer(event)
        cp_acct = _key_counterparty(event)
        if cust_id is None or cp_acct is None:
            return None
        for rec in reversed(history):
            if rec.event.get("type") == "BENEFICIARY_ADD" and _key_customer(rec.event) == cust_id:
                ben = rec.event.get("beneficiary")
                if isinstance(ben, dict) and ben.get("account_id") == cp_acct:
                    return int((ts_dt - rec.ts_dt).total_seconds()) // 60
        return None

    return None


def _in_window(past_ts: datetime, cur_ts: datetime, minutes: int) -> bool:
    diff = (cur_ts - past_ts).total_seconds()
    return 0 <= diff <= minutes * 60


def _windowed_records(
    history: list[HistoryRecord],
    cur_ts: datetime,
    minutes: int,
    event: dict[str, Any],
    include_current: bool,
) -> list[HistoryRecord]:
    res = [r for r in history if _in_window(r.ts_dt, cur_ts, minutes)]
    if include_current:
        res.append(HistoryRecord(seq=0, ts_dt=cur_ts, event=event))
    return res


def compute_feature(
    keyword: str,
    event: dict[str, Any],
    ts_dt: datetime,
    history: list[HistoryRecord],
) -> Any:
    """Compute any defined `f.*` feature from history and current event."""
    if keyword not in FEATURE_KEYWORDS:
        return None

    # --- Distinct counts ---
    if keyword == "f.agents_90m":
        acct = _key_account(event)
        if acct is None:
            return None
        vals = set()
        for r in _windowed_records(history, ts_dt, 90, event, include_current=True):
            if r.event.get("type") == "MFS_CASHOUT" and _key_account(r.event) == acct:
                ag = r.event.get("agent_id")
                if ag is not None:
                    vals.add(_strict_val_key(ag))
        return len(vals)

    if keyword in ("f.cp_senders_30m", "f.payers_60m", "f.senders_15m", "f.senders_to_cp_60m"):
        cp_acct = _key_counterparty(event)
        if cp_acct is None:
            return None
        window_map = {
            "f.cp_senders_30m": (30, True),
            "f.payers_60m": (60, False),
            "f.senders_15m": (15, True),
            "f.senders_to_cp_60m": (60, True),
        }
        mins, inc = window_map[keyword]
        vals = set()
        for r in _windowed_records(history, ts_dt, mins, event, include_current=inc):
            if r.event.get("type") == "TRANSFER" and _key_counterparty(r.event) == cp_acct:
                sa = _key_account(r.event)
                if sa is not None:
                    vals.add(_strict_val_key(sa))
        return len(vals)

    if keyword == "f.dev_people_60m":
        dev = _key_device(event)
        if dev is None:
            return None
        vals = set()
        for r in _windowed_records(history, ts_dt, 60, event, include_current=False):
            if r.event.get("type") in ("LOGIN", "TRANSFER") and _key_device(r.event) == dev:
                cid = _key_customer(r.event)
                if cid is not None:
                    vals.add(_strict_val_key(cid))
        return len(vals)

    if keyword == "f.devices_60m":
        cid = _key_customer(event)
        if cid is None:
            return None
        vals = set()
        for r in _windowed_records(history, ts_dt, 60, event, include_current=False):
            if r.event.get("type") == "LOGIN" and _key_customer(r.event) == cid:
                dev = _key_device(r.event)
                if dev is not None:
                    vals.add(_strict_val_key(dev))
        return len(vals)

    # --- Bill / Card / Cashout counts & max ---
    if keyword == "f.bills_20m":
        acct = _key_account(event)
        if acct is None:
            return None
        return sum(
            1 for r in _windowed_records(history, ts_dt, 20, event, include_current=False)
            if r.event.get("type") == "BILL_PAY" and _key_account(r.event) == acct
        )

    if keyword in ("f.card_cnt_5m", "f.card_count_10m", "f.card_txn_15m", "f.card_30m"):
        card = _key_card(event)
        if card is None:
            return None
        mins = {
            "f.card_cnt_5m": 5,
            "f.card_count_10m": 10,
            "f.card_txn_15m": 15,
            "f.card_30m": 30,
        }[keyword]
        return sum(
            1 for r in _windowed_records(history, ts_dt, mins, event, include_current=False)
            if r.event.get("type") == "CARD_TXN" and _key_card(r.event) == card
        )

    if keyword == "f.small_card_10m":
        card = _key_card(event)
        if card is None:
            return None
        return sum(
            1 for r in _windowed_records(history, ts_dt, 10, event, include_current=False)
            if r.event.get("type") == "CARD_TXN"
            and _key_card(r.event) == card
            and is_strict_int(r.event.get("amount"))
            and r.event["amount"] <= 100
        )

    if keyword in ("f.card_max_120m", "f.card_max_30m"):
        card = _key_card(event)
        if card is None:
            return None
        mins, inc = (120, True) if keyword == "f.card_max_120m" else (30, False)
        amts = [
            r.event["amount"]
            for r in _windowed_records(history, ts_dt, mins, event, include_current=inc)
            if r.event.get("type") == "CARD_TXN"
            and _key_card(r.event) == card
            and is_strict_int(r.event.get("amount"))
        ]
        return max(amts) if amts else None

    if keyword == "f.cash_count_60m":
        cid = _key_customer(event)
        if cid is None:
            return None
        return sum(
            1 for r in _windowed_records(history, ts_dt, 60, event, include_current=False)
            if r.event.get("type") == "MFS_CASHOUT" and _key_customer(r.event) == cid
        )

    if keyword == "f.cash_max_45m":
        acct = _key_account(event)
        if acct is None:
            return None
        amts = [
            r.event["amount"]
            for r in _windowed_records(history, ts_dt, 45, event, include_current=False)
            if r.event.get("type") == "MFS_CASHOUT"
            and _key_account(r.event) == acct
            and is_strict_int(r.event.get("amount"))
        ]
        return max(amts) if amts else None

    if keyword == "f.cashouts_10m":
        acct = _key_account(event)
        if acct is None:
            return None
        return sum(
            1 for r in _windowed_records(history, ts_dt, 10, event, include_current=False)
            if r.event.get("type") == "MFS_CASHOUT" and _key_account(r.event) == acct
        )

    # --- Customer & device counts/sums ---
    if keyword == "f.cust_amt_60m":
        cid = _key_customer(event)
        if cid is None:
            return None
        return sum(
            r.event["amount"]
            for r in _windowed_records(history, ts_dt, 60, event, include_current=False)
            if r.event.get("type") in ("TRANSFER", "LOGIN")
            and _key_customer(r.event) == cid
            and is_strict_int(r.event.get("amount"))
        )

    if keyword == "f.dev_big_60m":
        dev = _key_device(event)
        if dev is None:
            return None
        return sum(
            1 for r in _windowed_records(history, ts_dt, 60, event, include_current=False)
            if r.event.get("type") in ("TRANSFER", "MFS_CASHOUT")
            and _key_device(r.event) == dev
            and is_strict_int(r.event.get("amount"))
            and r.event["amount"] >= 10000
        )

    if keyword == "f.dev_fail_30m":
        dev = _key_device(event)
        if dev is None:
            return None
        return sum(
            1 for r in _windowed_records(history, ts_dt, 30, event, include_current=False)
            if r.event.get("type") == "LOGIN"
            and _key_device(r.event) == dev
            and r.event.get("success") is False
        )

    if keyword in (
        "f.failed_25m",
        "f.failed_logins_20m",
        "f.failed_logins_30m",
        "f.failed_logins_45m",
        "f.failed_logins_60m",
    ):
        cid = _key_customer(event)
        if cid is None:
            return None
        mins = {
            "f.failed_25m": 25,
            "f.failed_logins_20m": 20,
            "f.failed_logins_30m": 30,
            "f.failed_logins_45m": 45,
            "f.failed_logins_60m": 60,
        }[keyword]
        return sum(
            1 for r in _windowed_records(history, ts_dt, mins, event, include_current=False)
            if r.event.get("type") == "LOGIN"
            and _key_customer(r.event) == cid
            and r.event.get("success") is False
        )

    # --- Latest earlier fields ---
    if keyword == "f.last_memo":
        acct = _key_account(event)
        if acct is None:
            return None
        for r in reversed(history):
            if r.event.get("type") == "TRANSFER" and _key_account(r.event) == acct:
                return r.event.get("memo")
        return None

    if keyword == "f.last_out_memo":
        acct = _key_account(event)
        if acct is None:
            return None
        for r in reversed(history):
            if r.event.get("type") in ("TRANSFER", "MFS_CASHOUT") and _key_account(r.event) == acct:
                return r.event.get("memo")
        return None

    if keyword == "f.last_reset_method":
        cid = _key_customer(event)
        if cid is None:
            return None
        for r in reversed(history):
            if r.event.get("type") == "PASSWORD_RESET" and _key_customer(r.event) == cid:
                return r.event.get("method")
        return None

    if keyword == "f.new_device":
        cid = _key_customer(event)
        if cid is None:
            return None
        for r in reversed(history):
            if r.event.get("type") == "DEVICE_CHANGE" and _key_customer(r.event) == cid:
                return r.event.get("new_device_id")
        return None

    # --- Minutes since ---
    if keyword == "f.mins_since_device_change":
        cid = _key_customer(event)
        if cid is None:
            return None
        for r in reversed(history):
            if r.event.get("type") == "DEVICE_CHANGE" and _key_customer(r.event) == cid:
                return int((ts_dt - r.ts_dt).total_seconds()) // 60
        return None

    if keyword == "f.mins_since_fail":
        cid = _key_customer(event)
        if cid is None:
            return None
        for r in reversed(history):
            if (
                r.event.get("type") == "LOGIN"
                and _key_customer(r.event) == cid
                and r.event.get("success") is False
            ):
                return int((ts_dt - r.ts_dt).total_seconds()) // 60
        return None

    if keyword == "f.mins_since_login":
        cid = _key_customer(event)
        if cid is None:
            return None
        for r in reversed(history):
            if (
                r.event.get("type") == "LOGIN"
                and _key_customer(r.event) == cid
                and r.event.get("success") is True
            ):
                return int((ts_dt - r.ts_dt).total_seconds()) // 60
        return None

    if keyword == "f.mins_since_out":
        acct = _key_account(event)
        if acct is None:
            return None
        for r in reversed(history):
            if r.event.get("type") in OUTGOING_TYPES and _key_account(r.event) == acct:
                return int((ts_dt - r.ts_dt).total_seconds()) // 60
        return None

    if keyword == "f.mins_since_reset":
        cid = _key_customer(event)
        if cid is None:
            return None
        for r in reversed(history):
            if r.event.get("type") == "PASSWORD_RESET" and _key_customer(r.event) == cid:
                return int((ts_dt - r.ts_dt).total_seconds()) // 60
        return None

    if keyword == "f.mins_since_sim_swap":
        cid = _key_customer(event)
        if cid is None:
            return None
        for r in reversed(history):
            if r.event.get("type") == "SIM_SWAP" and _key_customer(r.event) == cid:
                return int((ts_dt - r.ts_dt).total_seconds()) // 60
        return None

    # --- Outgoing counts and sums ---
    if keyword in (
        "f.out_count_10m",
        "f.out_count_15m",
        "f.out_count_20m",
        "f.out_count_25m",
        "f.out_count_30m",
        "f.out_cnt_60m",
    ):
        acct = _key_account(event)
        if acct is None:
            return None
        mins = {
            "f.out_count_10m": 10,
            "f.out_count_15m": 15,
            "f.out_count_20m": 20,
            "f.out_count_25m": 25,
            "f.out_count_30m": 30,
            "f.out_cnt_60m": 60,
        }[keyword]
        return sum(
            1 for r in _windowed_records(history, ts_dt, mins, event, include_current=False)
            if r.event.get("type") in OUTGOING_TYPES and _key_account(r.event) == acct
        )

    if keyword == "f.out_new_sum_90m":
        acct = _key_account(event)
        if acct is None:
            return None
        total = 0
        for r in _windowed_records(history, ts_dt, 90, event, include_current=False):
            if r.event.get("type") == "TRANSFER" and _key_account(r.event) == acct:
                cp = r.event.get("counterparty")
                if not isinstance(cp, dict) or cp.get("first_seen") is None:
                    amt = r.event.get("amount")
                    if is_strict_int(amt):
                        total += amt
        return total

    if keyword in (
        "f.out_sum_15m",
        "f.out_sum_30m",
        "f.out_sum_30m_inc",
        "f.out_sum_60m",
        "f.out_sum_90m",
    ):
        acct = _key_account(event)
        if acct is None:
            return None
        mins, inc = {
            "f.out_sum_15m": (15, False),
            "f.out_sum_30m": (30, False),
            "f.out_sum_30m_inc": (30, True),
            "f.out_sum_60m": (60, False),
            "f.out_sum_90m": (90, False),
        }[keyword]
        return sum(
            r.event["amount"]
            for r in _windowed_records(history, ts_dt, mins, event, include_current=inc)
            if r.event.get("type") in OUTGOING_TYPES
            and _key_account(r.event) == acct
            and is_strict_int(r.event.get("amount"))
        )

    if keyword == "f.tr_max_60m":
        acct = _key_account(event)
        if acct is None:
            return None
        amts = [
            r.event["amount"]
            for r in _windowed_records(history, ts_dt, 60, event, include_current=False)
            if r.event.get("type") == "TRANSFER"
            and _key_account(r.event) == acct
            and is_strict_int(r.event.get("amount"))
        ]
        return max(amts) if amts else None

    return None


def resolve_fact(
    keyword: str,
    event: dict[str, Any],
    ts_dt: datetime,
    account_balance: int | None,
    confirmed_fraud_payees: set[str],
    history: list[HistoryRecord],
) -> Any:
    """Resolve any keyword (`event.*`, built-in fact, `f.*`, or unknown -> None)."""
    if keyword.startswith("event."):
        return get_event_field(event, keyword)
    if keyword in BUILTIN_FACT_KEYWORDS:
        return compute_builtin_fact(
            keyword, event, ts_dt, account_balance, confirmed_fraud_payees, history
        )
    if keyword in FEATURE_KEYWORDS:
        return compute_feature(keyword, event, ts_dt, history)
    return None
