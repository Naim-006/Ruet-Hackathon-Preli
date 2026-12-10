"""Facts and features from the Night Watch keyword table (Rule Language section 2)."""
from datetime import datetime, timedelta, date

OUT_TYPES = ("TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY")
MONEY_IN = ("SALARY_CREDIT", "REMITTANCE_IN")
MONEY_OUT = OUT_TYPES
MONEY = MONEY_IN + MONEY_OUT

MISSING = object()  # marker for a missing value


def parse_ts(s):
    return datetime.fromisoformat(s)


def get_path(obj, path):
    """Dotted path lookup. Returns MISSING if absent or null."""
    cur = obj
    for part in path.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return MISSING
        cur = cur[part]
    if cur is None:
        return MISSING
    return cur


# key name -> path inside an event
KEYS = {
    "account": "account_id",
    "customer": "customer.id",
    "card": "card_id",
    "device": "device_id",
    "payee": "counterparty.account_id",
}


def f_fail(e):
    return e.get("success") is False


def f_success(e):
    return e.get("success") is True


def f_amt_ge_10000(e):
    a = e.get("amount")
    return isinstance(a, int) and not isinstance(a, bool) and a >= 10000


def f_amt_le_100(e):
    a = e.get("amount")
    return isinstance(a, int) and not isinstance(a, bool) and a <= 100


def f_new_payee(e):
    return get_path(e, "counterparty.first_seen") is MISSING


def f_bool_true(e):
    return True


# kind, types, key, window(min or None), include_current, filter, field
SPEC = {
    "f.agents_90m": ("distinct", ("MFS_CASHOUT",), "account", 90, True, None, "agent_id"),
    "f.bills_20m": ("count", ("BILL_PAY",), "account", 20, False, None, None),
    "f.card_30m": ("count", ("CARD_TXN",), "card", 30, False, None, None),
    "f.card_cnt_5m": ("count", ("CARD_TXN",), "card", 5, False, None, None),
    "f.card_count_10m": ("count", ("CARD_TXN",), "card", 10, False, None, None),
    "f.card_max_120m": ("max", ("CARD_TXN",), "card", 120, True, None, "amount"),
    "f.card_max_30m": ("max", ("CARD_TXN",), "card", 30, False, None, "amount"),
    "f.card_txn_15m": ("count", ("CARD_TXN",), "card", 15, False, None, None),
    "f.cash_count_60m": ("count", ("MFS_CASHOUT",), "customer", 60, False, None, None),
    "f.cash_max_45m": ("max", ("MFS_CASHOUT",), "account", 45, False, None, "amount"),
    "f.cashouts_10m": ("count", ("MFS_CASHOUT",), "account", 10, False, None, None),
    "f.cp_senders_30m": ("distinct", ("TRANSFER",), "payee", 30, True, None, "account_id"),
    "f.cust_amt_60m": ("sum", ("TRANSFER", "LOGIN"), "customer", 60, False, None, "amount"),
    "f.dev_big_60m": ("count", ("TRANSFER", "MFS_CASHOUT"), "device", 60, False, f_amt_ge_10000, None),
    "f.dev_fail_30m": ("count", ("LOGIN",), "device", 30, False, f_fail, None),
    "f.dev_people_60m": ("distinct", ("LOGIN", "TRANSFER"), "device", 60, False, None, "customer.id"),
    "f.devices_60m": ("distinct", ("LOGIN",), "customer", 60, False, None, "device_id"),
    "f.failed_25m": ("count", ("LOGIN",), "customer", 25, False, f_fail, None),
    "f.last_memo": ("last", ("TRANSFER",), "account", None, False, None, "memo"),
    "f.last_out_memo": ("last", ("TRANSFER", "MFS_CASHOUT"), "account", None, False, None, "memo"),
    "f.last_reset_method": ("last", ("PASSWORD_RESET",), "customer", None, False, None, "method"),
    "f.mins_since_device_change": ("since", ("DEVICE_CHANGE",), "customer", None, False, None, None),
    "f.mins_since_fail": ("since", ("LOGIN",), "customer", None, False, f_fail, None),
    "f.mins_since_login": ("since", ("LOGIN",), "customer", None, False, f_success, None),
    "f.mins_since_out": ("since", OUT_TYPES, "account", None, False, None, None),
    "f.mins_since_reset": ("since", ("PASSWORD_RESET",), "customer", None, False, None, None),
    "f.mins_since_sim_swap": ("since", ("SIM_SWAP",), "customer", None, False, None, None),
    "f.new_device": ("last", ("DEVICE_CHANGE",), "customer", None, False, None, "new_device_id"),
    "f.out_cnt_60m": ("count", OUT_TYPES, "account", 60, False, None, None),
    "f.out_new_sum_90m": ("sum", ("TRANSFER",), "account", 90, False, f_new_payee, "amount"),
    "f.out_sum_30m_inc": ("sum", OUT_TYPES, "account", 30, True, None, "amount"),
    "f.payers_60m": ("distinct", ("TRANSFER",), "payee", 60, False, None, "account_id"),
    "f.senders_15m": ("distinct", ("TRANSFER",), "payee", 15, True, None, "account_id"),
    "f.senders_to_cp_60m": ("distinct", ("TRANSFER",), "payee", 60, True, None, "account_id"),
    "f.small_card_10m": ("count", ("CARD_TXN",), "card", 10, False, f_amt_le_100, None),
    "f.tr_max_60m": ("max", ("TRANSFER",), "account", 60, False, None, "amount"),
}
for n in (20, 30, 45, 60):
    SPEC[f"f.failed_logins_{n}m"] = ("count", ("LOGIN",), "customer", n, False, f_fail, None)
