"""Deterministic English-to-Rule-AST compiler for Night Watch."""

from __future__ import annotations

import re
from typing import Any

from app import llm_fallback
from app.keywords import AGE_BANDS, ALL_EVENT_TYPES, ENTRY_MODES, OPERATORS, RAILS, SEGMENTS, VERDICTS
from app.validation import CompiledRule, CompiledRuleset


class CompilationError(Exception):
    """Raised when a ruleset cannot be compiled (HTTP 422 COMPILATION_FAILED)."""


_RULE_CACHE: dict[str, dict[str, Any]] = {}

_EVENT_TYPE_PHRASES: list[tuple[str, str]] = [
    ("incoming remittance", "REMITTANCE_IN"),
    ("remittance", "REMITTANCE_IN"),
    ("salary credit", "SALARY_CREDIT"),
    ("mfs cash-out", "MFS_CASHOUT"),
    ("mfs cashout", "MFS_CASHOUT"),
    ("cash-out", "MFS_CASHOUT"),
    ("cashout", "MFS_CASHOUT"),
    ("card payment", "CARD_TXN"),
    ("bill payment", "BILL_PAY"),
    ("beneficiary add", "BENEFICIARY_ADD"),
    ("password reset", "PASSWORD_RESET"),
    ("device change", "DEVICE_CHANGE"),
    ("sim swap", "SIM_SWAP"),
    ("analyst verdict", "ANALYST_VERDICT"),
    ("transfer", "TRANSFER"),
    ("login", "LOGIN"),
    ("log in", "LOGIN"),
]

_REASON_PHRASES: list[tuple[str, str]] = [
    ("account takeover", "ACCOUNT_TAKEOVER"),
    ("mule activity", "MULE_ACTIVITY"),
    ("social engineering scam", "SOCIAL_ENGINEERING_SCAM"),
    ("card testing", "CARD_TESTING"),
    ("dormant reactivation", "DORMANT_REACTIVATION"),
    ("no fraud reason", "NONE"),
]

_ENUM_WORD_MAP: dict[str, str] = {
    "npsb": "NPSB",
    "beftn": "BEFTN",
    "rtgs": "RTGS",
    "internal": "INTERNAL",
    "student": "STUDENT",
    "students": "STUDENT",
    "salaried": "SALARIED",
    "business": "BUSINESS",
    "elderly": "ELDERLY",
    "expat family": "EXPAT_FAMILY",
    "expat_family": "EXPAT_FAMILY",
    "general": "GENERAL",
    "online": "ONLINE",
    "pos": "POS",
    "point of sale": "POS",
    "fraud": "FRAUD",
    "legit": "LEGIT",
    "18-25": "18-25",
    "26-35": "26-35",
    "36-45": "36-45",
    "46-59": "46-59",
    "60+": "60+",
}


def _mask_quotes(text: str) -> tuple[str, list[str]]:
    """Replace double-quoted strings with placeholders __Q0__, __Q1__, ... preserving exact contents."""
    quotes: list[str] = []

    def repl(m: re.Match[str]) -> str:
        raw = m.group(1)
        raw = raw.replace('\\"', '"').replace("\\\\", "\\")
        idx = len(quotes)
        quotes.append(raw)
        return f"__Q{idx}__"

    masked = re.sub(r'"((?:[^"\\]|\\.)*)"', repl, text)
    return masked, quotes


def _restore_quotes(s: str, quotes: list[str]) -> str:
    for idx, q in enumerate(quotes):
        escaped = q.replace("\\", "\\\\").replace('"', '\\"')
        s = s.replace(f"__Q{idx}__", f'"{escaped}"')
    return s


def _unmask_quote(token: str, quotes: list[str]) -> str | None:
    m = re.fullmatch(r"__Q(\d+)__", token.strip())
    if m:
        return quotes[int(m.group(1))]
    return None


def _extract_outcome_and_condition(text: str) -> tuple[str, str, str, bool, bool]:
    """Extract (cond_text, decision, reason, freeze, stop) from full rule text."""
    masked, quotes = _mask_quotes(text.strip())
    work = masked.strip()
    if work.endswith("."):
        work = work[:-1].strip()

    # 1. Extract stop flag
    stop: bool | None = None
    stop_patterns_true = [
        r"(?:[.,;]?\s*(?:and\s+)?(?:once\s+that\s+matches,\s*)?don['’]?t\s+check\s+any\s+further\s+rules)",
        r"(?:[.,;]?\s*(?:and\s+)?(?:once\s+that\s+matches,\s*)?do\s+not\s+check\s+any\s+further\s+rules)",
    ]
    stop_patterns_false = [
        r"(?:[.,;]?\s*(?:and\s+)?(?:once\s+that\s+matches,\s*)?keep\s+checking\s+the\s+rest)",
    ]
    for pat in stop_patterns_true:
        m = re.search(pat, work, flags=re.IGNORECASE)
        if m:
            stop = True
            work = (work[:m.start()] + " " + work[m.end():]).strip()
            break
    if stop is None:
        for pat in stop_patterns_false:
            m = re.search(pat, work, flags=re.IGNORECASE)
            if m:
                stop = False
                work = (work[:m.start()] + " " + work[m.end():]).strip()
                break
    if stop is None:
        raise CompilationError("Missing stop clause")

    work = re.sub(r"[.,;\s]+$", "", work).strip()

    # 2. Extract freeze flag
    freeze = False
    m_frz = re.search(r",?\s*(?:and\s+)?freeze\s+the\s+account\b", work, flags=re.IGNORECASE)
    if m_frz:
        freeze = True
        work = (work[:m_frz.start()] + " " + work[m_frz.end():]).strip()

    # 3. Extract decision and reason from the outcome phrase
    outcome_re = re.compile(
        r"\b(?P<dec>approve|hold|decline)\s+it(?:\s+for\s+the\s+analysts)?\s+"
        r"(?P<rsn>as\s+(?:an?\s+)?(?:account\s+takeover|mule\s+activity|social\s+engineering\s+scam|card\s+testing|dormant\s+reactivation)|with\s+no\s+fraud\s+reason)",
        flags=re.IGNORECASE,
    )
    m_out = outcome_re.search(work)
    if not m_out:
        raise CompilationError("Could not parse outcome (decision + reason)")

    dec_raw = m_out.group("dec").upper()
    rsn_raw = m_out.group("rsn").lower()
    reason = "NONE"
    for phrase, code in _REASON_PHRASES:
        if phrase in rsn_raw:
            reason = code
            break

    before = work[:m_out.start()].strip()
    after = work[m_out.end():].strip()

    if before and not after:
        cond_masked = before
    elif after and not before:
        cond_masked = after
    elif len(before) >= len(after):
        cond_masked = before
    else:
        cond_masked = after

    cond_masked = re.sub(r"^(?:if|when)\s+", "", cond_masked, flags=re.IGNORECASE).strip()
    cond_masked = re.sub(r"[,;\s]+then$", "", cond_masked, flags=re.IGNORECASE).strip()
    cond_masked = re.sub(r"^[,;\s]+|[,;\s]+$", "", cond_masked).strip()

    cond_text = _restore_quotes(cond_masked, quotes)
    return cond_text, dec_raw, reason, freeze if dec_raw == "DECLINE" else False, stop


