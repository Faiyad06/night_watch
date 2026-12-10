"""Facts and features from the Night Watch keyword table.

Every value is computed from the night's history (valid, non-duplicate events
already processed, in seq order) plus the current event. A value of MISSING
means "missing or null" in the rule language and is reported as null.
"""
from __future__ import annotations

import datetime as dt
from typing import Any, Callable

MISSING = None

OUT_TYPES = ("TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY")
MONEY_IN_TYPES = ("SALARY_CREDIT", "REMITTANCE_IN")
MONEY_OUT_TYPES = OUT_TYPES
MONEY_TYPES = OUT_TYPES + MONEY_IN_TYPES

DHAKA = dt.timezone(dt.timedelta(hours=6))


def parse_ts(s: str) -> dt.datetime:
    return dt.datetime.fromisoformat(s)


def get_path(obj: Any, path: str) -> Any:
    """Dotted path lookup; returns MISSING for absent or null."""
    cur = obj
    for part in path.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return MISSING
        cur = cur[part]
    return cur


# Keys shared between the current event and a past event.
KEYS: dict[str, Callable[[dict], Any]] = {
    "account": lambda e: e.get("account_id"),
    "customer": lambda e: get_path(e, "customer.id"),
    "card": lambda e: e.get("card_id"),
    "device": lambda e: e.get("device_id"),
    "payee": lambda e: get_path(e, "counterparty.account_id"),
}


def _typed(v: Any) -> tuple:
    # "values of different types differ": 1 and "1" and True are distinct
    return (type(v).__name__, v if not isinstance(v, (dict, list)) else repr(v))


class F:
    """One feature definition."""

    def __init__(self, kind, types, key, window=None, current=False, flt=None,
                 field=None):
        self.kind = kind          # count | distinct | sum | max | last | since
        self.types = types
        self.key = key
        self.window = window      # minutes or None
        self.current = current    # does the current event count if it qualifies
        self.flt = flt or (lambda e: True)
        self.field = field        # field read for distinct/sum/max/last


def _success_false(e):
    return e.get("success") is False


def _success_true(e):
    return e.get("success") is True


def _amount_at_least(n):
    def f(e):
        a = e.get("amount")
        return isinstance(a, int) and not isinstance(a, bool) and a >= n
    return f


def _amount_at_most(n):
    def f(e):
        a = e.get("amount")
        return isinstance(a, int) and not isinstance(a, bool) and a <= n
    return f


def _first_seen_missing(e):
    return get_path(e, "counterparty.first_seen") is MISSING


