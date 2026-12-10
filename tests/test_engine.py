"""Behaviour tests: ordering, gaps, duplicates, ledger, validation, verdicts, freeze.

Run: python -m pytest -q tests  (no API key needed: rules come from app/known_rules.json
or are given here as pre-compiled rules through the compiler cache)."""
import asyncio
import copy
import json
import time

import httpx
import pytest

from app import compiler
from app.main import app

CUST = {"id": "C-1", "segment": "SALARIED", "age_band": "26-35", "account_age_days": 100,
        "last_active_days": 1, "avg_monthly_out": 10000, "home_geo": "Dhaka"}
CUST2 = dict(CUST, id="C-2")

RULE_HOLD_BIG = "TEST: hold transfers of 5000 or more"
RULE_DECLINE_FRAUD = "TEST: decline confirmed fraud payee and freeze"
compiler.KNOWN.update(json.load(open("tests/night0_rules.json", encoding="utf-8")))
compiler.KNOWN[RULE_HOLD_BIG] = {
    "when": {"all": [{"fact": "event.type", "op": "eq", "value": "TRANSFER"},
                     {"fact": "event.amount", "op": "gte", "value": 5000}]},
    "then": {"decision": "HOLD", "reason": "MULE_ACTIVITY", "freeze": False}, "stop": False}
compiler.KNOWN[RULE_DECLINE_FRAUD] = {
    "when": {"fact": "counterparty.confirmed_fraud", "op": "eq", "value": True},
    "then": {"decision": "DECLINE", "reason": "SOCIAL_ENGINEERING_SCAM", "freeze": True},
    "stop": True}


def ts(m):
    return f"2026-12-10T22:{m:02d}:00+06:00"


def start(sid, cap=1, rules=None):
    rules = rules if rules is not None else [
        {"id": "R1", "priority": 1, "enabled": True, "text": RULE_DECLINE_FRAUD},
        {"id": "R2", "priority": 2, "enabled": True, "text": RULE_HOLD_BIG}]
    return {"session_id": sid, "seq": 1, "type": "SESSION_START", "ts": ts(0), "received_at": ts(0),
            "config": {"night_start": ts(0), "night_end": "2026-12-11T04:00:00+06:00",
                       "hold_capacity_per_hour": cap, "gap_timeout_ms": 300,
                       "accounts": [{"account_id": "A-1", "customer_id": "C-1", "balance": 10000},
                                    {"account_id": "A-2", "customer_id": "C-2", "balance": 0}],
                       "rules": {"version": "T", "default": {"decision": "APPROVE", "reason": "NONE"},
                                 "rules": rules}}}


def transfer(sid, seq, amount, payee="X-9", rail="NPSB", minute=None):
    return {"session_id": sid, "seq": seq, "type": "TRANSFER", "ts": ts(minute or seq),
            "received_at": ts(minute or seq), "customer": CUST, "account_id": "A-1",
            "amount": amount, "rail": rail, "device_id": "D-1", "geo": "Dhaka",
            "counterparty": {"account_id": payee, "bank": "B", "name": "N", "first_seen": None}}


def verdict(sid, seq, ref, v):
    return {"session_id": sid, "seq": seq, "type": "ANALYST_VERDICT", "ts": ts(seq),
            "received_at": ts(seq), "ref_seq": ref, "verdict": v}


@pytest.fixture
def client():
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t")


async def post(c, ev):
    r = await c.post("/decide", json=ev)
    return r.status_code, r.json()


@pytest.mark.asyncio
async def test_ledger_hold_verdict_freeze(client):
    s = "S-ledger"
    async with client as c:
        assert (await post(c, start(s)))[1]["decision"] == "ACK"
        st, b = await post(c, transfer(s, 2, 6000))          # HOLD (capacity 1)
        assert b["decision"] == "HOLD" and b["balance_after"] == 4000
        st, b = await post(c, transfer(s, 3, 3000))          # approve
        assert b["decision"] == "APPROVE" and b["balance_after"] == 1000
        st, b = await post(c, verdict(s, 4, 2, "FRAUD"))     # release + payee is fraud
        assert b["decision"] == "ACK"
        st, b = await post(c, transfer(s, 5, 100))           # confirmed fraud -> decline+freeze
        assert b["decision"] == "DECLINE" and b["actions"] == [{"type": "FREEZE", "account_id": "A-1"}]
        assert b["balance_after"] == 7000 and b["facts"]["counterparty.confirmed_fraud"] is True
        st, b = await post(c, transfer(s, 6, 100, payee="X-1"))
        assert b["reason_codes"] == ["ACCOUNT_FROZEN"] and b["matched_rules"] == []
        # duplicate returns the very same body
        st2, b2 = await post(c, transfer(s, 2, 6000))
        assert b2["decision"] == "HOLD" and b2["balance_after"] == 4000
        # mismatch
        st, b = await post(c, transfer(s, 2, 6001))
        assert st == 409 and b["error"] == "PAYLOAD_MISMATCH"


