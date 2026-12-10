"""Turns the desk's spoken English rules into exact compiled rules.

Primary path: Claude (Anthropic API) with the full Rule Language reference as a
cached system prompt. Each distinct rule text is compiled once and cached for
the life of the process, so identical texts across nights cost nothing.
Fallback path: a deterministic pattern parser (app/parser.py) used when no API
key is configured or the model call fails.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import pathlib
import re
from typing import Any

from .features import is_known_keyword
from .rules import validate_compiled

log = logging.getLogger("nightwatch.compiler")

MODEL = os.environ.get("NW_MODEL", "claude-opus-5-5")
EFFORT = os.environ.get("NW_EFFORT", "low")
LLM_TIMEOUT = float(os.environ.get("NW_LLM_TIMEOUT", "20"))
PARSER_MODE = os.environ.get("NW_PARSER", "first")  # first | fallback | off
GEMINI_MODELS = [m for m in os.environ.get("GEMINI_MODEL", "gemini-flash-latest,gemini-2.5-flash").split(",") if m]

_REF = (pathlib.Path(__file__).parent / "rule_language_ref.txt").read_text(encoding="utf-8")

SYSTEM_PROMPT = f"""You are the rule compiler of "Night Watch", a bank's real-time fraud rule engine.
The bank's risk desk speaks each fraud rule in English. You translate ONE rule text into ONE exact
compiled rule in the rule language defined below. Your output is executed by a machine, so it must be exact.

Output ONLY a JSON object, no prose, no code fences, of this shape:
{{"when": <condition>, "then": {{"decision": "APPROVE"|"HOLD"|"DECLINE", "reason": <reason>, "freeze": true|false}}, "stop": true|false}}
where <condition> is one of
  {{"fact": <keyword>, "op": <operator>, "value": <value>}}
  {{"all": [<condition>, ...]}}
  {{"any": [<condition>, ...]}}
  {{"not": <condition>}}
and <reason> is one of ACCOUNT_TAKEOVER, MULE_ACTIVITY, SOCIAL_ENGINEERING_SCAM, CARD_TESTING, DORMANT_REACTIVATION, NONE.

Translation rules (follow exactly):
- Use ONLY keywords from the keyword table below (event.<path>, built-in facts, f.<feature>). Pick the one
  keyword whose definition fits the description exactly: same event types counted, same key (account,
  customer, card, device, payee account), same window in minutes, same "current event counts or not",
  same filter. Windows are part of the keyword: "failed logins in the 45 minutes before" is f.failed_logins_45m.
- If the text mentions something the table does not define (e.g. a risk score, or a window the table does
  not have for that feature), still emit a leaf for it with a fact name that starts with "undefined." (for
  example "undefined.risk_score"); it will read as missing. Never substitute a near-miss keyword.
- Boundaries: "X or more"/"at least X" -> gte; "X or less"/"no more than X" -> lte; "more than X" -> gt;
  "less than X" -> lt. "is not equal to"/"is something other than" -> neq. "it is not the case that ..." ->
  {{"not": ...}} over exactly the group it covers. "is missing or null" -> is_missing (value null).
  "is one of" -> in; "is none of" -> not_in; "contains any of these, ignoring case" -> contains_any.
- Values: numbers are JSON integers exactly as said. Quoted open-text values are copied exactly (case,
  spacing, Bangla kept), without the quotes. Booleans are true/false. When the text names a different type
  ("the number 1", "the string \\"7000\\""), use that JSON type exactly (1 vs "7000" vs true).
- Published enum values said in plain words map to their exact code: e.g. "sent by RTGS" -> event.rail eq
  "RTGS"; "elderly customers" -> event.customer.segment eq "ELDERLY"; "aged 60 or more" -> event.customer.age_band
  eq "60+"; "a transfer" (as the kind of event) -> event.type eq "TRANSFER"; "an MFS cash-out" -> "MFS_CASHOUT";
  "a card payment" -> "CARD_TXN"; "a bill payment" -> "BILL_PAY"; "online" -> event.entry_mode eq "ONLINE".