for n in (10, 15, 20, 25, 30):
    SPEC[f"f.out_count_{n}m"] = ("count", OUT_TYPES, "account", n, False, None, None)
for n in (15, 30, 60, 90):
    SPEC[f"f.out_sum_{n}m"] = ("sum", OUT_TYPES, "account", n, False, None, "amount")

BUILTINS = {
    "account.balance", "txn.hour", "txn.geo_is_home", "txn.amount_pct_of_monthly_avg",
    "counterparty.is_new", "counterparty.first_seen_days", "counterparty.confirmed_fraud",
    "counterparty.mins_since_beneficiary_add",
}

KNOWN_FACTS = set(SPEC) | BUILTINS


def _typed(v):
    # values of different types differ (True vs 1)
    return (type(v).__name__, v)


def compute_feature(name, ev, history):
    kind, types, key, window, inc, flt, field = SPEC[name]
    kpath = KEYS[key]
    kval = get_path(ev, kpath)
    if kval is MISSING:
        return MISSING
    t = parse_ts(ev["ts"])
    lo = t - timedelta(minutes=window) if window is not None else None

    def qualifies(e):
        if e.get("type") not in types:
            return False
        kv = get_path(e, kpath)
        if kv is MISSING or _typed(kv) != _typed(kval):
            return False
        if flt is not None and not flt(e):
            return False
        if window is not None:
            et = parse_ts(e["ts"])
            if et < lo or et > t:
                return False
        return True

    pool = [e for e in history if qualifies(e)]
    if inc and qualifies(ev):
        pool.append(ev)

    if kind == "count":
        return len(pool)
    if kind == "distinct":
        s = set()
        for e in pool:
            v = get_path(e, field)
            if v is not MISSING:
                s.add(_typed(v))
        return len(s)
    if kind == "sum":
        tot = 0
        for e in pool:
            v = get_path(e, field)
            if isinstance(v, int) and not isinstance(v, bool):
                tot += v
        return tot
    if kind == "max":
        vals = [get_path(e, field) for e in pool]
        vals = [v for v in vals if isinstance(v, int) and not isinstance(v, bool)]
        return max(vals) if vals else MISSING
    if kind == "last":
        if not pool:
            return MISSING
        return get_path(pool[-1], field)
    if kind == "since":
        if not pool:
            return MISSING
        dt = t - parse_ts(pool[-1]["ts"])
        return int(dt.total_seconds() // 60)
    return MISSING


def compute_builtin(name, ev, ctx):
    """ctx: dict with available_before, fraud_payees, history."""
    typ = ev.get("type")
    out = typ in MONEY_OUT
    if name == "account.balance":
        return ctx["available_before"] if out else MISSING
    if name == "txn.hour":
        return parse_ts(ev["ts"]).hour if out else MISSING
    if name == "txn.geo_is_home":
        if not out:
            return MISSING
        g = get_path(ev, "geo")
        h = get_path(ev, "customer.home_geo")
        if g is MISSING:
            return MISSING
        return g == h
    if name == "txn.amount_pct_of_monthly_avg":
        if not out:
            return MISSING
        avg = get_path(ev, "customer.avg_monthly_out")
        avg = avg if isinstance(avg, int) and not isinstance(avg, bool) else 0
        return (ev["amount"] * 100) // max(1, avg)
    if typ != "TRANSFER":
        return MISSING
    cp = ev.get("counterparty") or {}
    if name == "counterparty.is_new":
        return cp.get("first_seen") is None
    if name == "counterparty.first_seen_days":
        fs = cp.get("first_seen")
        if fs is None:
            return MISSING
        d0 = date.fromisoformat(fs)
        d1 = parse_ts(ev["ts"]).date()  # ts is already +06:00 (Dhaka)
        return (d1 - d0).days
    if name == "counterparty.confirmed_fraud":
        return cp.get("account_id") in ctx["fraud_payees"]
    if name == "counterparty.mins_since_beneficiary_add":
        cid = get_path(ev, "customer.id")
        acc = cp.get("account_id")
        last = None
        for e in ctx["history"]:
            if (e.get("type") == "BENEFICIARY_ADD" and get_path(e, "customer.id") == cid
                    and get_path(e, "beneficiary.account_id") == acc):
                last = e
        if last is None:
            return MISSING
        return int((parse_ts(ev["ts"]) - parse_ts(last["ts"])).total_seconds() // 60)
    return MISSING


def fact_value(name, ev, ctx):
    if name.startswith("event."):
        return get_path(ev, name[len("event."):])
    if name in SPEC:
        return compute_feature(name, ev, ctx["history"])
    if name in BUILTINS:
        return compute_builtin(name, ev, ctx)
    return MISSING  # not in keyword table
