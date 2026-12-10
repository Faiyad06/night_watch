"""Evaluation of compiled rules (Rule Language §1.3-1.4)."""
from __future__ import annotations

import unicodedata
from typing import Any

SEVERITY = {"APPROVE": 0, "HOLD": 1, "DECLINE": 2}
DECISIONS = set(SEVERITY)
REASONS = {"ACCOUNT_TAKEOVER", "MULE_ACTIVITY", "SOCIAL_ENGINEERING_SCAM", "CARD_TESTING",
           "DORMANT_REACTIVATION", "NONE"}
OPS = {"eq", "neq", "gt", "gte", "lt", "lte", "in", "not_in", "contains_any", "is_missing"}


def _is_num(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _same_type(a: Any, b: Any) -> bool:
    if isinstance(a, bool) or isinstance(b, bool):
        return isinstance(a, bool) and isinstance(b, bool)
    if _is_num(a) and _is_num(b):
        return True
    if a is None or b is None:
        return a is None and b is None
    return type(a) is type(b)


def _norm(s: str) -> str:
    return unicodedata.normalize("NFC", s).lower()


def eval_leaf(fact_val: Any, op: str, value: Any) -> bool:
    if op == "is_missing":
        return fact_val is None
    if fact_val is None:
        return False
    if op in ("eq", "neq"):
        if not _same_type(fact_val, value):
            return False
        return (fact_val == value) if op == "eq" else (fact_val != value)
    if op in ("gt", "gte", "lt", "lte"):
        if not (_is_num(fact_val) and _is_num(value)):
            return False
        return {"gt": fact_val > value, "gte": fact_val >= value,
                "lt": fact_val < value, "lte": fact_val <= value}[op]
    if op in ("in", "not_in"):
        if not isinstance(value, list):
            return False
        hit = any(_same_type(fact_val, x) and fact_val == x for x in value)
        return hit if op == "in" else not hit
    if op == "contains_any":
        if not isinstance(fact_val, str) or not isinstance(value, list):
            return False
        hay = _norm(fact_val)
        return any(isinstance(x, str) and _norm(x) in hay for x in value)
    return False


def eval_cond(cond: Any, facts: dict) -> bool:
    if not isinstance(cond, dict):
        return False
    if "all" in cond:
        return all(eval_cond(c, facts) for c in cond["all"])
    if "any" in cond:
        return any(eval_cond(c, facts) for c in cond["any"])
    if "not" in cond:
        return not eval_cond(cond["not"], facts)
    if "fact" in cond:
        return eval_leaf(facts.get(cond["fact"]), cond.get("op"), cond.get("value"))
    return False


def collect_facts(cond: Any, out: list) -> None:
    if not isinstance(cond, dict):
        return
    for k in ("all", "any"):
        if k in cond and isinstance(cond[k], list):
            for c in cond[k]:
                collect_facts(c, out)
    if "not" in cond:
        collect_facts(cond["not"], out)
    if "fact" in cond and isinstance(cond["fact"], str) and cond["fact"] not in out:
        out.append(cond["fact"])


def validate_compiled(rule: Any) -> bool:
    """Shape check for a compiled rule {when, then:{decision,reason,freeze}, stop}."""
    def ok_cond(c, depth=0):
        if depth > 12 or not isinstance(c, dict):
            return False
        if "all" in c or "any" in c:
            k = "all" if "all" in c else "any"
            return isinstance(c[k], list) and all(ok_cond(x, depth + 1) for x in c[k])
        if "not" in c:
            return ok_cond(c["not"], depth + 1)
        return isinstance(c.get("fact"), str) and c.get("op") in OPS
    if not isinstance(rule, dict):
        return False
    then = rule.get("then")
    return (ok_cond(rule.get("when"))
            and isinstance(then, dict)
            and then.get("decision") in DECISIONS
            and then.get("reason") in REASONS
            and isinstance(then.get("freeze", False), bool)
            and isinstance(rule.get("stop"), bool))
