"""Per-night state, ordering, ledger and the decision pipeline."""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import time
from typing import Any

from .compiler import compile_ruleset, provisional_ruleset
from .features import MONEY_IN_TYPES, MONEY_OUT_TYPES, compute_fact
from .rules import SEVERITY, collect_facts, eval_cond
from .validation import ValidationError

log = logging.getLogger("nightwatch.engine")

ACK = {"decision": "ACK", "reason_codes": ["NONE"], "matched_rules": [], "actions": []}
# Each /decide must be answered within 8 s of its arrival; keep a margin.
RESPONSE_BUDGET_S = float(os.environ.get("NW_RESPONSE_BUDGET", "7.0"))


def payload_key(ev: dict) -> str:
    # received_at is network metadata, not part of the event's identity.
    # Stored as a digest so a finished night keeps only small fingerprints in memory.
    raw = json.dumps({k: v for k, v in ev.items() if k != "received_at"},
                     sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _fmt(v: Any) -> str:
    if v is None:
        return "null"
    if isinstance(v, bool):
        return "true" if v else "false"
    return str(v) if not isinstance(v, str) else json.dumps(v, ensure_ascii=False)


class Session:
    def __init__(self, ev: dict):
        cfg = ev["config"]
        self.id = ev["session_id"]
        self.config = cfg
        self.gap_s = max(0, cfg.get("gap_timeout_ms", 1500)) / 1000.0
        self.capacity = cfg.get("hold_capacity_per_hour", 0)
        self.balances: dict[str, int] = {a["account_id"]: a["balance"] for a in cfg["accounts"]}
        self.frozen: set[str] = set()
        self.holds: dict[int, dict] = {}
        self.hold_used: dict[str, int] = {}
        self.confirmed_fraud: set[str] = set()
        self.history: list[dict] = []
        self.events_by_seq: dict[int, dict] = {}
        self.stored: dict[int, tuple[str, int, dict]] = {}
        self.pending: dict[int, tuple[str, dict, asyncio.Future, float]] = {}
        self.next_seq = 1
        self.lock = asyncio.Lock()
        self.timer: asyncio.Task | None = None
        self.timer_for = 0
        self.deadline = 0.0
        self.provisional: dict | None = None
        self.live_rules: asyncio.Future = self._start_compile(cfg["rules"], None)

    # ----- rules -------------------------------------------------------
    def _start_compile(self, rs: dict, prev: asyncio.Future | None) -> asyncio.Future:
        default = rs.get("default") or {"decision": "APPROVE", "reason": "NONE"}
        # Instant parser translation, used only if Claude has not answered in time.
        self.provisional = provisional_ruleset(rs)

        async def run():
            try:
                return await compile_ruleset(rs)
            except Exception as e:  # noqa: BLE001
                log.error("session %s: ruleset %s failed to compile: %s",
                          self.id, rs.get("version"), e)
                if prev is None:
                    return {"default": default, "rules": []}
                return await prev
        return asyncio.ensure_future(run())

    # ----- ordering ----------------------------------------------------
    async def submit(self, ev: dict) -> tuple[int, dict]:
        seq = ev["seq"]
        key = payload_key(ev)
        async with self.lock:
            if seq in self.stored:
                k, status, body = self.stored[seq]
                if k != key:
                    return 409, {"error": "PAYLOAD_MISMATCH"}
                return status, body
            if seq in self.pending:
                k, _, fut, _t = self.pending[seq]
                if k != key:
                    return 409, {"error": "PAYLOAD_MISMATCH"}
            elif seq < self.next_seq:
                return 409, {"error": "STALE_SEQ"}
            else:
                fut = asyncio.get_running_loop().create_future()
                self.pending[seq] = (key, ev, fut, time.monotonic())
                await self._drain()
        return await asyncio.shield(fut)

    async def _drain(self) -> None:
        """Process every consecutive event that is ready. Caller holds the lock."""
        while self.next_seq in self.pending:
            key, ev, fut, arrived = self.pending.pop(self.next_seq)
            self.deadline = arrived + RESPONSE_BUDGET_S
            try:
                status, body = await self._process(ev)
            except ValidationError as e:
                status, body = e.status, {"error": e.code}
            except Exception:  # noqa: BLE001 - never let one event kill the night
                log.exception("processing failed for %s seq %s", self.id, ev.get("seq"))
                status, body = 200, dict(ACK)
            if status in (200, 422):
                self.stored[ev["seq"]] = (key, status, body)
                self.next_seq += 1
            if not fut.done():
                fut.set_result((status, body))
            if status == 200 and ev.get("type") == "SESSION_END":
                self._compact()
        if self.pending:
            if self.timer is None or self.timer.done() or self.timer_for != self.next_seq:
                if self.timer is not None and not self.timer.done():
                    self.timer.cancel()
                self.timer_for = self.next_seq
                self.timer = asyncio.ensure_future(self._gap_timer(self.next_seq))

    def _compact(self) -> None:
        """SESSION_END (seq N) is the last event of a night: after it, every delivery is a
        duplicate (answered from `stored`) or stale. Drop the per-event history so the
        48-hour evaluation with many nights stays well inside a free instance's memory."""
        self.history = []
        self.events_by_seq = {}
        self.holds = {}
        self.provisional = None

    async def _gap_timer(self, waiting_for: int) -> None:
        await asyncio.sleep(self.gap_s)
        async with self.lock:
            if self.next_seq == waiting_for and self.pending and waiting_for not in self.pending:
                nxt = min(self.pending)
                log.info("session %s: giving up seq %d..%d", self.id, waiting_for, nxt - 1)
                self.next_seq = nxt
            if self.timer is asyncio.current_task():
                self.timer = None
            await self._drain()

    # ----- processing --------------------------------------------------
    async def _process(self, ev: dict) -> tuple[int, dict]:
        t = ev["type"]
        seq = ev["seq"]
        if t == "SESSION_START":
            body = dict(ACK)
        elif t == "RULES_UPDATE":
            self.live_rules = self._start_compile(ev["rules"], self.live_rules)
            body = dict(ACK)
        elif t == "ANALYST_VERDICT":
            self._verdict(ev)
            body = dict(ACK)
        elif t in MONEY_IN_TYPES:
            body = self._money_in(ev)
        elif t in MONEY_OUT_TYPES:
            body = await self._money_out(ev)
        else:
            body = dict(ACK)
        self.history.append(ev)
        self.events_by_seq[seq] = ev
        return 200, body

    def _verdict(self, ev: dict) -> None:
        ref = ev["ref_seq"]
        if ref >= ev["seq"]:
            return  # a future event: no effect
        target = self.events_by_seq.get(ref)
        stored = self.stored.get(ref)
        if target is None or stored is None:
            return
        hold = self.holds.get(ref)
        if hold and hold["open"] and stored[2].get("decision") == "HOLD":
            hold["open"] = False
            if ev["verdict"] == "FRAUD":
                self.balances[hold["account"]] += hold["amount"]
            else:
                if hold.get("dest") is not None:
                    self.balances[hold["dest"]] += hold["amount"]
        if ev["verdict"] == "FRAUD" and target.get("type") == "TRANSFER":
            self.confirmed_fraud.add(target["counterparty"]["account_id"])

    def _money_in(self, ev: dict) -> dict:
        acct = ev["account_id"]
        self.balances[acct] += ev["amount"]
        return {"decision": "APPROVE", "reason_codes": ["NONE"], "matched_rules": [],
                "actions": [], "balance_after": self.balances[acct], "facts": {},
                "explanation": f"{ev['type']} of {ev['amount']} credited to {acct}; "
                               f"incoming money is always approved."}

    async def _money_out(self, ev: dict) -> dict:
        acct = ev["account_id"]
        amount = ev["amount"]
        bal = self.balances[acct]
        if acct in self.frozen:
            return {"decision": "DECLINE", "reason_codes": ["ACCOUNT_FROZEN"],
                    "matched_rules": [], "actions": [], "balance_after": bal,
                    "explanation": f"DECLINE: account {acct} is frozen."}
        if bal < amount:
            return {"decision": "DECLINE", "reason_codes": ["INSUFFICIENT_FUNDS"],
                    "matched_rules": [], "actions": [], "balance_after": bal,
                    "explanation": f"DECLINE: available balance {bal} is lower than amount {amount}."}

        # Step 4: rule engine
        if self.live_rules.done():
            rs = self.live_rules.result()
        else:
            wait = max(0.0, self.deadline - time.monotonic())
            try:
                rs = await asyncio.wait_for(asyncio.shield(self.live_rules), wait)
            except asyncio.TimeoutError:
                log.error("session %s: rules not compiled in time for seq %s; using parser",
                          self.id, ev["seq"])
                rs = self.provisional or {"default": {"decision": "APPROVE", "reason": "NONE"},
                                          "rules": []}

        names: list[str] = []
        for r in rs["rules"]:
            collect_facts(r["when"], names)
        ctx = {"balance_before": bal, "confirmed_fraud": self.confirmed_fraud}
        values = {n: compute_fact(n, ev, self.history, ctx) for n in names}

        matched = []
        for r in rs["rules"]:
            if eval_cond(r["when"], values):
                matched.append(r)
                if r["stop"]:
                    break

        if matched:
            decision = max((r["then"]["decision"] for r in matched), key=lambda d: SEVERITY[d])
            # Organizer clarification (Discord, 10 Dec 8:31 PM): reason_codes holds reasons only
            # from the matched rules whose decision is the winning decision, in evaluation order.
            reasons = []
            for r in matched:
                if r["then"]["decision"] != decision:
                    continue
                rc = r["then"]["reason"]
                if rc not in reasons:
                    reasons.append(rc)
            if len(reasons) > 1 and "NONE" in reasons:
                reasons.remove("NONE")
        else:
            decision = rs["default"]["decision"]
            reasons = [rs["default"]["reason"]]
        matched_ids = [r["id"] for r in matched]
        note = ""

        # Step 5: hold capacity
        if decision == "HOLD":
            hour = ev["ts"][:13]
            if self.hold_used.get(hour, 0) >= self.capacity:
                decision = "APPROVE"
                reasons = ["HOLD_CAPACITY_EXCEEDED"]
                note = " Analyst hold capacity for this hour was used up, so it is approved."
            else:
                self.hold_used[hour] = self.hold_used.get(hour, 0) + 1

        # Step 6: freeze
        actions = []
        if decision == "DECLINE" and any(
                r["then"]["decision"] == "DECLINE" and r["then"].get("freeze") for r in matched):
            actions = [{"type": "FREEZE", "account_id": acct}]
            self.frozen.add(acct)

        # Step 7: apply
        dest = None
        if ev["type"] == "TRANSFER" and ev.get("rail") == "INTERNAL":
            dest = ev["counterparty"]["account_id"]
        if decision == "APPROVE":
            self.balances[acct] -= amount
            if dest is not None:
                self.balances[dest] += amount
        elif decision == "HOLD":
            self.balances[acct] -= amount
            self.holds[ev["seq"]] = {"account": acct, "amount": amount, "dest": dest, "open": True}

        facts = {n: v for n, v in values.items()
                 if not n.startswith("event.") and not n.startswith("undefined.")}
        fact_txt = ", ".join(f"{n}={_fmt(v)}" for n, v in facts.items())
        if matched_ids:
            expl = f"{decision} by {', '.join(matched_ids)} ({', '.join(reasons)})"
        else:
            expl = f"{decision} by default ruleset outcome ({', '.join(reasons)}); no rule matched"
        expl += f"; facts: {fact_txt}." if fact_txt else "."
        expl += note
        return {"decision": decision, "reason_codes": reasons, "matched_rules": matched_ids,
                "actions": actions, "balance_after": self.balances[acct], "facts": facts,
                "explanation": expl}


class Bank:
    def __init__(self):
        self.sessions: dict[str, Session] = {}
        self.create_lock = asyncio.Lock()

    async def handle(self, ev: dict) -> tuple[int, dict]:
        sid = ev["session_id"]
        sess = self.sessions.get(sid)
        if ev["type"] == "SESSION_START":
            async with self.create_lock:
                sess = self.sessions.get(sid)
                if sess is None:
                    if ev["seq"] != 1:
                        raise ValidationError("INVALID_FIELD")
                    self._check_accounts_config(ev)
                    sess = Session(ev)
                    self.sessions[sid] = sess
        if sess is None:
            raise ValidationError("UNKNOWN_SESSION")
        self._check_accounts(sess, ev)
        return await sess.submit(ev)

    @staticmethod
    def _check_accounts_config(ev: dict) -> None:
        ids = [a["account_id"] for a in ev["config"]["accounts"]]
        if len(set(ids)) != len(ids):
            raise ValidationError("INVALID_FIELD")

    @staticmethod
    def _check_accounts(sess: Session, ev: dict) -> None:
        t = ev["type"]
        if t in MONEY_IN_TYPES or t in MONEY_OUT_TYPES:
            if ev["account_id"] not in sess.balances:
                raise ValidationError("UNKNOWN_ACCOUNT")
            if t == "TRANSFER" and ev["rail"] == "INTERNAL":
                if ev["counterparty"]["account_id"] not in sess.balances:
                    raise ValidationError("UNKNOWN_ACCOUNT")