def _is_list_item_prefix(tail: str) -> bool:
    """Return True if tail starts with a plausible list element rather than a new condition clause."""
    tl = tail.lstrip()
    if re.match(r"^(?:__Q\d+__|the\s+number\s+-?\d+|the\s+string\s+__Q\d+__|-?\d+|true\b|false\b|null\b)", tl, flags=re.IGNORECASE):
        return True
    tlow = tl.lower()
    enum_prefixes = (
        "npsb", "beftn", "rtgs", "internal", "online", "pos", "point of sale",
        "fraud", "legit", "student", "salaried", "business", "elderly",
        "expat family", "general", "18-25", "26-35", "36-45", "46-59", "60+",
        "login", "device change", "sim swap", "password reset", "beneficiary add",
        "transfer", "mfs cash-out", "card payment", "bill payment", "salary credit",
        "incoming remittance", "analyst verdict",
    )
    for ep in enum_prefixes:
        if tlow.startswith(ep):
            after = tlow[len(ep):]
            if not after or after[0] in (",", " ", ".", ";"):
                # Make sure it's not "transfer is ..." / "login worked..."
                if not re.match(r"^\s+(?:is|was|equals|worked|succeeded|has|had|in|made)\b", after):
                    return True
    return False


def _split_respecting_groups(text: str, mode: str) -> list[str]:
    """Split on top-level 'and', 'or', or 'comma' while respecting quotes, parens, groups, and value lists."""
    masked, quotes = _mask_quotes(text)
    parts: list[str] = []
    depth = 0
    either_depth = 0
    both_depth = 0
    in_list_context = False
    last = 0
    i = 0

    if mode == "and":
        sep_re = re.compile(r",?\s+\band\b\s+", flags=re.IGNORECASE)
    elif mode == "or":
        sep_re = re.compile(r",?\s+\bor\b\s+", flags=re.IGNORECASE)
    elif mode == "comma_and":
        sep_re = re.compile(r",\s*(?:and\s+)?|\s+\band\b\s+", flags=re.IGNORECASE)
    else:  # comma_or
        sep_re = re.compile(r",\s*(?:or\s+)?|\s+\bor\b\s+", flags=re.IGNORECASE)

    while i < len(masked):
        ch = masked[i]
        if ch == "(":
            depth += 1
            i += 1
            continue
        if ch == ")":
            depth = max(0, depth - 1)
            i += 1
            continue

        if depth == 0:
            m_e = re.match(r"\beither\b", masked[i:], flags=re.IGNORECASE)
            if m_e and (i == 0 or not masked[i - 1].isalnum()):
                either_depth += 1
                i += m_e.end()
                continue
            m_b = re.match(r"\bboth\b", masked[i:], flags=re.IGNORECASE)
            if m_b and (i == 0 or not masked[i - 1].isalnum()):
                both_depth += 1
                i += m_b.end()
                continue

            m_list_start = re.match(
                r"\b(?:is\s+(?:one|none)\s+of(?:\s+these)?|contains\s+any\s+of\s+(?:these|the\s+following)\s*,?\s*ignoring\s+case)\s*:?",
                masked[i:],
                flags=re.IGNORECASE,
            )
            if m_list_start:
                in_list_context = True
                i += m_list_start.end()
                continue

            if mode in ("and", "comma_and") and either_depth > 0:
                m_or = re.match(r",?\s+\bor\b\s+", masked[i:], flags=re.IGNORECASE)
                if m_or:
                    either_depth = max(0, either_depth - 1)
                    i += m_or.end()
                    continue

            if mode in ("or", "comma_or") and both_depth > 0:
                m_and = re.match(r",?\s+\band\b\s+", masked[i:], flags=re.IGNORECASE)
                if m_and:
                    both_depth = max(0, both_depth - 1)
                    i += m_and.end()
                    continue

            if in_list_context:
                m_list_end = re.match(r"(?:,\s*(?:and|or)\s+|\s+(?:and|or)\s+)", masked[i:], flags=re.IGNORECASE)
                if m_list_end and not _is_list_item_prefix(masked[i + m_list_end.end():]):
                    in_list_context = False
                else:
                    i += 1
                    continue

            if either_depth == 0 and both_depth == 0 and not in_list_context:
                m_sep = sep_re.match(masked, i)
                if m_sep:
                    tail = masked[m_sep.end():].lstrip().lower()
                    head = masked[last:i].rstrip().lower()
                    if mode in ("or", "comma_or") and (
                        tail.startswith("more")
                        or tail.startswith("less")
                        or tail.startswith("null")
                        or head.endswith("missing")
                        or (
                            re.search(r"\b(?:earlier|latest|recent|transfer|transfers|login|logins|city)\b\s*$", head)
                            and re.match(
                                r"^(?:logins?|transfers?|mfs\s+cash-?outs?|cash-?outs?|card\s+payments?|bill\s+payments?|districts?)\b",
                                tail,
                            )
                        )
                    ):
                        i += 1
                        continue
                    parts.append(masked[last:i].strip())
                    i = m_sep.end()
                    last = i
                    continue
        i += 1

    parts.append(masked[last:].strip())
    return [_restore_quotes(p, quotes) for p in parts if p]