FEATURES: dict[str, F] = {
    "f.agents_90m": F("distinct", ("MFS_CASHOUT",), "account", 90, True, field="agent_id"),
    "f.bills_20m": F("count", ("BILL_PAY",), "account", 20),
    "f.card_30m": F("count", ("CARD_TXN",), "card", 30),
    "f.card_cnt_5m": F("count", ("CARD_TXN",), "card", 5),
    "f.card_count_10m": F("count", ("CARD_TXN",), "card", 10),
    "f.card_max_120m": F("max", ("CARD_TXN",), "card", 120, True, field="amount"),
    "f.card_max_30m": F("max", ("CARD_TXN",), "card", 30, field="amount"),
    "f.card_txn_15m": F("count", ("CARD_TXN",), "card", 15),
    "f.cash_count_60m": F("count", ("MFS_CASHOUT",), "customer", 60),
    "f.cash_max_45m": F("max", ("MFS_CASHOUT",), "account", 45, field="amount"),
    "f.cashouts_10m": F("count", ("MFS_CASHOUT",), "account", 10),
    "f.cp_senders_30m": F("distinct", ("TRANSFER",), "payee", 30, True, field="account_id"),
    "f.cust_amt_60m": F("sum", ("TRANSFER", "LOGIN"), "customer", 60, field="amount"),
    "f.dev_big_60m": F("count", ("TRANSFER", "MFS_CASHOUT"), "device", 60, flt=_amount_at_least(10000)),
    "f.dev_fail_30m": F("count", ("LOGIN",), "device", 30, flt=_success_false),
    "f.dev_people_60m": F("distinct", ("LOGIN", "TRANSFER"), "device", 60, field="customer.id"),
    "f.devices_60m": F("distinct", ("LOGIN",), "customer", 60, field="device_id"),
    "f.failed_25m": F("count", ("LOGIN",), "customer", 25, flt=_success_false),
    "f.last_memo": F("last", ("TRANSFER",), "account", field="memo"),
    "f.last_out_memo": F("last", ("TRANSFER", "MFS_CASHOUT"), "account", field="memo"),
    "f.last_reset_method": F("last", ("PASSWORD_RESET",), "customer", field="method"),
    "f.mins_since_device_change": F("since", ("DEVICE_CHANGE",), "customer"),
    "f.mins_since_fail": F("since", ("LOGIN",), "customer", flt=_success_false),
    "f.mins_since_login": F("since", ("LOGIN",), "customer", flt=_success_true),
    "f.mins_since_out": F("since", OUT_TYPES, "account"),
    "f.mins_since_reset": F("since", ("PASSWORD_RESET",), "customer"),
    "f.mins_since_sim_swap": F("since", ("SIM_SWAP",), "customer"),
    "f.new_device": F("last", ("DEVICE_CHANGE",), "customer", field="new_device_id"),
    "f.out_cnt_60m": F("count", OUT_TYPES, "account", 60),
    "f.out_new_sum_90m": F("sum", ("TRANSFER",), "account", 90, flt=_first_seen_missing, field="amount"),
    "f.out_sum_30m_inc": F("sum", OUT_TYPES, "account", 30, True, field="amount"),
    "f.payers_60m": F("distinct", ("TRANSFER",), "payee", 60, field="account_id"),
    "f.senders_15m": F("distinct", ("TRANSFER",), "payee", 15, True, field="account_id"),
    "f.senders_to_cp_60m": F("distinct", ("TRANSFER",), "payee", 60, True, field="account_id"),
    "f.small_card_10m": F("count", ("CARD_TXN",), "card", 10, flt=_amount_at_most(100)),
    "f.tr_max_60m": F("max", ("TRANSFER",), "account", 60, field="amount"),
}
for _n in (20, 30, 45, 60):
    FEATURES[f"f.failed_logins_{_n}m"] = F("count", ("LOGIN",), "customer", _n, flt=_success_false)
for _n in (10, 15, 20, 25, 30):
    FEATURES[f"f.out_count_{_n}m"] = F("count", OUT_TYPES, "account", _n)
for _n in (15, 30, 60, 90):
    FEATURES[f"f.out_sum_{_n}m"] = F("sum", OUT_TYPES, "account", _n, field="amount")

BUILTINS = {
    "account.balance", "txn.hour", "txn.geo_is_home", "txn.amount_pct_of_monthly_avg",
    "counterparty.is_new", "counterparty.first_seen_days", "counterparty.confirmed_fraud",
    "counterparty.mins_since_beneficiary_add",
}

EVENT_FIELDS = {
    "event.type", "event.amount", "event.account_id", "event.customer.id",
    "event.customer.segment", "event.customer.age_band", "event.customer.account_age_days",
    "event.customer.last_active_days", "event.customer.avg_monthly_out",
    "event.customer.home_geo", "event.geo", "event.device_id", "event.rail", "event.memo",
    "event.counterparty.account_id", "event.counterparty.bank", "event.counterparty.name",
    "event.counterparty.first_seen", "event.agent_id", "event.card_id", "event.merchant.id",
    "event.merchant.category", "event.merchant.country", "event.entry_mode",
    "event.biller_category", "event.source", "event.source_country", "event.success",
    "event.old_device_id", "event.new_device_id", "event.method",
    "event.beneficiary.account_id", "event.beneficiary.bank", "event.beneficiary.name",
    "event.ref_seq", "event.verdict",
}


def is_known_keyword(name: str) -> bool:
    if name in FEATURES or name in BUILTINS:
        return True
    # Any field of the current event by its dotted path is an event fact.
    return name.startswith("event.") and len(name) > 6