@pytest.mark.asyncio
async def test_hold_capacity(client):
    s = "S-cap"
    async with client as c:
        await post(c, start(s, cap=1))
        _, b = await post(c, transfer(s, 2, 5000))
        assert b["decision"] == "HOLD"
        _, b = await post(c, transfer(s, 3, 5000))
        assert b["decision"] == "APPROVE" and b["reason_codes"] == ["HOLD_CAPACITY_EXCEEDED"]
        assert b["matched_rules"] == ["R2"] and b["balance_after"] == 0
        _, b = await post(c, transfer(s, 4, 1))
        assert b["reason_codes"] == ["INSUFFICIENT_FUNDS"]


@pytest.mark.asyncio
async def test_out_of_order_and_gap(client):
    s = "S-ooo"
    async with client as c:
        await post(c, start(s))
        # 3 arrives before 2: must wait, then both processed in order
        r3, r2 = await asyncio.gather(post(c, transfer(s, 3, 1000)),
                                      post(c, transfer(s, 2, 2000)))
        assert r2[1]["balance_after"] == 8000 and r3[1]["balance_after"] == 7000
        # 4 lost: 5 must be answered after the gap timeout
        t0 = time.monotonic()
        _, b = await post(c, transfer(s, 5, 1000))
        assert 0.25 < time.monotonic() - t0 < 2 and b["balance_after"] == 6000
        st, b = await post(c, transfer(s, 4, 1000))
        assert st == 409 and b["error"] == "STALE_SEQ"


@pytest.mark.asyncio
async def test_rush_concurrency(client):
    s = "S-rush"
    async with client as c:
        await post(c, start(s, rules=[]))
        evs = [transfer(s, i, 1000, minute=10) for i in range(2, 32)]
        res = await asyncio.gather(*(post(c, e) for e in reversed(evs)))
        res = list(reversed(res))
        approved = [b for _, b in res if b["decision"] == "APPROVE"]
        assert len(approved) == 10
        assert res[-1][1]["reason_codes"] == ["INSUFFICIENT_FUNDS"]


@pytest.mark.asyncio
async def test_internal_and_validation(client):
    s = "S-val"
    async with client as c:
        await post(c, start(s, rules=[]))
        _, b = await post(c, transfer(s, 2, 1000, payee="A-2", rail="INTERNAL"))
        assert b["balance_after"] == 9000
        st, b = await post(c, transfer(s, 3, 1000, payee="A-404", rail="INTERNAL"))
        assert (st, b["error"]) == (400, "UNKNOWN_ACCOUNT")
        bad = transfer(s, 3, 1000); del bad["rail"]
        assert (await post(c, bad)) == (400, {"error": "MISSING_FIELD"})
        bad = transfer(s, 3, 0)
        assert (await post(c, bad)) == (400, {"error": "INVALID_FIELD"})
        bad = transfer(s, 3, 10); bad["rail"] = "SWIFT"
        assert (await post(c, bad)) == (400, {"error": "INVALID_FIELD"})
        bad = transfer(s, 3, 10); bad["ts"] = "2026-12-10 22:00"
        assert (await post(c, bad)) == (400, {"error": "INVALID_FIELD"})
        bad = transfer(s, 3, 10); bad["type"] = "WIRE"
        assert (await post(c, bad)) == (400, {"error": "UNKNOWN_TYPE"})
        assert (await post(c, transfer("nope", 3, 10))) == (400, {"error": "UNKNOWN_SESSION"})
        r = await c.post("/decide", content=b"{not json")
        assert (r.status_code, r.json()) == (400, {"error": "MALFORMED_JSON"})
        r = await c.post("/decide", content=b"[1,2]")
        assert (r.status_code, r.json()) == (400, {"error": "MALFORMED_JSON"})
        # credit into account 2 and a non-money event
        ev = {"session_id": s, "seq": 3, "type": "SALARY_CREDIT", "ts": ts(3), "received_at": ts(3),
              "customer": CUST2, "account_id": "A-2", "amount": 500, "source": "ACME"}
        _, b = await post(c, ev)
        assert b["decision"] == "APPROVE" and b["balance_after"] == 1500