def _strip_outer_fillers(s: str) -> str:
    s = s.strip().rstrip(",;.").strip()
    s = re.sub(r"^(?:that\s+|and\s+|or\s+)+", "", s, flags=re.IGNORECASE).strip()
    return s


def _parse_value_token(raw: str, quotes: list[str], expected_hint: str | None = None) -> Any:
    """Parse a single typed value token following Section 1.7 conventions."""
    s = raw.strip().rstrip(".").strip()
    m_num_type = re.fullmatch(r"the\s+number\s+(-?\d+)", s, flags=re.IGNORECASE)
    if m_num_type:
        return int(m_num_type.group(1))
    m_str_type = re.fullmatch(r"the\s+string\s+(__Q\d+__)", s, flags=re.IGNORECASE)
    if m_str_type:
        return _unmask_quote(m_str_type.group(1), quotes)

    q = _unmask_quote(s, quotes)
    if q is not None:
        return q

    sl = s.lower()
    if sl == "true":
        return True
    if sl == "false":
        return False
    if sl == "null":
        return None

    m_int = re.fullmatch(r"(-?\d+)(?:\s+(?:taka|minutes?|days?|times?))?", sl)
    if m_int:
        return int(m_int.group(1))

    if sl in _ENUM_WORD_MAP:
        return _ENUM_WORD_MAP[sl]
    for phrase, code in _EVENT_TYPE_PHRASES:
        if sl == phrase or sl == f"a {phrase}" or sl == f"an {phrase}":
            return code
    if sl in ("elderly customers", "elderly customer"):
        return "ELDERLY"
    if sl in ("student customers", "students", "student"):
        return "STUDENT"
    if sl in ("salaried customers", "salaried"):
        return "SALARIED"
    if sl in ("business customers", "business"):
        return "BUSINESS"
    if sl in ("expat family customers", "expat families", "expat family"):
        return "EXPAT_FAMILY"
    if sl in ("general customers", "general"):
        return "GENERAL"
    if sl == "aged 60 or more":
        return "60+"
    for band in ("18-25", "26-35", "36-45", "46-59"):
        if band in sl or band.replace("-", " to ") in sl:
            return band

    m_digits = re.search(r"(-?\d+)", s)
    if m_digits and expected_hint == "int":
        return int(m_digits.group(1))
    return s


def _parse_value_list(raw: str, quotes: list[str]) -> list[Any]:
    """Parse a comma / 'or' / 'and' separated list of values."""
    s = raw.strip().rstrip(".").strip()
    if re.search(r"empty\s+list\s+of\s+values", s, flags=re.IGNORECASE):
        return []
    tokens = [t.strip() for t in re.split(r"\s*,\s*|\s+(?:or|and)\s+", s) if t.strip()]
    return [_parse_value_token(t, quotes) for t in tokens]


def _extract_window_minutes(s: str) -> int | None:
    m = re.search(r"\b(\d+)\s+minutes?\b", s, flags=re.IGNORECASE)
    return int(m.group(1)) if m else None


