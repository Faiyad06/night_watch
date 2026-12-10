"""Request validation (Problem Statement §7 and §8.4)."""
from __future__ import annotations

import datetime as dt
import re
from typing import Any

EVENT_TYPES = {
    "ANALYST_VERDICT", "BENEFICIARY_ADD", "BILL_PAY", "CARD_TXN", "DEVICE_CHANGE", "LOGIN",
    "MFS_CASHOUT", "PASSWORD_RESET", "REMITTANCE_IN", "RULES_UPDATE", "SALARY_CREDIT",
    "SESSION_END", "SESSION_START", "SIM_SWAP", "TRANSFER",
}
RAILS = {"NPSB", "BEFTN", "RTGS", "INTERNAL"}
SEGMENTS = {"STUDENT", "SALARIED", "BUSINESS", "ELDERLY", "EXPAT_FAMILY", "GENERAL"}
AGE_BANDS = {"18-25", "26-35", "36-45", "46-59", "60+"}
ENTRY_MODES = {"ONLINE", "POS"}
VERDICTS = {"FRAUD", "LEGIT"}
DECISIONS = {"APPROVE", "HOLD", "DECLINE"}

TS_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\+06:00$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


class ValidationError(Exception):
    def __init__(self, code: str, status: int = 400):
        super().__init__(code)
        self.code = code
        self.status = status


def _missing():
    raise ValidationError("MISSING_FIELD")


def _invalid():
    raise ValidationError("INVALID_FIELD")


