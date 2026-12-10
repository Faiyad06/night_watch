"""Facts and features reported in responses, checked by hand."""
import httpx
import pytest

from app import compiler
from app.main import app
from tests.test_engine import CUST, post

FACTS = ["f.card_cnt_5m", "f.small_card_10m", "f.card_max_120m", "f.card_max_30m", "txn.hour",
         "txn.amount_pct_of_monthly_avg", "txn.geo_is_home", "account.balance",
         "counterparty.is_new", "counterparty.first_seen_days", "counterparty.mins_since_beneficiary_add",
         "f.senders_15m", "f.payers_60m", "f.mins_since_login", "f.mins_since_out", "f.last_memo",
         "f.cust_amt_60m", "f.dev_people_60m", "f.mins_since_sim_swap"]
TEXT = "TEST: read many facts"
compiler.KNOWN[TEXT] = {"when": {"any": [{"fact": f, "op": "eq", "value": "never"} for f in FACTS]
                                 + [{"fact": "event.amount", "op": "lt", "value": 0}]},
                        "then": {"decision": "HOLD", "reason": "NONE", "freeze": False}, "stop": False}


def T(h, m):
    return f"2026-12-10T{h:02d}:{m:02d}:00+06:00"


def base(sid, seq, typ, t, **kw):
    return {"session_id": sid, "seq": seq, "type": typ, "ts": t, "received_at": t, **kw}


@pytest.mark.asyncio
async def test_facts():
    s = "S-facts"
    cfg = {"night_start": T(22, 0), "night_end": "2026-12-11T04:00:00+06:00", "hold_capacity_per_hour": 3,
           "gap_timeout_ms": 500,
           "accounts": [{"account_id": "A-1", "customer_id": "C-1", "balance": 100000},
                        {"account_id": "A-2", "customer_id": "C-2", "balance": 100000}],
           "rules": {"version": "F", "default": {"decision": "APPROVE", "reason": "NONE"},
                     "rules": [{"id": "F1", "priority": 1, "enabled": True, "text": TEXT}]}}
    C2 = dict(CUST, id="C-2")
    card = lambda seq, t, amt: base(s, seq, "CARD_TXN", t, customer=CUST, account_id="A-1", amount=amt,
                                    card_id="K-1", merchant={"id": "M", "category": "G", "country": "BD"},
                                    entry_mode="ONLINE")
    tr = lambda seq, t, acct, cust, amt, memo=None, fs=None, dev="D-1": base(
        s, seq, "TRANSFER", t, customer=cust, account_id=acct, amount=amt, rail="NPSB", device_id=dev,
        geo="Rajshahi", counterparty={"account_id": "X-9", "bank": "B", "name": "N", "first_seen": fs}, memo=memo)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        await post(c, base(s, 1, "SESSION_START", T(22, 0), config=cfg))
        await post(c, base(s, 2, "LOGIN", T(22, 1), customer=CUST, device_id="D-1", geo="Dhaka", success=True))
        await post(c, base(s, 3, "SIM_SWAP", T(22, 2), customer=CUST))
        await post(c, card(4, T(22, 10), 50))
        await post(c, card(5, T(22, 12), 80))
        _, b = await post(c, card(6, T(22, 14), 3000))
        f = b["facts"]
        assert f["f.card_cnt_5m"] == 2 and f["f.small_card_10m"] == 2
        assert f["f.card_max_120m"] == 3000 and f["f.card_max_30m"] == 80
        assert f["txn.hour"] == 22 and f["txn.amount_pct_of_monthly_avg"] == 30
        assert f["txn.geo_is_home"] is None and f["counterparty.is_new"] is None
        assert f["account.balance"] == 100000 - 130 and f["f.mins_since_login"] == 13
        assert f["f.mins_since_out"] == 2 and f["f.senders_15m"] is None
        await post(c, base(s, 7, "BENEFICIARY_ADD", T(22, 15), customer=CUST,
                           beneficiary={"account_id": "X-9", "bank": "B", "name": "N"}))
        await post(c, tr(8, T(22, 20), "A-2", C2, 1000, memo="rent", dev="D-1"))
        _, b = await post(c, tr(9, T(22, 25), "A-1", CUST, 2000, memo="x", fs="2026-12-01"))
        f = b["facts"]
        assert f["counterparty.is_new"] is False and f["counterparty.first_seen_days"] == 9
        assert f["counterparty.mins_since_beneficiary_add"] == 10
        assert f["f.senders_15m"] == 2 and f["f.payers_60m"] == 1
        assert f["f.last_memo"] is None and f["f.cust_amt_60m"] == 0
        assert f["f.dev_people_60m"] == 2 and f["f.mins_since_sim_swap"] == 23
        assert f["txn.geo_is_home"] is False
        assert "event.amount" not in f