def _identify_fact(subject: str) -> str:
    """Map an English fact phrase (Section 1.7 & Section 2) to its exact keyword."""
    sl = subject.lower().strip()
    mins = _extract_window_minutes(sl)

    # 1. "Minutes since ..." features
    if "sim" in sl and ("swap" in sl or "swapped" in sl or "replaced" in sl):
        return "f.mins_since_sim_swap"
    if ("device change" in sl or ("moved" in sl and "old device" in sl) or ("changed" in sl and "device" in sl)) and ("minutes" in sl or "ago" in sl or "since" in sl) and "new device" not in sl and "device after" not in sl:
        return "f.mins_since_device_change"
    if "password" in sl and "reset" in sl and ("minutes" in sl or "ago" in sl or "since" in sl) and "method" not in sl:
        return "f.mins_since_reset"
    if "beneficiary" in sl and ("minutes" in sl or "ago" in sl or "since" in sl or "added" in sl):
        return "counterparty.mins_since_beneficiary_add"
    if ("failed" in sl or "unsuccessful" in sl) and ("login" in sl or "log in" in sl) and (
        "since" in sl or "latest" in sl or "last" in sl or "most recent" in sl or "ago" in sl
    ) and ("times" not in sl and "number of" not in sl and not re.search(r"\bcount\b", sl) and "device" not in sl):
        return "f.mins_since_fail"
    if ("succeeded" in sl or "successful" in sl or "worked" in sl) and ("login" in sl or "log in" in sl) and (
        "since" in sl or "latest" in sl or "last" in sl or "most recent" in sl or "ago" in sl
    ):
        return "f.mins_since_login"
    if ("since" in sl or "latest" in sl or "last" in sl or "most recent" in sl or "ago" in sl) and ("outgoing payment" in sl or ("mfs cash-out" in sl and "bill payment" in sl)) and ("sum" not in sl and "total" not in sl and "number of" not in sl and not re.search(r"\bcount\b", sl)):
        return "f.mins_since_out"

    # 2. Latest earlier fields
    if ("latest" in sl or "last" in sl or "most recent" in sl) and "memo" in sl:
        if "mfs" in sl or "cash-out" in sl or "cashout" in sl or "outgoing" in sl:
            return "f.last_out_memo"
        return "f.last_memo"
    if ("latest" in sl or "last" in sl or "most recent" in sl) and "password" in sl and "reset" in sl and "method" in sl:
        return "f.last_reset_method"
    if ("latest" in sl or "last" in sl or "most recent" in sl) and ("new device" in sl or "device after" in sl) and "device change" in sl:
        return "f.new_device"

    # 3. Windowed features
    if mins is not None:
        if "failed" in sl or "failed to log in" in sl or "unsuccessful login" in sl:
            if "same device" in sl or "this device" in sl or "from the device" in sl or "of the device" in sl:
                return "f.dev_fail_30m" if mins == 30 else f"unknown.dev_fail_{mins}m"
            if mins == 25:
                return "f.failed_25m"
            if mins in (20, 30, 45, 60):
                return f"f.failed_logins_{mins}m"
            return f"unknown.failed_logins_{mins}m"

        if "agent" in sl and ("different" in sl or "distinct" in sl or "unique" in sl):
            return "f.agents_90m" if mins == 90 else f"unknown.agents_{mins}m"

        if ("different customers" in sl or "different people" in sl or "distinct customers" in sl or "same device" in sl) and "device" in sl and ("customer" in sl or "people" in sl):
            return "f.dev_people_60m" if mins == 60 else f"unknown.dev_people_{mins}m"

        if ("different devices" in sl or "distinct devices" in sl or "different values of event.device_id" in sl or "same customer" in sl) and "device" in sl and "customer" in sl:
            return "f.devices_60m" if mins == 60 else f"unknown.devices_{mins}m"

        if "device" in sl and "10000" in sl:
            return "f.dev_big_60m" if mins == 60 else f"unknown.dev_big_{mins}m"

        if "customer" in sl and ("transfer" in sl and "login" in sl) and ("sum" in sl or "total" in sl):
            return "f.cust_amt_60m" if mins == 60 else f"unknown.cust_amt_{mins}m"

        if ("never paid" in sl or "new payee" in sl or "first seen" in sl or "first-seen" in sl) and ("sum" in sl or "total" in sl) and "transfer" in sl:
            return "f.out_new_sum_90m" if mins == 90 else f"unknown.out_new_sum_{mins}m"

        if ("payee" in sl or "beneficiary" in sl or "counterparty" in sl) and (
            "different" in sl or "distinct" in sl or "unique" in sl or "sender" in sl or "payer" in sl
        ) and ("transfer" in sl or "sent" in sl or "paid" in sl or "sender" in sl or "payer" in sl):
            no_cur = any(k in sl for k in ("does not count", "doesn't count", "not counting"))
            inc = (not no_cur) and any(k in sl for k in ("including this", "also counts", "this transfer", "including the current", "current event also counts"))
            if mins == 30:
                return "f.cp_senders_30m"
            if mins == 15:
                return "f.senders_15m"
            if mins == 60:
                return "f.senders_to_cp_60m" if inc else "f.payers_60m"
            return f"unknown.cp_senders_{mins}m"

        # Outgoing sums and counts (4 kinds) MUST be checked before single-type card/bill/mfs
        # because outgoing payments always mention "(transfers, MFS cash-outs, card payments or bill payments)"
        if ("sum" in sl or "total" in sl) and ("outgoing" in sl or ("transfer" in sl and "bill payment" in sl)):
            if mins == 30:
                no_cur = any(k in sl for k in ("does not count", "doesn't count", "not counting"))
                inc = (not no_cur) and any(k in sl for k in ("including this", "also counts", "including the current", "current event also counts"))
                return "f.out_sum_30m_inc" if inc else "f.out_sum_30m"
            if mins in (15, 60, 90):
                return f"f.out_sum_{mins}m"
            return f"unknown.out_sum_{mins}m"

        if "outgoing" in sl or ("transfer" in sl and "bill payment" in sl):
            if mins in (10, 15, 20, 25, 30):
                return f"f.out_count_{mins}m"
            if mins == 60:
                return "f.out_cnt_60m"
            return f"unknown.out_count_{mins}m"

        if "card" in sl and ("100" in sl or "small" in sl):
            return "f.small_card_10m" if mins == 10 else f"unknown.small_card_{mins}m"

        if "card" in sl and ("largest" in sl or "maximum" in sl or "max" in sl):
            if mins == 120:
                return "f.card_max_120m"
            if mins == 30:
                return "f.card_max_30m"
            return f"unknown.card_max_{mins}m"

        if "card" in sl and ("number of" in sl or "times" in sl or "card payment" in sl):
            return {
                5: "f.card_cnt_5m",
                10: "f.card_count_10m",
                15: "f.card_txn_15m",
                30: "f.card_30m",
            }.get(mins, f"unknown.card_cnt_{mins}m")

        if "bill payment" in sl:
            return "f.bills_20m" if mins == 20 else f"unknown.bills_{mins}m"

        if ("mfs" in sl or "cash-out" in sl or "cashout" in sl) and ("largest" in sl or "max" in sl):
            return "f.cash_max_45m" if mins == 45 else f"unknown.cash_max_{mins}m"

        if ("mfs" in sl or "cash-out" in sl or "cashout" in sl) and "transfer" not in sl:
            if mins == 60:
                return "f.cash_count_60m"
            if mins == 10:
                return "f.cashouts_10m"
            return f"unknown.cash_count_{mins}m"

        if "transfer" in sl and ("largest" in sl or "max" in sl) and "card" not in sl:
            return "f.tr_max_60m" if mins == 60 else f"unknown.tr_max_{mins}m"

    # 4. Built-in facts
    if "available balance" in sl or "could still spend" in sl or ("account" in sl and "balance" in sl):
        return "account.balance"
    if "hour" in sl and ("dhaka" in sl or "clock" in sl or "happened" in sl or "event" in sl):
        return "txn.hour"
    if ("percentage" in sl or "percent" in sl or "% of" in sl) and ("monthly" in sl or "average" in sl):
        return "txn.amount_pct_of_monthly_avg"
    if "confirmed" in sl and ("fraud" in sl or "fraudster" in sl):
        return "counterparty.confirmed_fraud"
    if "never paid" in sl or "payee is new" in sl or "new payee" in sl:
        return "counterparty.is_new"
    if "days ago" in sl and "first paid" in sl:
        return "counterparty.first_seen_days"
    if ("home city" in sl or "home geo" in sl or "usual city" in sl) and (
        "matches" in sl or "whether" in sl or "from their home" in sl or "in the customer's home" in sl
    ):
        return "txn.geo_is_home"

    # 5. Direct event.* fields
    if "event type" in sl or "type of event" in sl or sl in ("this event", "the event", "event"):
        return "event.type"
    if "average monthly outgoing" in sl or "avg monthly" in sl:
        return "event.customer.avg_monthly_out"
    if "account age" in sl or "days since the account was opened" in sl or "account was opened" in sl:
        return "event.customer.account_age_days"
    if "last active" in sl or ("days since" in sl and "active" in sl):
        return "event.customer.last_active_days"
    if "age band" in sl or "customer's age" in sl:
        return "event.customer.age_band"
    if "segment" in sl or "customer's segment" in sl:
        return "event.customer.segment"
    if "home geo" in sl or "usual city or district" in sl or "customer's home" in sl:
        return "event.customer.home_geo"
    if "customer id" in sl or "customer's id" in sl:
        return "event.customer.id"
    if ("beneficiary" in sl or "saved payee" in sl or "saved as a payee" in sl) and "bank" in sl:
        return "event.beneficiary.bank"
    if ("beneficiary" in sl or "saved payee" in sl or "saved as a payee" in sl) and "name" in sl:
        return "event.beneficiary.name"
    if "beneficiary" in sl or "saved payee" in sl or "saved as a payee" in sl:
        return "event.beneficiary.account_id"
    if "payee's account" in sl or "payee account" in sl or "counterparty account" in sl:
        return "event.counterparty.account_id"
    if "payee's bank" in sl or "payee bank" in sl or "counterparty bank" in sl:
        return "event.counterparty.bank"
    if "payee's name" in sl or "payee name" in sl or "counterparty name" in sl:
        return "event.counterparty.name"
    if "first paid this payee" in sl or "first seen" in sl:
        return "event.counterparty.first_seen"
    if ("merchant" in sl and "category" in sl) or "what the merchant sells" in sl:
        return "event.merchant.category"
    if "merchant" in sl and "country" in sl:
        return "event.merchant.country"
    if "merchant" in sl:
        return "event.merchant.id"
    if "entry mode" in sl or "how the card was used" in sl:
        return "event.entry_mode"
    if "card id" in sl or "card used" in sl:
        return "event.card_id"
    if "biller" in sl or "kind of bill" in sl:
        return "event.biller_category"
    if "source country" in sl or "where the remittance came from" in sl or "remittance country" in sl:
        return "event.source_country"
    if "who paid the salary" in sl or "salary source" in sl:
        return "event.source"
    if "agent" in sl:
        return "event.agent_id"
    if "rail" in sl:
        return "event.rail"
    if "memo" in sl:
        return "event.memo"
    if "old device" in sl or "device before" in sl:
        return "event.old_device_id"
    if "new device" in sl or "device after" in sl:
        return "event.new_device_id"
    if "device" in sl:
        return "event.device_id"
    if "password" in sl and ("method" in sl or "how" in sl):
        return "event.method"
    if "login" in sl and ("worked" in sl or "succeeded" in sl or "success" in sl):
        return "event.success"
    if "ref_seq" in sl or "referenced seq" in sl or "earlier event the verdict is about" in sl or ("seq" in sl and "earlier event" in sl):
        return "event.ref_seq"
    if "verdict" in sl:
        return "event.verdict"
    if "where this event was made" in sl or "event geo" in sl or "city" in sl or "district" in sl or "location" in sl:
        return "event.geo"
    if "own account" in sl or "account id" in sl:
        return "event.account_id"
    if "amount" in sl:
        return "event.amount"

    slug = re.sub(r"[^a-z0-9]+", "_", sl).strip("_")[:40] or "unknown"
    return f"unknown.{slug}"