def is_int(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def valid_ts(v: Any) -> bool:
    if not isinstance(v, str) or not TS_RE.match(v):
        return False
    try:
        dt.datetime.fromisoformat(v)
    except ValueError:
        return False
    return True


def valid_date(v: Any) -> bool:
    if not isinstance(v, str) or not DATE_RE.match(v):
        return False
    try:
        dt.date.fromisoformat(v)
    except ValueError:
        return False
    return True


# Field kinds
STR, INT, NNINT, POSINT, BOOL, TS, OBJ = "str", "int", "nnint", "posint", "bool", "ts", "obj"


def _check(v: Any, kind) -> bool:
    if isinstance(kind, set):
        return isinstance(v, str) and v in kind
    if kind == STR:
        return isinstance(v, str)
    if kind == INT:
        return is_int(v)
    if kind == NNINT:
        return is_int(v) and v >= 0
    if kind == POSINT:
        return is_int(v) and v > 0
    if kind == BOOL:
        return isinstance(v, bool)
    if kind == TS:
        return valid_ts(v)
    if kind == OBJ:
        return isinstance(v, dict)
    raise ValueError(kind)


def _require(obj: dict, spec: dict) -> None:
    """Two passes so a missing field always wins over a wrong one elsewhere."""
    for name in spec:
        if name not in obj or obj[name] is None:
            _missing()
    for name, kind in spec.items():
        if not _check(obj[name], kind):
            _invalid()


CUSTOMER = {"id": STR, "segment": SEGMENTS, "age_band": AGE_BANDS, "account_age_days": NNINT,
            "last_active_days": NNINT, "avg_monthly_out": NNINT, "home_geo": STR}

TYPE_FIELDS = {
    "ANALYST_VERDICT": {"ref_seq": POSINT, "verdict": VERDICTS},
    "BENEFICIARY_ADD": {"customer": OBJ, "beneficiary": OBJ},
    "BILL_PAY": {"customer": OBJ, "account_id": STR, "amount": POSINT, "biller_category": STR},
    "CARD_TXN": {"customer": OBJ, "account_id": STR, "amount": POSINT, "card_id": STR,
                 "merchant": OBJ, "entry_mode": ENTRY_MODES},
    "DEVICE_CHANGE": {"customer": OBJ, "old_device_id": STR, "new_device_id": STR},
    "LOGIN": {"customer": OBJ, "device_id": STR, "geo": STR, "success": BOOL},
    "MFS_CASHOUT": {"customer": OBJ, "account_id": STR, "amount": POSINT, "agent_id": STR, "geo": STR},
    "PASSWORD_RESET": {"customer": OBJ, "device_id": STR, "method": STR},
    "REMITTANCE_IN": {"customer": OBJ, "account_id": STR, "amount": POSINT, "source_country": STR},
    "RULES_UPDATE": {"rules": OBJ},
    "SALARY_CREDIT": {"customer": OBJ, "account_id": STR, "amount": POSINT, "source": STR},
    "SESSION_END": {},
    "SESSION_START": {"config": OBJ},
    "SIM_SWAP": {"customer": OBJ},
    "TRANSFER": {"customer": OBJ, "account_id": STR, "amount": POSINT, "rail": RAILS,
                 "device_id": STR, "geo": STR, "counterparty": OBJ},
}


def _validate_ruleset(rs: dict) -> None:
    for name in ("version", "default", "rules"):
        if name not in rs or rs[name] is None:
            _missing()
    if not isinstance(rs["rules"], list) or not isinstance(rs["default"], dict):
        _invalid()
    d = rs["default"]
    if d.get("decision") is None or d.get("reason") is None:
        _missing()
    for r in rs["rules"]:
        if not isinstance(r, dict):
            _invalid()
        for name in ("id", "priority", "enabled", "text"):
            if name not in r or r[name] is None:
                _missing()
        if not (isinstance(r["id"], str) and is_int(r["priority"])
                and isinstance(r["enabled"], bool) and isinstance(r["text"], str)):
            _invalid()


def validate_event(ev: Any) -> None:
    """Raises ValidationError for a structurally invalid event. Session-dependent
    checks (UNKNOWN_SESSION / UNKNOWN_ACCOUNT) are done by the caller."""
    if not isinstance(ev, dict):
        raise ValidationError("MALFORMED_JSON")
    for name in ("session_id", "seq", "type", "ts", "received_at"):
        if name not in ev or ev[name] is None:
            _missing()
    if not isinstance(ev["type"], str):
        _invalid()
    if ev["type"] not in EVENT_TYPES:
        raise ValidationError("UNKNOWN_TYPE")
    if not isinstance(ev["session_id"], str) or not (is_int(ev["seq"]) and ev["seq"] >= 1):
        _invalid()
    if not valid_ts(ev["ts"]) or not valid_ts(ev["received_at"]):
        _invalid()

    t = ev["type"]
    spec = TYPE_FIELDS[t]
    _require(ev, spec)

    if "customer" in spec:
        _require(ev["customer"], CUSTOMER)
    if t == "TRANSFER":
        cp = ev["counterparty"]
        for name in ("account_id", "bank", "name"):
            if name not in cp or cp[name] is None:
                _missing()
        if "first_seen" not in cp:
            _missing()
        if not all(isinstance(cp[n], str) for n in ("account_id", "bank", "name")):
            _invalid()
        if cp["first_seen"] is not None and not valid_date(cp["first_seen"]):
            _invalid()
    if t == "CARD_TXN":
        _require(ev["merchant"], {"id": STR, "category": STR, "country": STR})
    if t == "BENEFICIARY_ADD":
        _require(ev["beneficiary"], {"account_id": STR, "bank": STR, "name": STR})
    if t in ("TRANSFER", "MFS_CASHOUT") and ev.get("memo") is not None:
        if not isinstance(ev["memo"], str):
            _invalid()
    if t == "SESSION_START":
        cfg = ev["config"]
        for name in ("night_start", "night_end", "hold_capacity_per_hour", "gap_timeout_ms",
                     "accounts", "rules"):
            if name not in cfg or cfg[name] is None:
                _missing()
        _require(cfg, {"night_start": TS, "night_end": TS, "hold_capacity_per_hour": NNINT,
                       "gap_timeout_ms": NNINT, "rules": OBJ})
        if not isinstance(cfg["accounts"], list):
            _invalid()
        for a in cfg["accounts"]:
            if not isinstance(a, dict):
                _invalid()
            _require(a, {"account_id": STR, "customer_id": STR, "balance": INT})
        _validate_ruleset(cfg["rules"])
    if t == "RULES_UPDATE":
        _validate_ruleset(ev["rules"])