- "a transfer to a payee they have never paid before" / "a new payee" -> counterparty.is_new eq true.
- Keep the condition structure faithful: "both ... and ...", "either ... or ...", "all of these", "any one of
  these", "three things: ...". Every part of the condition is said, and nothing else; add nothing.
- Outcome: "approve it"/"hold it"/"decline it" -> decision. Reason words: "as an account takeover",
  "as mule activity", "as a social engineering scam", "as card testing", "as a dormant reactivation",
  "with no fraud reason" (NONE). "and freeze the account" -> freeze true, otherwise false.
  "don't check any further rules" -> stop true; "keep checking the rest" -> stop false.
- Empty lists/groups: "one of an empty list of values, which is never true" -> in []; "all of an empty
  list of conditions are met, which is always true" -> {{"all": []}}; an empty any -> {{"any": []}}.

Worked example. Text: "If the customer's SIM was swapped 60 minutes ago or less, and it's a transfer to a payee
they have never paid before, and on top of both of those either the amount is 50000 Taka or more or the account
has already sent 1 or more outgoing payments (transfers, MFS cash-outs, card payments or bill payments) in the
10 minutes before this one, then decline it as an account takeover, freeze the account, and don't check any
further rules."
Output: {{"when": {{"all": [{{"fact": "f.mins_since_sim_swap", "op": "lte", "value": 60}}, {{"fact": "counterparty.is_new", "op": "eq", "value": true}}, {{"any": [{{"fact": "event.amount", "op": "gte", "value": 50000}}, {{"fact": "f.out_count_10m", "op": "gte", "value": 1}}]}}]}}, "then": {{"decision": "DECLINE", "reason": "ACCOUNT_TAKEOVER", "freeze": true}}, "stop": true}}

Text: "If the customer has failed to log in 2 or more times in the 45 minutes before this event, and their SIM was
swapped 60 minutes ago or less, hold it for the analysts as an account takeover, and keep checking the rest."
Output: {{"when": {{"all": [{{"fact": "f.failed_logins_45m", "op": "gte", "value": 2}}, {{"fact": "f.mins_since_sim_swap", "op": "lte", "value": 60}}]}}, "then": {{"decision": "HOLD", "reason": "ACCOUNT_TAKEOVER", "freeze": false}}, "stop": false}}