def _parse_leaf(clause: str) -> dict[str, Any]:
    """Parse a single atomic English condition into a leaf AST dict."""
    masked, quotes = _mask_quotes(clause.strip())
    sl = masked.lower().strip()

    if re.match(r"^(?:it(?:'s|\s+is)|this(?:\s+event)?\s+is)\s+(?:an?\s+)?", sl):
        for phrase, code in _EVENT_TYPE_PHRASES:
            if re.fullmatch(rf"(?:it(?:'s|\s+is)|this(?:\s+event)?\s+is)\s+(?:an?\s+)?{re.escape(phrase)}", sl):
                return {"fact": "event.type", "op": "eq", "value": code}
        if "transfer to a payee" in sl and "never paid" in sl:
            return {"fact": "counterparty.is_new", "op": "eq", "value": True}

    if re.fullmatch(r"(?:the\s+)?(?:customer|they)\s+(?:is\s+)?(?:in\s+)?(?:the\s+)?elderly(?:\s+segment|\s+customers?)?", sl) or sl in ("it is an elderly customer", "the customer is an elderly customer"):
        return {"fact": "event.customer.segment", "op": "eq", "value": "ELDERLY"}
    if re.fullmatch(r"(?:the\s+)?(?:customer|they)\s+(?:is\s+)?aged\s+60\s+or\s+more", sl):
        return {"fact": "event.customer.age_band", "op": "eq", "value": "60+"}
    if re.search(r"\bconfirmed\s+(?:this\s+payee\s+)?as\s+a\s+fraudster\b|\bconfirmed\s+fraudster\b", sl) and "not" not in sl:
        return {"fact": "counterparty.confirmed_fraud", "op": "eq", "value": True}
    if re.fullmatch(r"(?:the\s+)?(?:event|transaction|transfer)\s+(?:was\s+)?sent\s+(?:by|over|via)\s+(npsb|beftn|rtgs|internal)", sl):
        m_r = re.search(r"(npsb|beftn|rtgs|internal)$", sl)
        return {"fact": "event.rail", "op": "eq", "value": m_r.group(1).upper()}
    if re.fullmatch(r"(?:the\s+)?(?:card\s+payment|card)\s+(?:was\s+)?(?:made\s+)?online", sl):
        return {"fact": "event.entry_mode", "op": "eq", "value": "ONLINE"}
    if re.fullmatch(r"(?:the\s+)?(?:card\s+payment|card)\s+(?:was\s+)?(?:at\s+a\s+)?(?:pos|point\s+of\s+sale)", sl):
        return {"fact": "event.entry_mode", "op": "eq", "value": "POS"}
    if re.search(r"(?:never\s+paid\s+(?:this\s+payee|them)\s+before|payee\s+(?:is\s+)?(?:one\s+)?(?:they|the\s+customer)\s+(?:have|has)\s+never\s+paid\s+before)", sl) and "equal" not in sl and "missing" not in sl and "sum" not in sl and "total" not in sl:
        return {"fact": "counterparty.is_new", "op": "eq", "value": True}
    if re.search(r"(?:customer's\s+(?:home|usual)\s+(?:city|geo)|home\s+city)", sl) and re.search(r"\b(?:from|in|matches|at)\b", sl) and "equal" not in sl and "missing" not in sl and "one of" not in sl and "none of" not in sl:
        return {"fact": "txn.geo_is_home", "op": "eq", "value": True}

    # 1. is_missing
    m_miss = re.match(r"^(.+?)\s+(?:is\s+missing\s+or\s+null|is\s+missing)$", masked, flags=re.IGNORECASE)
    if m_miss:
        fact = _identify_fact(m_miss.group(1))
        return {"fact": fact, "op": "is_missing", "value": None}

    # 2. contains_any
    m_ca = re.match(
        r"^(.+?)\s+contains\s+any\s+of\s+(?:these|the\s+following),?\s+ignoring\s+case\s*:?\s*(.+)$",
        masked,
        flags=re.IGNORECASE,
    )
    if m_ca:
        fact = _identify_fact(m_ca.group(1))
        vals = _parse_value_list(m_ca.group(2), quotes)
        return {"fact": fact, "op": "contains_any", "value": [str(v) for v in vals]}

    # 3. in / not_in
    m_in = re.match(r"^(.+?)\s+(?:is\s+)?(not\s+in|none\s+of(?:\s+these)?|one\s+of(?:\s+these)?)\s*:?\s*(.+)$", masked, flags=re.IGNORECASE)
    if m_in:
        fact = _identify_fact(m_in.group(1))
        op = "not_in" if "none" in m_in.group(2).lower() or "not" in m_in.group(2).lower() else "in"
        vals = _parse_value_list(m_in.group(3), quotes)
        return {"fact": fact, "op": op, "value": vals}

    # 4. neq
    m_neq = re.match(r"^(.+?)\s+(?:is\s+not\s+equal\s+to|does\s+not\s+equal|is\s+something\s+other\s+than)\s+(.+)$", masked, flags=re.IGNORECASE)
    if m_neq:
        fact = _identify_fact(m_neq.group(1))
        val = _parse_value_token(m_neq.group(2), quotes)
        return {"fact": fact, "op": "neq", "value": val}

    # 5. Boundaries (minutes ago, days ago, leading minutes passed, inline, trailing)
    m_passed = re.match(
        r"^(?:(at\s+least|no\s+more\s+than|at\s+most|more\s+than|less\s+than)\s+)?(-?\d+)\s+minutes?\s*(?:(or\s+more|or\s+less)\s+)?(?:have\s+passed|passed)\s+since\s+(.+)$",
        masked,
        flags=re.IGNORECASE,
    )
    if m_passed:
        qual_pre = (m_passed.group(1) or "").lower()
        num = int(m_passed.group(2))
        qual_post = (m_passed.group(3) or "").lower()
        subj = m_passed.group(4) + " minutes since"
        if "at least" in qual_pre or "or more" in qual_post:
            op = "gte"
        elif "no more than" in qual_pre or "at most" in qual_pre or "or less" in qual_post:
            op = "lte"
        elif "more than" in qual_pre:
            op = "gt"
        elif "less than" in qual_pre:
            op = "lt"
        else:
            op = "eq"
        return {"fact": _identify_fact(subj), "op": op, "value": num}

    for unit, suffix in (("minutes", " minutes ago"), ("days", " days ago")):
        m_ago_lte = re.match(rf"^(.+?)\s+(-?\d+)\s+{unit}?\s+ago\s+or\s+less$", masked, flags=re.IGNORECASE)
        if m_ago_lte:
            fact = _identify_fact(m_ago_lte.group(1) + suffix)
            return {"fact": fact, "op": "lte", "value": int(m_ago_lte.group(2))}

        m_ago_lt = re.match(rf"^(.+?)\s+less\s+than\s+(-?\d+)\s+{unit}?\s+ago$", masked, flags=re.IGNORECASE)
        if m_ago_lt:
            fact = _identify_fact(m_ago_lt.group(1) + suffix)
            return {"fact": fact, "op": "lt", "value": int(m_ago_lt.group(2))}

        m_ago_gte = re.match(rf"^(.+?)\s+(-?\d+)\s+{unit}?\s+ago\s+or\s+more$", masked, flags=re.IGNORECASE)
        if m_ago_gte:
            fact = _identify_fact(m_ago_gte.group(1) + suffix)
            return {"fact": fact, "op": "gte", "value": int(m_ago_gte.group(2))}

        m_ago_gt = re.match(rf"^(.+?)\s+more\s+than\s+(-?\d+)\s+{unit}?\s+ago$", masked, flags=re.IGNORECASE)
        if m_ago_gt:
            fact = _identify_fact(m_ago_gt.group(1) + suffix)
            return {"fact": fact, "op": "gt", "value": int(m_ago_gt.group(2))}

    comp_patterns: list[tuple[str, str]] = [
        (r"^(.+?)\s+(?:is|was|are|equals?)?\s*(-?\d+)\s+(?:taka\s+|minutes?\s+|days?\s+|times?\s+)?or\s+more$", "gte"),
        (r"^(.+?)\s+(?:is|was|are)?\s*at\s+least\s+(-?\d+)(?:\s+(?:taka|minutes?|days?|times?))?$", "gte"),
        (r"^(.+?)\s+(?:is|was|are|equals?)?\s*(-?\d+)\s+(?:taka\s+|minutes?\s+|days?\s+|times?\s+)?or\s+less$", "lte"),
        (r"^(.+?)\s+(?:is|was|are)?\s*(?:no\s+more\s+than|at\s+most)\s+(-?\d+)(?:\s+(?:taka|minutes?|days?|times?))?$", "lte"),
        (r"^(.+?)\s+(?:is|was|are)?\s*more\s+than\s+(-?\d+)(?:\s+(?:taka|minutes?|days?|times?))?$", "gt"),
        (r"^(.+?)\s+(?:is|was|are)?\s*less\s+than\s+(-?\d+)(?:\s+(?:taka|minutes?|days?|times?))?$", "lt"),
    ]
    for pat, op in comp_patterns:
        m = re.match(pat, masked, flags=re.IGNORECASE)
        if m:
            fact = _identify_fact(m.group(1))
            return {"fact": fact, "op": op, "value": int(m.group(2))}

    inline_specs: list[tuple[str, str]] = [
        (r"^(?P<pre>.+?)\s+(?P<num>-?\d+)\s+or\s+more(?:\s+(?P<unit>times?|taka|minutes?|days?|percent(?:age)?(?:\s+of)?))?(?P<post>.*)$", "gte"),
        (r"^(?P<pre>.+?)\s+at\s+least\s+(?P<num>-?\d+)(?:\s+(?P<unit>times?|taka|minutes?|days?|outgoing\s+payments?|percent(?:age)?(?:\s+of)?))?(?P<post>.*)$", "gte"),
        (r"^(?P<pre>.+?)\s+(?P<num>-?\d+)\s+or\s+less(?:\s+(?P<unit>times?|taka|minutes?|days?|percent(?:age)?(?:\s+of)?))?(?P<post>.*)$", "lte"),
        (r"^(?P<pre>.+?)\s+(?:no\s+more\s+than|at\s+most)\s+(?P<num>-?\d+)(?:\s+(?P<unit>times?|taka|minutes?|days?|outgoing\s+payments?|percent(?:age)?(?:\s+of)?))?(?P<post>.*)$", "lte"),
        (r"^(?P<pre>.+?)\s+more\s+than\s+(?P<num>-?\d+)(?:\s+(?P<unit>times?|taka|minutes?|days?|outgoing\s+payments?|percent(?:age)?(?:\s+of)?))?(?P<post>.*)$", "gt"),
        (r"^(?P<pre>.+?)\s+less\s+than\s+(?P<num>-?\d+)(?:\s+(?P<unit>times?|taka|minutes?|days?|outgoing\s+payments?|percent(?:age)?(?:\s+of)?))?(?P<post>.*)$", "lt"),
    ]
    for pat, op in inline_specs:
        m_in_cmp = re.search(pat, masked, flags=re.IGNORECASE)
        if m_in_cmp and m_in_cmp.group("post").strip():
            subj = (
                m_in_cmp.group("pre")
                + " "
                + (m_in_cmp.group("unit") or "")
                + " "
                + m_in_cmp.group("post")
            ).strip()
            fact = _identify_fact(subj)
            return {"fact": fact, "op": op, "value": int(m_in_cmp.group("num"))}

    # 6. eq (check explicit 'is equal to' / 'equals' before generic 'is' / 'was')
    m_eq_explicit = re.match(r"^(.+?)\s+(?:is\s+equal\s+to|equals)\s+(.+)$", masked, flags=re.IGNORECASE)
    if m_eq_explicit:
        fact = _identify_fact(m_eq_explicit.group(1))
        val = _parse_value_token(m_eq_explicit.group(2), quotes)
        return {"fact": fact, "op": "eq", "value": val}

    m_eq = re.match(r"^(.+)\s+(?:is|was)\s+(.+)$", masked, flags=re.IGNORECASE)
    if m_eq:
        fact = _identify_fact(m_eq.group(1))
        val = _parse_value_token(m_eq.group(2), quotes)
        return {"fact": fact, "op": "eq", "value": val}

    # 7. Boolean implicit phrase
    fact = _identify_fact(masked)
    if fact in ("counterparty.is_new", "counterparty.confirmed_fraud", "txn.geo_is_home"):
        return {"fact": fact, "op": "eq", "value": True}

    raise CompilationError(f"Unrecognized leaf condition: {clause}")