def _mins_between(t0: dt.datetime, t1: dt.datetime) -> int:
    return int((t1 - t0).total_seconds() // 60)


def compute_feature(name: str, ev: dict, history: list[dict]) -> Any:
    spec = FEATURES[name]
    keyf = KEYS[spec.key]
    kval = keyf(ev)
    if kval is MISSING:
        return MISSING
    t = parse_ts(ev["ts"])
    lo = t - dt.timedelta(minutes=spec.window) if spec.window is not None else None

    def qualifies(e: dict) -> bool:
        if e.get("type") not in spec.types:
            return False
        kv = keyf(e)
        if kv is MISSING or _typed(kv) != _typed(kval):
            return False
        if lo is not None:
            te = parse_ts(e["ts"])
            if te < lo or te > t:
                return False
        return bool(spec.flt(e))

    if spec.kind in ("last", "since"):
        for e in reversed(history):
            if qualifies(e):
                if spec.kind == "since":
                    return _mins_between(parse_ts(e["ts"]), t)
                v = get_path(e, spec.field)
                return v
        return MISSING

    pool = [e for e in history if qualifies(e)]
    if spec.current and qualifies(ev):
        pool.append(ev)

    if spec.kind == "count":
        return len(pool)
    if spec.kind == "distinct":
        vals = set()
        for e in pool:
            v = get_path(e, spec.field)
            if v is not MISSING:
                vals.add(_typed(v))
        return len(vals)
    nums = []
    for e in pool:
        v = get_path(e, spec.field)
        if isinstance(v, int) and not isinstance(v, bool):
            nums.append(v)
    if spec.kind == "sum":
        return sum(nums)
    if spec.kind == "max":
        return max(nums) if nums else MISSING
    raise ValueError(spec.kind)


def compute_fact(name: str, ev: dict, history: list[dict], ctx: dict) -> Any:
    """ctx: {'balance_before': int|None, 'confirmed_fraud': set}"""
    etype = ev.get("type")
    if name.startswith("f."):
        if name in FEATURES:
            return compute_feature(name, ev, history)
        return MISSING
    if name.startswith("event."):
        return get_path(ev, name[6:])
    is_out = etype in MONEY_OUT_TYPES
    if name == "account.balance":
        return ctx.get("balance_before") if is_out else MISSING
    if name == "txn.hour":
        return parse_ts(ev["ts"]).astimezone(DHAKA).hour if is_out else MISSING
    if name == "txn.geo_is_home":
        if not is_out:
            return MISSING
        geo = ev.get("geo")
        if geo is MISSING:
            return MISSING
        return geo == get_path(ev, "customer.home_geo")
    if name == "txn.amount_pct_of_monthly_avg":
        if not is_out:
            return MISSING
        avg = get_path(ev, "customer.avg_monthly_out")
        if not isinstance(avg, int):
            avg = 0
        return (ev["amount"] * 100) // max(1, avg)
    if name.startswith("counterparty."):
        if etype != "TRANSFER":
            return MISSING
        cp = ev.get("counterparty") or {}
        if name == "counterparty.is_new":
            return cp.get("first_seen") is None
        if name == "counterparty.first_seen_days":
            fs = cp.get("first_seen")
            if fs is None:
                return MISSING
            d0 = dt.date.fromisoformat(fs)
            d1 = parse_ts(ev["ts"]).astimezone(DHAKA).date()
            return (d1 - d0).days
        if name == "counterparty.confirmed_fraud":
            return cp.get("account_id") in ctx.get("confirmed_fraud", set())
        if name == "counterparty.mins_since_beneficiary_add":
            payee = cp.get("account_id")
            cust = get_path(ev, "customer.id")
            t = parse_ts(ev["ts"])
            for e in reversed(history):
                if (e.get("type") == "BENEFICIARY_ADD"
                        and get_path(e, "customer.id") == cust
                        and get_path(e, "beneficiary.account_id") == payee):
                    return _mins_between(parse_ts(e["ts"]), t)
            return MISSING
    return MISSING