===== RULE LANGUAGE REFERENCE (sections 1.1 to 2, including the full keyword table) =====
{_REF}
"""

_client = None
_cache: dict[str, asyncio.Future] = {}


def _get_client():
    global _client
    if _client is None:
        if not (os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN")):
            return None
        import anthropic
        _client = anthropic.AsyncAnthropic(timeout=LLM_TIMEOUT, max_retries=1)
    return _client


def _extract_json(text: str) -> Any:
    text = text.strip()
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text)
    start = text.find("{")
    end = text.rfind("}")
    if start < 0 or end < 0:
        raise ValueError("no JSON object")
    return json.loads(text[start:end + 1])


def _normalise(rule: dict) -> dict:
    then = rule.get("then", {})
    then.setdefault("freeze", False)
    if then.get("decision") != "DECLINE":
        then["freeze"] = False

    def fix(c):
        if not isinstance(c, dict):
            return c
        for k in ("all", "any"):
            if k in c:
                c[k] = [fix(x) for x in c[k]]
        if "not" in c:
            c["not"] = fix(c["not"])
        if "fact" in c and not is_known_keyword(c["fact"]):
            # Undefined facts read as missing; keep a non-graded name.
            if not c["fact"].startswith("undefined."):
                c["fact"] = "undefined." + c["fact"]
        return c
    rule["when"] = fix(rule.get("when"))
    return rule


_sem = asyncio.Semaphore(int(os.environ.get("NW_LLM_CONCURRENCY", "4")))


async def _llm_compile(text: str) -> dict:
    client = _get_client()
    if client is None:
        raise RuntimeError("no API key")
    last_err = None
    for attempt in range(2):
        try:
            async with _sem:
                resp = await client.messages.create(
                    model=MODEL,
                    max_tokens=8000,
                    system=[{"type": "text", "text": SYSTEM_PROMPT,
                             "cache_control": {"type": "ephemeral", "ttl": "1h"}}],
                    output_config={"effort": EFFORT},
                    messages=[{"role": "user", "content": f"Rule text:\n{text}"}],
                )
            if resp.stop_reason == "refusal":
                raise RuntimeError("refusal")
            out = "".join(b.text for b in resp.content if getattr(b, "type", "") == "text")
            rule = _normalise(_extract_json(out))
            if validate_compiled(rule):
                log.info("compiled by %s: %s -> %s", MODEL, text[:80], json.dumps(rule))
                return rule
            last_err = ValueError(f"invalid compiled rule: {out[:300]}")
        except Exception as e:  # noqa: BLE001 - try again, then fall back
            last_err = e
            log.warning("LLM compile attempt %d failed: %s", attempt + 1, e)
    raise RuntimeError(f"LLM compile failed: {last_err}")


# Pre-compiled texts. Empty in production; the test-suite fills it so tests run offline.
KNOWN: dict = {}


def _parse(text: str):
    from .parser import parse_rule  # deterministic parser
    try:
        rule = parse_rule(text)
    except Exception as e:  # noqa: BLE001
        log.warning("parser error: %s", e)
        return None
    if rule is None:
        return None
    rule = _normalise(rule)
    return rule if validate_compiled(rule) else None


async def _gemini_compile(text: str) -> dict:
    """Optional free alternative: Google Gemini (free API key from aistudio.google.com)."""
    key = os.environ.get("GEMINI_API_KEY")
    if not key:
        raise RuntimeError("no Gemini key")
    import httpx
    body = {
        "systemInstruction": {"parts": [{"text": SYSTEM_PROMPT}]},
        "contents": [{"role": "user", "parts": [{"text": f"Rule text:\n{text}"}]}],
        "generationConfig": {"temperature": 0, "responseMimeType": "application/json"},
    }
    last_err = None
    async with httpx.AsyncClient(timeout=LLM_TIMEOUT) as client:
        for model in GEMINI_MODELS:
            for attempt in range(2):
                try:
                    async with _sem:
                        r = await client.post(
                            f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
                            headers={"x-goog-api-key": key}, json=body)
                    if r.status_code == 404:
                        last_err = RuntimeError(f"model {model} not found")
                        break
                    if r.status_code == 429:
                        last_err = RuntimeError("rate limited")
                        await asyncio.sleep(2)
                        continue
                    r.raise_for_status()
                    data = r.json()
                    out = "".join(p.get("text", "") for p in
                                  data["candidates"][0]["content"]["parts"])
                    rule = _normalise(_extract_json(out))
                    if validate_compiled(rule):
                        log.info("compiled by %s: %s -> %s", model, text[:80], json.dumps(rule))
                        return rule
                    last_err = ValueError(f"invalid compiled rule: {out[:300]}")
                except Exception as e:  # noqa: BLE001
                    last_err = e
                    log.warning("Gemini compile (%s) failed: %s", model, e)
    raise RuntimeError(f"Gemini compile failed: {last_err}")


async def _compile_one(text: str) -> dict:
    """1. the built-in parser (instant, free, only answers when it read every part);
    2. Claude if ANTHROPIC_API_KEY is set; 3. Gemini if GEMINI_API_KEY is set.
    NW_PARSER=fallback asks the model first and keeps the parser as the fallback."""
    if text in KNOWN:
        return json.loads(json.dumps(KNOWN[text]))
    if PARSER_MODE == "first":
        rule = _parse(text)
        if rule is not None:
            log.info("compiled by parser: %s -> %s", text[:80], json.dumps(rule))
            return rule
    for fn in (_llm_compile, _gemini_compile):
        try:
            return await fn(text)
        except Exception as e:  # noqa: BLE001
            log.info("%s unavailable: %s", fn.__name__, e)
    rule = _parse(text) if PARSER_MODE == "fallback" else None
    if rule is None:
        log.error("could not compile rule text: %s", text)
        raise RuntimeError("could not compile rule text")
    return rule


def compile_texts(texts: list[str]) -> list[asyncio.Future]:
    out = []
    loop = asyncio.get_running_loop()
    for t in texts:
        fut = _cache.get(t)
        if fut is None or fut.get_loop() is not loop or (
                fut.done() and (fut.cancelled() or fut.exception() is not None)):
            fut = asyncio.ensure_future(_compile_one(t))
            _cache[t] = fut
        out.append(fut)
    return out


async def warm_up() -> None:
    """Write the system prompt to the prompt cache so the first real compile is fast."""
    client = _get_client()
    if client is None:
        log.info("ANTHROPIC_API_KEY is not set: the built-in parser (and Gemini, if set) compile rules")
        return
    try:
        await client.messages.create(
            model=MODEL, max_tokens=2000,
            system=[{"type": "text", "text": SYSTEM_PROMPT,
                     "cache_control": {"type": "ephemeral", "ttl": "1h"}}],
            output_config={"effort": EFFORT},
            messages=[{"role": "user", "content": "Rule text:\nIf the amount is 1 Taka or more, approve it with no fraud reason, and keep checking the rest."}],
        )
        log.info("prompt cache warmed for %s", MODEL)
    except Exception as e:  # noqa: BLE001
        log.warning("warm-up call failed: %s", e)


async def compile_ruleset(rs: dict) -> dict:
    """Returns {'default': {...}, 'rules': [compiled rules sorted for evaluation]}.

    Raises if any enabled rule cannot be compiled."""
    rules = rs.get("rules") or []
    order = sorted(rules, key=lambda r: (r.get("priority", 0), str(r.get("id", ""))))
    enabled = [r for r in order if r.get("enabled") is True]
    futs = compile_texts([r.get("text", "") for r in enabled])
    results = await asyncio.gather(*futs, return_exceptions=True)
    if results and all(isinstance(c, BaseException) for c in results):
        raise RuntimeError("no rule of the ruleset could be compiled")
    compiled = []
    for src, c in zip(enabled, results):
        if isinstance(c, BaseException):
            # A rule nobody could read is left out; the rest of the ruleset still runs.
            log.error("rule %s left out: %s", src.get("id"), c)
            continue
        compiled.append({"id": src["id"], "when": c["when"], "then": dict(c["then"]),
                         "stop": c["stop"]})
    return {"default": rs.get("default") or {"decision": "APPROVE", "reason": "NONE"},
            "rules": compiled}


def provisional_ruleset(rs: dict) -> dict | None:
    """Parser-only translation of a ruleset (rules it cannot read are left out)."""
    try:
        rules = rs.get("rules") or []
        order = sorted(rules, key=lambda r: (r.get("priority", 0), str(r.get("id", ""))))
        out = []
        for r in order:
            if r.get("enabled") is not True:
                continue
            text = r.get("text", "")
            c = KNOWN.get(text)
            fut = _cache.get(text)
            if c is None and fut is not None and fut.done() and not fut.cancelled() \
                    and fut.exception() is None:
                c = fut.result()
            if c is None:
                c = _parse(text)
            if c is not None:
                out.append({"id": r["id"], "when": c["when"], "then": dict(c["then"]),
                            "stop": c["stop"]})
        return {"default": rs.get("default") or {"decision": "APPROVE", "reason": "NONE"},
                "rules": out}
    except Exception as e:  # noqa: BLE001
        log.warning("provisional ruleset failed: %s", e)
        return None