_SUSPECT_VALUE_RE = re.compile(
    r"\d|\b(?:above|over|exceed\w*|greater|higher|below|under|fewer|lower|more|less|least|most|than|between)\b",
    re.IGNORECASE,
)
_SUSPECT_CLAUSE_RE = re.compile(r"\b(?:unless|except|excluding|other\s+than\s+when|only\s+if|but\s+not)\b", re.IGNORECASE)


_KNOWN_ENUM_VALUES = AGE_BANDS | ALL_EVENT_TYPES | ENTRY_MODES | RAILS | SEGMENTS | VERDICTS


def _looks_misparsed(clause: str, leaf: dict[str, Any]) -> bool:
    """Heuristics for silent misparses that should get a second opinion."""
    masked, _ = _mask_quotes(clause)
    if _SUSPECT_CLAUSE_RE.search(masked):
        return True
    if leaf.get("op") in ("eq", "neq") and isinstance(leaf.get("value"), str):
        val = leaf["value"]
        if val in _KNOWN_ENUM_VALUES:
            return False
        quoted = f'"{val}"' in clause or f"'{val}'" in clause or f"\u201c{val}\u201d" in clause
        if not quoted and _SUSPECT_VALUE_RE.search(val):
            return True
    return False


def _parse_condition(cond_text: str) -> dict[str, Any]:
    """Recursively parse an English condition into the Rule AST."""
    s = _strip_outer_fillers(cond_text)
    if not s:
        raise CompilationError("Empty condition")

    sl = s.lower()

    if re.search(r"all\s+of\s+an\s+empty\s+list\s+of\s+conditions", sl):
        return {"all": []}
    if re.search(r"any(?:\s+one)?\s+of\s+an\s+empty\s+list\s+of\s+conditions", sl):
        return {"any": []}

    m_not = re.match(r"^it\s+is\s+not\s+the\s+case\s+that\s+(.+)$", s, flags=re.IGNORECASE)
    if m_not:
        inner_not = m_not.group(1).strip()
        # If the inner clause starts with an explicit group, `not` wraps the whole group.
        # Otherwise if there is a top-level `, and ` / ` and ` outside, let top-level split run first.
        if re.match(r"^(?:both|either|all\s+of|any\s+)", inner_not, flags=re.IGNORECASE):
            return {"not": _parse_condition(inner_not)}
        if len(_split_respecting_groups(s, mode="and")) == 1 and len(_split_respecting_groups(s, mode="or")) == 1:
            return {"not": _parse_condition(inner_not)}

    m_all_colon = re.match(
        r"^(?:all\s+of\s+these|all\s+of\s+the\s+following|(?:two|three|four|five|six|\d+)\s+things(?:\s+come\s+together)?)\s*:\s*(.+)$",
        s,
        flags=re.IGNORECASE,
    )
    if m_all_colon:
        items = _split_respecting_groups(m_all_colon.group(1), mode="comma_and")
        return {"all": [_parse_condition(x) for x in items]}

    m_any_colon = re.match(
        r"^(?:any\s+(?:one\s+)?of\s+these|any\s+(?:one\s+)?of\s+the\s+following)\s*:\s*(.+)$",
        s,
        flags=re.IGNORECASE,
    )
    if m_any_colon:
        items = _split_respecting_groups(m_any_colon.group(1), mode="comma_or")
        return {"any": [_parse_condition(x) for x in items]}

    # "on top of both of those ..."
    masked, quotes = _mask_quotes(s)
    m_top = re.split(r",?\s*(?:and\s+)?on\s+top\s+of\s+(?:both\s+of\s+)?those\s+", masked, flags=re.IGNORECASE)
    if len(m_top) > 1:
        return {"all": [_parse_condition(_restore_quotes(tp, quotes)) for tp in m_top if tp.strip()]}

    if re.match(r"^both\s+", sl):
        inner = re.sub(r"^both\s+", "", s, flags=re.IGNORECASE).strip()
        and_parts = _split_respecting_groups(inner, mode="and")
        if len(and_parts) > 1:
            return {"all": [_parse_condition(p) for p in and_parts]}

    if re.match(r"^either\s+", sl):
        inner = re.sub(r"^either\s+", "", s, flags=re.IGNORECASE).strip()
        or_parts = _split_respecting_groups(inner, mode="or")
        if len(or_parts) > 1:
            return {"any": [_parse_condition(p) for p in or_parts]}

    and_parts = _split_respecting_groups(s, mode="and")
    if len(and_parts) > 1:
        return {"all": [_parse_condition(p) for p in and_parts]}

    or_parts = _split_respecting_groups(s, mode="or")
    if len(or_parts) > 1:
        return {"any": [_parse_condition(p) for p in or_parts]}

    try:
        leaf = _parse_leaf(s)
        if _looks_misparsed(s, leaf):
            # Parser "succeeded" but probably misread it: prefer Gemini, else keep parser result.
            ast = llm_fallback.parse_clause(s)
            return ast if ast is not None else leaf
        return leaf
    except CompilationError:
        # Deterministic parser gave up on this clause: ask Gemini (backup only).
        ast = llm_fallback.parse_clause(s)
        if ast is None:
            raise
        return ast


