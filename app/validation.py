"""Strict request validation and AST structures for Night Watch."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

from app.keywords import (
    AGE_BANDS,
    ALL_EVENT_TYPES,
    ENTRY_MODES,
    MONEY_EVENT_TYPES,
    RAILS,
    SEGMENTS,
    VERDICTS,
)

TS_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:[+-]\d{2}:\d{2}|Z)$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


class ValidationError(Exception):
    """Raised when an incoming event fails HTTP 400 validation."""

    def __init__(self, code: str, status_code: int = 400, detail: str = "") -> None:
        self.code = code
        self.status_code = status_code
        self.detail = detail
        super().__init__(f"{status_code} {code}: {detail}")


@dataclass(slots=True)
class CompiledRule:
    id: str
    priority: int
    enabled: bool
    when: dict[str, Any]
    decision: str
    reason: str
    freeze: bool
    stop: bool


@dataclass(slots=True)
class CompiledRuleset:
    version: str
    default_decision: str
    default_reason: str
    rules: list[CompiledRule]


def is_strict_int(val: Any) -> bool:
    return isinstance(val, int) and not isinstance(val, bool)


def parse_timestamp(val: Any, field_name: str) -> datetime:
    if not isinstance(val, str) or not TS_RE.match(val):
        raise ValidationError("INVALID_FIELD", 400, f"Malformed timestamp in {field_name}")
    try:
        return datetime.fromisoformat(val)
    except ValueError as exc:
        raise ValidationError("INVALID_FIELD", 400, f"Invalid calendar timestamp in {field_name}") from exc


def parse_date_str(val: Any, field_name: str) -> date:
    if not isinstance(val, str) or not DATE_RE.match(val):
        raise ValidationError("INVALID_FIELD", 400, f"Malformed date in {field_name}")
    try:
        return date.fromisoformat(val)
    except ValueError as exc:
        raise ValidationError("INVALID_FIELD", 400, f"Invalid calendar date in {field_name}") from exc


def _require_present(obj: dict[str, Any], key: str, prefix: str = "") -> Any:
    full = f"{prefix}.{key}" if prefix else key
    if key not in obj or obj[key] is None:
        raise ValidationError("MISSING_FIELD", 400, f"Missing or null {full}")
    return obj[key]


def _require_str(obj: dict[str, Any], key: str, prefix: str = "", non_empty: bool = False) -> str:
    val = _require_present(obj, key, prefix)
    full = f"{prefix}.{key}" if prefix else key
    if not isinstance(val, str):
        raise ValidationError("INVALID_FIELD", 400, f"{full} must be string")
    if non_empty and not val:
        raise ValidationError("INVALID_FIELD", 400, f"{full} must be non-empty")
    return val


def _require_int(obj: dict[str, Any], key: str, prefix: str = "", min_val: int | None = None) -> int:
    val = _require_present(obj, key, prefix)
    full = f"{prefix}.{key}" if prefix else key
    if not is_strict_int(val):
        raise ValidationError("INVALID_FIELD", 400, f"{full} must be integer")
    if min_val is not None and val < min_val:
        raise ValidationError("INVALID_FIELD", 400, f"{full} must be >= {min_val}")
    return val


def _require_bool(obj: dict[str, Any], key: str, prefix: str = "") -> bool:
    val = _require_present(obj, key, prefix)
    full = f"{prefix}.{key}" if prefix else key
    if not isinstance(val, bool):
        raise ValidationError("INVALID_FIELD", 400, f"{full} must be boolean")
    return val


def _require_dict(obj: dict[str, Any], key: str, prefix: str = "") -> dict[str, Any]:
    val = _require_present(obj, key, prefix)
    full = f"{prefix}.{key}" if prefix else key
    if not isinstance(val, dict):
        raise ValidationError("INVALID_FIELD", 400, f"{full} must be object")
    return val


def _require_enum(obj: dict[str, Any], key: str, allowed: frozenset[str], prefix: str = "") -> str:
    val = _require_str(obj, key, prefix)
    full = f"{prefix}.{key}" if prefix else key
    if val not in allowed:
        raise ValidationError("INVALID_FIELD", 400, f"Invalid enum value {val!r} for {full}")
    return val


def _validate_optional_memo(obj: dict[str, Any]) -> None:
    if "memo" in obj and obj["memo"] is not None:
        if not isinstance(obj["memo"], str):
            raise ValidationError("INVALID_FIELD", 400, "memo must be string or null")


def _validate_customer(obj: dict[str, Any]) -> None:
    cust = _require_dict(obj, "customer")
    _require_str(cust, "id", "customer", non_empty=True)
    _require_enum(cust, "segment", SEGMENTS, "customer")
    _require_enum(cust, "age_band", AGE_BANDS, "customer")
    _require_int(cust, "account_age_days", "customer", min_val=0)
    _require_int(cust, "last_active_days", "customer", min_val=0)
    _require_int(cust, "avg_monthly_out", "customer", min_val=0)
    _require_str(cust, "home_geo", "customer")


def validate_envelope(payload: Any) -> tuple[str, int, str, datetime]:
    """Validate JSON envelope and return (session_id, seq, ev_type, ts_dt)."""
    if not isinstance(payload, dict):
        raise ValidationError("MALFORMED_JSON", 400, "Top-level JSON must be an object")

    session_id = _require_str(payload, "session_id", non_empty=True)
    seq = _require_int(payload, "seq", min_val=1)
    ev_type = _require_present(payload, "type")
    if not isinstance(ev_type, str):
        raise ValidationError("INVALID_FIELD", 400, "type must be string")
    if ev_type not in ALL_EVENT_TYPES:
        raise ValidationError("UNKNOWN_TYPE", 400, f"Unknown event type: {ev_type}")

    ts_raw = _require_present(payload, "ts")
    ts_dt = parse_timestamp(ts_raw, "ts")
    recv_raw = _require_present(payload, "received_at")
    parse_timestamp(recv_raw, "received_at")
    return session_id, seq, ev_type, ts_dt


def validate_event_body(payload: dict[str, Any], ev_type: str, session_accounts: set[str] | None) -> None:
    """Validate event-type-specific fields and account membership."""
    if ev_type == "SESSION_START":
        cfg = _require_dict(payload, "config")
        parse_timestamp(_require_present(cfg, "night_start", "config"), "config.night_start")
        parse_timestamp(_require_present(cfg, "night_end", "config"), "config.night_end")
        _require_int(cfg, "hold_capacity_per_hour", "config", min_val=0)
        _require_int(cfg, "gap_timeout_ms", "config", min_val=0)
        accts = _require_present(cfg, "accounts", "config")
        if not isinstance(accts, list):
            raise ValidationError("INVALID_FIELD", 400, "config.accounts must be array")
        seen_accounts: set[str] = set()
        for i, item in enumerate(accts):
            if not isinstance(item, dict):
                raise ValidationError("INVALID_FIELD", 400, f"config.accounts[{i}] must be object")
            acct_id = _require_str(item, "account_id", f"config.accounts[{i}]", non_empty=True)
            if acct_id in seen_accounts:
                raise ValidationError("INVALID_FIELD", 400, f"Duplicate account_id {acct_id}")
            seen_accounts.add(acct_id)
            _require_str(item, "customer_id", f"config.accounts[{i}]", non_empty=True)
            _require_int(item, "balance", f"config.accounts[{i}]", min_val=0)
        _require_dict(cfg, "rules", "config")
        return

    if ev_type == "RULES_UPDATE":
        _require_dict(payload, "rules")
        return

    if ev_type == "SESSION_END":
        return

    if ev_type == "ANALYST_VERDICT":
        _require_int(payload, "ref_seq", min_val=1)
        _require_enum(payload, "verdict", VERDICTS)
        return

    # All remaining domain events require customer block
    _validate_customer(payload)

    if ev_type == "LOGIN":
        _require_str(payload, "device_id", non_empty=True)
        _require_str(payload, "geo")
        _require_bool(payload, "success")
    elif ev_type == "DEVICE_CHANGE":
        _require_str(payload, "old_device_id", non_empty=True)
        _require_str(payload, "new_device_id", non_empty=True)
    elif ev_type == "SIM_SWAP":
        pass
    elif ev_type == "PASSWORD_RESET":
        _require_str(payload, "device_id", non_empty=True)
        _require_str(payload, "method", non_empty=True)
    elif ev_type == "BENEFICIARY_ADD":
        ben = _require_dict(payload, "beneficiary")
        _require_str(ben, "account_id", "beneficiary", non_empty=True)
        _require_str(ben, "bank", "beneficiary")
        _require_str(ben, "name", "beneficiary")
    elif ev_type in MONEY_EVENT_TYPES:
        account_id = _require_str(payload, "account_id", non_empty=True)
        _require_int(payload, "amount", min_val=1)
        if ev_type == "TRANSFER":
            rail = _require_enum(payload, "rail", RAILS)
            _require_str(payload, "device_id", non_empty=True)
            _require_str(payload, "geo")
            cp = _require_dict(payload, "counterparty")
            cp_acct = _require_str(cp, "account_id", "counterparty", non_empty=True)
            _require_str(cp, "bank", "counterparty")
            _require_str(cp, "name", "counterparty")
            if "first_seen" not in cp:
                raise ValidationError("MISSING_FIELD", 400, "Missing counterparty.first_seen")
            if cp["first_seen"] is not None:
                parse_date_str(cp["first_seen"], "counterparty.first_seen")
            _validate_optional_memo(payload)
            if session_accounts is not None:
                if account_id not in session_accounts:
                    raise ValidationError("UNKNOWN_ACCOUNT", 400, f"Unknown account_id {account_id}")
                if rail == "INTERNAL" and cp_acct not in session_accounts:
                    raise ValidationError("UNKNOWN_ACCOUNT", 400, f"Unknown INTERNAL counterparty {cp_acct}")
            return
        elif ev_type == "MFS_CASHOUT":
            _require_str(payload, "agent_id", non_empty=True)
            _require_str(payload, "geo")
            _validate_optional_memo(payload)
        elif ev_type == "CARD_TXN":
            _require_str(payload, "card_id", non_empty=True)
            merch = _require_dict(payload, "merchant")
            _require_str(merch, "id", "merchant", non_empty=True)
            _require_str(merch, "category", "merchant")
            _require_str(merch, "country", "merchant")
            _require_enum(payload, "entry_mode", ENTRY_MODES)
        elif ev_type == "BILL_PAY":
            _require_str(payload, "biller_category")
        elif ev_type == "SALARY_CREDIT":
            _require_str(payload, "source")
        elif ev_type == "REMITTANCE_IN":
            _require_str(payload, "source_country")

        if session_accounts is not None and account_id not in session_accounts:
            raise ValidationError("UNKNOWN_ACCOUNT", 400, f"Unknown account_id {account_id}")