def _validate_compiled_ast(node: Any, depth: int = 0) -> None:
    if depth > 10 or not isinstance(node, dict):
        raise CompilationError("Invalid AST structure")
    if "all" in node:
        if not isinstance(node["all"], list):
            raise CompilationError("all must be list")
        for c in node["all"]:
            _validate_compiled_ast(c, depth + 1)
    elif "any" in node:
        if not isinstance(node["any"], list):
            raise CompilationError("any must be list")
        for c in node["any"]:
            _validate_compiled_ast(c, depth + 1)
    elif "not" in node:
        _validate_compiled_ast(node["not"], depth + 1)
    elif "fact" in node:
        if not isinstance(node["fact"], str) or node.get("op") not in OPERATORS:
            raise CompilationError("Invalid leaf fact or op")
    else:
        raise CompilationError("Unknown AST node")


def compile_rule_text(rule_text: str) -> dict[str, Any]:
    """Compile one English rule text to {when, then, stop} deterministically."""
    if rule_text in _RULE_CACHE:
        return _RULE_CACHE[rule_text]

    cond_text, decision, reason, freeze, stop = _extract_outcome_and_condition(rule_text)
    when_ast = _parse_condition(cond_text)
    _validate_compiled_ast(when_ast)
    compiled = {
        "when": when_ast,
        "then": {
            "decision": decision,
            "reason": reason,
            "freeze": freeze,
        },
        "stop": stop,
    }
    _RULE_CACHE[rule_text] = compiled
    return compiled


def compile_ruleset(rules_obj: dict[str, Any]) -> CompiledRuleset:
    """Compile a full ruleset JSON object into CompiledRuleset."""
    version = str(rules_obj["version"])
    default_obj = rules_obj["default"]
    default_decision = default_obj["decision"]
    default_reason = default_obj["reason"]

    llm_fallback.reset_budget()
    compiled_rules: list[CompiledRule] = []
    for raw_rule in rules_obj.get("rules", []):
        if not raw_rule.get("enabled", True):
            compiled_rules.append(
                CompiledRule(
                    id=raw_rule["id"],
                    priority=raw_rule["priority"],
                    enabled=False,
                    when={"all": []},
                    decision="APPROVE",
                    reason="NONE",
                    freeze=False,
                    stop=False,
                )
            )
            continue

        c = compile_rule_text(raw_rule["text"])
        compiled_rules.append(
            CompiledRule(
                id=raw_rule["id"],
                priority=raw_rule["priority"],
                enabled=True,
                when=c["when"],
                decision=c["then"]["decision"],
                reason=c["then"]["reason"],
                freeze=bool(c["then"].get("freeze", False)),
                stop=bool(c["stop"]),
            )
        )

    return CompiledRuleset(
        version=version,
        default_decision=default_decision,
        default_reason=default_reason,
        rules=compiled_rules,
    )
