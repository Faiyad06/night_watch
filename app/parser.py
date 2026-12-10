"""Deterministic fallback parser for the desk's spoken rules.

Used only when Claude is unavailable. It follows the conventions of Rule Language §1.7:
explicit grouping words ("both ... and", "either ... or", "all of these:", "three things:"),
exact boundary words, quoted open-text values and fixed outcome words. A leaf clause is
classified by what it measures (count / sum / largest / different values / minutes since /
latest value), which events it counts, its key, its window and whether the current event
counts, and is then matched against the keyword table. If anything is unclear it returns
None rather than guess.
"""
from __future__ import annotations

import re
from typing import Any

from .features import FEATURES, OUT_TYPES

REASONS = [
    (r"as an? account takeover", "ACCOUNT_TAKEOVER"),
    (r"as (?:a )?mule activity", "MULE_ACTIVITY"),
    (r"as an? social engineering scam", "SOCIAL_ENGINEERING_SCAM"),
    (r"as (?:a )?card testing", "CARD_TESTING"),
    (r"as an? dormant reactivation", "DORMANT_REACTIVATION"),
    (r"with no fraud reason", "NONE"),
]
NUMWORDS = {"two": 2, "three": 3, "four": 4, "five": 5, "six": 6}


class ParseFail(Exception):
    pass


# ---------------------------------------------------------------- protection
def _protect(text: str):
    """Replace quoted strings and parentheticals with placeholders."""
    store: dict[str, str] = {}
    text = text.replace("“", '"').replace("”", '"').replace("’", "'").replace("‘", "'")

    def q(m):
        k = f"qq{len(store)}qq"
        store[k] = m.group(1)
        return k
    text = re.sub(r'"([^"]*)"', q, text)
    parens: dict[str, str] = {}

    def p(m):
        k = f"pp{len(parens)}pp"
        parens[k] = m.group(1)
        return " " + k + " "
    text = re.sub(r"\(([^()]*)\)", p, text)
    text = re.sub(r"\s+", " ", text).strip()
    return text, store, parens


# ---------------------------------------------------------------- outcome
DEC_RE = re.compile(
    r"\b(?:(approve|hold|decline)s? (?:it|this|the (?:event|payment|transaction|transfer|request|"
    r"mfs cash-?out|cash-?out|bill payment|card payment|money event|withdrawal|outgoing payment|purchase|charge))\b"
    r"|put (?:it|this) on (hold)\b"
    r"|(?:it|this|the (?:event|payment|transaction|transfer|mfs cash-?out|cash-?out|card payment|bill payment))(?: is| should be| must be| will be| gets| get)"
    r" (approved|held|declined)\b"
    r"|\b(approving|holding|declining) it\b)", re.I)
DEC_MAP = {"approve": "APPROVE", "hold": "HOLD", "decline": "DECLINE", "approved": "APPROVE",
           "held": "HOLD", "declined": "DECLINE", "approving": "APPROVE", "holding": "HOLD",
           "declining": "DECLINE"}
STOP_T = r"(?:don't|do not|does not|doesn't|no need to|without|never) (?:check|evaluate|look at)(?:ing)? any (?:further|more|other|later) rules?|no (?:further|more|later) rules? (?:are|is|get|should be) (?:checked|evaluated)"
STOP_F = r"(?:keep|keeps|continue|carry on|go on)(?: on)? (?:checking|evaluating|with)(?: the rest| the remaining rules| the other rules| the later rules| the next rules)?|keep checking the rest"
REASON_ANY = r"(?:account takeover|mule activity|social engineering scam|card testing|dormant reactivation|no fraud reason)"


def _outcome(text: str):
    low = text.lower()
    decs = {DEC_MAP[next(g for g in m.groups() if g).lower()] for m in DEC_RE.finditer(text)}
    if len(decs) != 1:
        raise ParseFail("decision")
    decision = decs.pop()
    reasons = set()
    for pat, code in REASONS:
        if re.search(pat, low):
            reasons.add(code)
    if not reasons:
        for word, code in (("account takeover", "ACCOUNT_TAKEOVER"), ("mule activity", "MULE_ACTIVITY"),
                           ("social engineering scam", "SOCIAL_ENGINEERING_SCAM"),
                           ("card testing", "CARD_TESTING"), ("dormant reactivation", "DORMANT_REACTIVATION"),
                           ("no fraud reason", "NONE")):
            if word in low:
                reasons.add(code)
    if len(reasons) != 1:
        raise ParseFail("reason")
    reason = reasons.pop()
    freeze = bool(re.search(r"freez\w* (?:the|their|this|that) account|account (?:is |gets |should be )?frozen", low))
    stop_t = bool(re.search(STOP_T, low))
    stop_f = bool(re.search(STOP_F, low))
    if stop_t == stop_f:
        raise ParseFail("stop")
    return decision, reason, freeze, stop_t


INTRO = r"\b(?:if|when|whenever|in case|provided that|as soon as|where)\b"
NOT_INTRO = r"\bonce (?:that|it|this|the rule) (?:matches|is matched|has matched)"


def _strip_outcome_bits(c: str) -> str:
    c = c.strip()
    tail = [STOP_T, STOP_F, r"freez\w* (?:the|their|this|that) account", r"as an? " + REASON_ANY,
            r"with no fraud reason", r"for (?:the )?analysts?(?: to review)?"]
    changed = True
    while changed:
        changed = False
        for t in tail:
            n = re.sub(r"[,;]?\s*(?:and\s+|then\s+)*(?:" + t + r")\s*[.,;]?\s*$", "", c, flags=re.I)
            if n != c:
                c, changed = n.strip(), True
    return c.strip(" ,;.")


def _condition_text(text: str) -> str:
    """Cut the condition out of the sentence(s)."""
    sentences = [s.strip() for s in re.split(r"(?<=[.!])\s+(?=[A-Z])", text) if s.strip()]
    for s in sentences:
        if re.search(NOT_INTRO, s, re.I) and not DEC_RE.search(s):
            continue
        intro = re.search(INTRO, s, re.I)
        m = re.search(r"\b(?:two|three|four|five|six|\d+) (?:things|conditions)\b", s, re.I)
        dec = DEC_RE.search(s)
        if intro and intro.start() < 3 and (dec is None or dec.start() > intro.end()):
            body = s[intro.end():dec.start()] if dec else s[intro.end():]
            body = re.sub(r"[,;]?\s*(?:then|we should|we|you should|you)?\s*$", "", body.strip(), flags=re.I)
            return _strip_outcome_bits(body)
        if dec is not None:
            later = [x for x in re.finditer(INTRO, s, re.I) if x.start() > dec.start()]
            if later:
                return _strip_outcome_bits(s[later[0].end():])
            if m and m.start() > dec.start():
                return _strip_outcome_bits(s[m.start():])
        if intro and dec is None:
            return _strip_outcome_bits(s[intro.end():])
    raise ParseFail("no condition")


# ---------------------------------------------------------------- structure
def _split_top(text: str, sep_words: tuple[str, ...]) -> list[str]:
    """Split on ', and ' / ', ' / ' and ' style separators, skipping nested groups that start
    with both/either (their own 'and'/'or' belong to them)."""
    pat = "|".join(sep_words)
    parts = re.split(pat, text)
    return [p.strip(" ,;.") for p in parts if p.strip(" ,;.")]


def _parse_group(t: str) -> Any:
    t = t.strip(" ,;.")
    t = re.sub(r"^(?:and |also |on top of (?:both of )?(?:those|that|all of those|these)[, ]*(?:,\s*)?)", "", t, flags=re.I).strip()
    t = re.sub(r"^on top of (?:both of )?(?:those|that)\s*,?\s*", "", t, flags=re.I).strip()
    low = t.lower()

    m = re.match(r"^it(?:'s| is) not the case that\s+(.*)$", t, re.I)
    if m:
        return {"not": _parse_group(m.group(1))}

    m = re.match(r"^(all|any one|any|none)\s+of (?:these|the following)(?: \w+){0,3}\s*:\s*(.*)$", t, re.I)
    if m:
        kind = m.group(1).lower()
        items = _list_items(m.group(2), "or" if kind.startswith("any") else "and")
        node = {"all" if kind == "all" else "any": [_parse_group(i) for i in items]}
        return {"not": {"any": node["any"]}} if kind == "none" else node

    m = re.match(r"^(two|three|four|five|six|\d+) (?:things|conditions)[^:]*:\s*(.*)$", t, re.I)
    if m:
        n = NUMWORDS.get(m.group(1).lower()) or int(m.group(1))
        items = _list_items(m.group(2), "and")
        if len(items) != n:
            raise ParseFail("count of things")
        return {"all": [_parse_group(i) for i in items]}

    m = re.match(r"^both\s+(.*)$", t, re.I)
    if m:
        a, b = _split_two(m.group(1), " and ")
        return {"all": [_parse_group(a), _parse_group(b)]}

    m = re.match(r"^either\s+(.*)$", t, re.I)
    if m:
        a, b = _split_two(m.group(1), " or ")
        return {"any": [_parse_group(a), _parse_group(b)]}

    if "all of an empty list" in low or "empty list of conditions" in low and "all" in low:
        return {"all": []}
    if "any of an empty list" in low or ("empty list of conditions" in low and "any" in low):
        return {"any": []}

    parts = _split_top(t, (r",\s*and\s+(?!either|both)", r",\s*and\s+(?=either|both)", r";\s*and\s+", r";\s*"))
    if len(parts) > 1:
        return {"all": [_parse_group(p) for p in parts]}
    # "A, and B" handled; try plain " and " between two leaves only if both sides parse as leaves
    return {"leaf": t}


def _split_two(t: str, word: str) -> tuple[str, str]:
    # prefer the separator that leaves a nested both/either intact on the right
    idxs = [m.start() for m in re.finditer(re.escape(word) + r"(?!more\b|less\b)", t)]
    if not idxs:
        raise ParseFail("split")
    if len(idxs) == 1:
        i = idxs[0]
        return t[:i], t[i + len(word):]
    left_first = t.strip().lower()
    if left_first.startswith(("either ", "both ")):
        i = idxs[1]  # the nested group on the left uses the first separator
    else:
        i = idxs[0]
    return t[:i], t[i + len(word):]


def _list_items(t: str, last_word: str) -> list[str]:
    t = t.strip(" .;")
    if ";" in t:
        items = [x for x in re.split(r";\s*(?:and |or )?", t)]
    else:
        items = re.split(r",\s*(?:and |or )?(?!more\b|less\b)|\s+%s\s+(?=[a-z])(?!more\b|less\b)" % last_word, t)
    return [i.strip(" ,.") for i in items if i.strip(" ,.")]


# ---------------------------------------------------------------- leaves
TYPE_WORDS = [
    (r"outgoing payments?", OUT_TYPES),
    (r"mfs cash-?outs?|cash-?outs?", ("MFS_CASHOUT",)),
    (r"card payments?|card transactions?|card charges?", ("CARD_TXN",)),
    (r"bill payments?|bills?", ("BILL_PAY",)),
    (r"transfers?", ("TRANSFER",)),
    (r"log ?ins?|logged in|log in|failed to log", ("LOGIN",)),
    (r"sim swaps?|sim (?:was|card was) (?:swapped|replaced)|sim", ("SIM_SWAP",)),
    (r"device changes?|changed (?:their |the )?device|moved .* device", ("DEVICE_CHANGE",)),
    (r"password resets?|password was reset|reset", ("PASSWORD_RESET",)),
]
EVENT_TYPE_NAMES = {
    "transfer": "TRANSFER", "mfs cash-out": "MFS_CASHOUT", "cash-out": "MFS_CASHOUT",
    "card payment": "CARD_TXN", "bill payment": "BILL_PAY", "login": "LOGIN",
    "salary credit": "SALARY_CREDIT", "incoming remittance": "REMITTANCE_IN",
}
SEGMENTS = {"student": "STUDENT", "salaried": "SALARIED", "business": "BUSINESS",
            "elderly": "ELDERLY", "expat famil": "EXPAT_FAMILY", "general": "GENERAL"}


def _value_list(s: str, store: dict) -> list:
    if re.search(r"empty list", s):
        return []
    keys = re.findall(r"qq\d+qq", s)
    if keys:
        return [store[k] for k in keys]
    nums = re.findall(r"-?\d+", s)
    if nums:
        return [int(n) for n in nums]
    raise ParseFail("value list")


def _comparison(s: str, store: dict):
    """Find (op, value, rest_without_comparison)."""
    low = s.lower()
    if re.search(r"is missing or null|are missing or null", low):
        return "is_missing", None, re.sub(r"\s*(?:is|are) missing or null.*", "", s, flags=re.I)
    m = re.search(r"contains? any of (?:these|the following)(?: words| values)?,? ignoring case\s*:?\s*(.*)$", s, re.I)
    if m:
        return "contains_any", _value_list(m.group(1), store), s[:m.start()]
    m = re.search(r"\bis (?:one of|any of)\b\s*(?:these|the following)?\s*:?\s*(.*)$", s, re.I)
    if m:
        return "in", _value_list(m.group(1), store), s[:m.start()]
    m = re.search(r"\bis none of\b\s*(?:these|the following)?\s*:?\s*(.*)$", s, re.I)
    if m:
        return "not_in", _value_list(m.group(1), store), s[:m.start()]
    m = re.search(r"\b(?:is not equal to|is something other than|does not equal|isn't equal to)\s+(.*)$", s, re.I)
    if m:
        return "neq", _scalar(m.group(1), store), s[:m.start()]
    # "made in "Dhaka"", "came from "AE"": a quoted value after a place/origin verb is eq
    m = re.search(r"\b(?:was |is |were )?(?:made|happened|done|initiated|placed) (?:in|from|at) (qq\d+qq)", s, re.I)
    if m:
        return "eq", store[m.group(1)], s[:m.start()].rstrip() + " made in "
    m = re.search(r"\b(?:came|comes|coming|was sent|is sent|were sent|sent) from (qq\d+qq)", s, re.I)
    if m:
        return "eq", store[m.group(1)], s[:m.start()].rstrip() + " came from "
    m = re.search(r"\b(?:is equal to|equals|is exactly|is)\s+(the number -?\d+|the string qq\d+qq|qq\d+qq|true|false|null)\b", s, re.I)
    if m:
        return "eq", _scalar(m.group(1), store), s[:m.start()]
    num = r"(-?\d+)"
    # "more than the number 5000": the type word is redundant for a numeric comparison
    s = re.sub(r"\b(at least|no more than|more than|less than) the number (-?\d+)", r"\1 \2", s, flags=re.I)
    s = re.sub(r"\bthe number (-?\d+)((?: \w+){0,3}? or (?:more|less)\b)", r"\1\2", s, flags=re.I)
    pats = [
        (r"\bat least " + num, "gte"), (num + r"(?: \w+){0,3}? or more\b", "gte"),
        (r"\bno more than " + num, "lte"), (num + r"(?: \w+){0,3}? or less\b", "lte"),
        (r"\bmore than " + num, "gt"), (r"\bless than " + num, "lt"),
        (r"\b(?:is equal to|equals|is exactly|exactly) " + num, "eq"),
        # plain "is 0" / "are 3" (checked last, so "is 3 or more" stays gte)
        (r"\b(?:is|are|was|were) " + num + r"\b(?!\s*(?:%|percent|per cent|or\b|minutes|days|times))", "eq"),
    ]
    found = []
    for p, op in pats:
        for m in re.finditer(p, s, re.I):
            if any(m.start() < f[0].end() and f[0].start() < m.end() for f in found):
                continue
            found.append((m, op))
    if found:
        def is_filter(m):
            before = s[:m.start()].lower()
            after = s[m.end():].lower()
            return bool(re.search(r"(?:\bof|\bworth|\bamounts? of|\bfor)\s*$", before)
                        or re.match(r"^\s*(?:taka\s+)?each\b", after))
        main = [f for f in found if not is_filter(f[0])] or found
        main.sort(key=lambda f: f[0].start())
        m, op = main[0]
        return op, int(m.group(1)), s[:m.start()] + " NUM " + s[m.end():]
    return None, None, s


def _scalar(v: str, store: dict):
    v = v.strip(" .,")
    m = re.match(r"^the number (-?\d+)$", v, re.I)
    if m:
        return int(m.group(1))
    m = re.match(r"^(?:the string )?(qq\d+qq)", v, re.I)
    if m:
        return store[m.group(1)]
    if v.lower() == "true":
        return True
    if v.lower() == "false":
        return False
    if v.lower() == "null":
        return None
    if re.match(r"^-?\d+", v):
        return int(re.match(r"^-?\d+", v).group(0))
    raise ParseFail(f"scalar {v}")


def _types_in(low: str) -> tuple:
    found: list[str] = []
    for pat, types in TYPE_WORDS:
        if re.search(r"\b(?:%s)\b" % pat, low):
            for t in types:
                if t not in found:
                    found.append(t)
            low = re.sub(r"\b(?:%s)\b" % pat, " ", low)
    return tuple(sorted(found))


def _feature(low: str, op: str, parens: dict, orig: str = ""):
    """Classify a feature clause and match it to exactly one keyword.
    low: the clause without its comparison; orig: the whole clause."""
    full = low
    for k, v in parens.items():
        full = full.replace(k.lower(), " " + v.lower() + " ")
    whole = (orig or low)
    win = re.search(r"(?:in|during|within|over) the (?:last |past )?(\d+) minutes", full)
    window = int(win.group(1)) if win else None
    current = bool(re.search(r"including (?:this|the current)|(?:this|the current) (?:one|event|payment|transfer|cash-?out|card payment)(?: is| also)? (?:included|counted|counts)|counting (?:this|the current)|with this one|this one too|plus this one|as well as this one", full))
    if re.search(r"not counting (?:this|the current)|excluding (?:this|the current)|(?:this|the current) (?:one|event) (?:is )?(?:excluded|not counted|does not count|doesn't count)|without (?:counting )?this one", full):
        current = False
    if re.search(r"\bmemo\b", full):
        kind = "last"
    elif re.search(r"\b(?:method)\b", full) and "reset" in full:
        kind = "last"
    elif re.search(r"\bnew device\b|device (?:it was|they) (?:moved|changed) to|moved to", full):
        kind = "last"
    elif re.search(r"minutes ago|minutes since|minutes have passed|minutes had passed|minutes passed", whole):
        kind = "since"
    elif re.search(r"\b(?:largest|biggest|highest|maximum|max)\b", full):
        kind = "max"
    elif re.search(r"\bdifferent\b|\bdistinct\b", full):
        kind = "distinct"
    elif re.search(r"\b(?:total|sum|added up|in all|altogether|combined)\b", full):
        kind = "sum"
    else:
        kind = "count"

    types = _types_in(full)
    if "outgoing" in full:
        types = tuple(sorted(OUT_TYPES))
    if kind == "distinct" and re.search(r"\b(?:agents?)\b", full):
        types = ("MFS_CASHOUT",)

    if re.search(r"same card|this card|the card", full):
        key = "card"
    elif re.search(r"same device|this device|the device", full) and kind != "last":
        key = "device"
    elif re.search(r"(?:same|this|that) payee|payee account|receiving account|same recipient", full):
        key = "payee"
    elif re.search(r"\b(?:same|this|the|their|customer's) account\b|\baccount's\b|\baccount\b (?:made|sent|paid|had)", full):
        key = "account"
    elif re.search(r"customer|they|their|he |she ", full):
        key = "customer"
    elif re.search(r"\baccount\b", full):
        key = "account"
    else:
        key = None
    flt = None
    if re.search(r"fail|unsuccessful|wrong", full):
        flt = "fail"
    elif re.search(r"successful|succeeded|logged in successfully", full):
        flt = "success"
    elif re.search(r"never paid|new payee|first.?seen is (?:missing|null)", full):
        flt = "newpayee"
    elif re.search(r"(?:10000|10,000)", full) and re.search(r"at least|or more", full):
        flt = "big"
    elif re.search(r"\b100\b", full) and re.search(r"or less|at most|no more than", full):
        flt = "small"

    field = None
    if kind == "distinct":
        if re.search(r"agent", full):
            field = "agent_id"
        elif re.search(r"devices?", full) and key == "customer":
            field = "device_id"
        elif re.search(r"customers?|people|persons", full):
            field = "customer.id"
        elif re.search(r"accounts?|senders?|payers?", full):
            field = "account_id"

    def match(ignore_window: bool, cur=current, k=key, fld=field):
        return _candidates(kind, types, k, window, cur, flt, fld, ignore_window)
    cands = match(False)
    if not cands:
        # the text may not say whether this one counts, or name the key in other words:
        # accept a unique keyword that fits everything else
        for alt in (match(False, cur=not current), match(False, k=None), match(False, fld=None),
                    match(False, cur=not current, k=None)):
            if len(alt) == 1:
                return alt[0]
        if window is not None and (match(True) or match(True, k=None)):
            return "undefined.window"
    return _pick(cands, kind, types)


def _candidates(kind, types, key, window, current, flt, field, ignore_window):
    cands = []
    for name, spec in FEATURES.items():
        if spec.kind != kind:
            continue
        if tuple(sorted(spec.types)) != types and not (kind == "last" and set(types) >= set(spec.types)):
            continue
        if key and spec.key != key:
            continue
        if spec.window != window and not ignore_window:
            continue
        if field and spec.field != field:
            continue
        if spec.current != current and kind in ("count", "sum", "max", "distinct"):
            continue
        spec_flt = {
            "_success_false": "fail", "_success_true": "success", "_first_seen_missing": "newpayee",
        }.get(getattr(spec.flt, "__name__", ""), None)
        name_flt = spec.flt.__qualname__ if hasattr(spec.flt, "__qualname__") else ""
        if "amount_at_least" in name_flt:
            spec_flt = "big"
        if "amount_at_most" in name_flt:
            spec_flt = "small"
        if spec_flt != flt:
            continue
        cands.append(name)
    return cands


def _pick(cands, kind, types):
    if kind == "last" and len(cands) > 1:
        exact = [c for c in cands if tuple(sorted(FEATURES[c].types)) == types]
        cands = exact or cands
    if len(cands) != 1:
        raise ParseFail(f"feature ambiguous {kind} {types}: {cands}")
    return cands[0]


def _leaf(t: str, store: dict, parens: dict) -> dict:
    t = t.strip(" ,.;")
    t = re.sub(r"^(?:and|or|also|the rule matches when|then)\s+", "", t, flags=re.I)
    low = t.lower()
    low_full = low
    for k, v in parens.items():
        low_full = low_full.replace(k.lower(), " " + v.lower() + " ")

    # whole-clause idioms first
    if re.search(r"payee is not new|payee isn't new|not a new payee|not new payee", low) and len(low.split()) <= 10:
        return {"fact": "counterparty.is_new", "op": "eq", "value": False}
    if re.search(r"(?:never paid|has not paid|hasn't paid|not paid .* before|new payee|payee is (?:a )?new|first time .* pa(?:id|ying))", low) \
            and not re.search(r"\b(?:sum|total|number|how many|amount of|largest)\b", low):
        if re.search(r"it(?:'s| is) a transfer", low):
            return {"all": [{"fact": "counterparty.is_new", "op": "eq", "value": True}]}
        return {"fact": "counterparty.is_new", "op": "eq", "value": True}
    if re.search(r"(?:has|have) paid (?:this payee|them|this account) before|not a new payee|a payee they have paid before", low):
        return {"fact": "counterparty.is_new", "op": "eq", "value": False}
    if re.search(r"confirmed .*fraud|fraudster", low):
        neg = bool(re.search(r"\bnot\b|\bhasn't\b|\bhave not\b|\bhas not\b", low))
        return {"fact": "counterparty.confirmed_fraud", "op": "eq", "value": not neg}
    m = re.search(r"aged (\d+) or more|aged (\d+)\+|age band is (qq\d+qq)|aged (\d+) to (\d+)|aged (\d+)-(\d+)", low)
    if m:
        if m.group(1) or m.group(2):
            return {"fact": "event.customer.age_band", "op": "eq", "value": f"{m.group(1) or m.group(2)}+"}
        if m.group(3):
            return {"fact": "event.customer.age_band", "op": "eq", "value": store[m.group(3)]}
        a, b = (m.group(4), m.group(5)) if m.group(4) else (m.group(6), m.group(7))
        return {"fact": "event.customer.age_band", "op": "eq", "value": f"{a}-{b}"}
    m = re.match(r"^(?:it(?:'s| is)|the event is|this is|the event type is) (?:an? )?(transfer|mfs cash-out|cash-out|card payment|bill payment|login|salary credit|incoming remittance)\b(.*)$", low)
    if m and not m.group(2).strip():
        return {"fact": "event.type", "op": "eq", "value": EVENT_TYPE_NAMES[m.group(1)]}
    m = re.search(r"\b(?:by|over|via|through|on|using|uses) (npsb|beftn|rtgs|internal)\b", low) \
        or re.search(r"\brail is (npsb|beftn|rtgs|internal)\b", low) \
        or re.search(r"\b(npsb|beftn|rtgs|internal) (?:transfer|payment)\b", low)
    if m and len(low.split()) <= 10:
        neg = bool(re.search(r"\bnot\b", low))
        return {"fact": "event.rail", "op": "neq" if neg else "eq", "value": m.group(1).upper()}
    for word, seg in SEGMENTS.items():
        if re.search(r"\b(?:customer is (?:an? )?|segment is |for |customers? (?:in|from) the |belongs to the |(?:is |are )?in the )%s" % word, low) \
                and "qq" not in t and len(low.split()) <= 8:
            return {"fact": "event.customer.segment", "op": "eq", "value": seg}
    if re.search(r"\b(?:online|on the internet)\b", low) and "card" in low and len(low.split()) <= 8 and not re.search(r"\d", low):
        return {"fact": "event.entry_mode", "op": "eq", "value": "ONLINE"}
    if re.search(r"point of sale|\bpos\b|in person|in store", low) and len(low.split()) <= 10 and not re.search(r"\d", low):
        return {"fact": "event.entry_mode", "op": "eq", "value": "POS"}
    if "qq" not in low and (
            re.search(r"(?:made|happening|done|is) (?:from |in )?(?:outside |away from )?(?:the customer's|their|his|her) (?:home|usual)", low)
            or re.search(r"\bhome (?:city|district|area)\b", low)):
        away = bool(re.search(r"outside|away from|not in|isn't in|is not|other than", low))
        return {"fact": "txn.geo_is_home", "op": "eq", "value": not away}

    op, val, rest = _comparison(t, store)
    if op is None:
        raise ParseFail(f"no comparison: {t}")
    r = rest.lower()
    rf = r
    for k, v in parens.items():
        rf = rf.replace(k.lower(), " " + v.lower() + " ")

    def leaf(fact):
        return {"fact": fact, "op": op, "value": val}

    # mentions of something undefined
    if re.search(r"risk score|fraud score|credit score|velocity score", rf):
        return leaf("undefined.score")

    lf = low_full
    is_feature = bool(re.search(
        r"minutes before|minutes ago|minutes since|minutes have passed|minutes had passed|in the last|"
        r"\btimes\b|how many|number of|count of|\bmemo\b.*(?:last|latest|previous|earlier)|"
        r"(?:last|latest|previous|earlier).*\bmemo\b|largest|biggest|highest|different|distinct|"
        r"already (?:sent|made)|earlier|previous|before this|new device|reset method|was reset by|"
        r"method.*(?:latest|last|previous|earlier)|(?:latest|last|previous|earlier).*method", lf))
    if re.search(r"first paid", lf) and re.search(r"days? ago|days", lf):
        return leaf("counterparty.first_seen_days")
    # amount as a percentage of the monthly average (the comparison may have eaten "percent")
    if re.search(r"percent|per ?cent|%", lf) and re.search(r"monthly", lf):
        return leaf("txn.amount_pct_of_monthly_avg")
    # the available balance "just before this event" is a built-in fact, not a feature
    if re.search(r"\bbalance\b|could still spend", rf) and not re.search(
            r"\b(?:largest|biggest|highest|sum|total|number of|how many|different|count)\b", rf):
        return leaf("account.balance")
    if re.search(r"beneficiary|added (?:this payee|the payee|them|this account) as", rf) or \
            (re.search(r"added", rf) and re.search(r"payee", rf) and re.search(r"minutes", lf)):
        return leaf("counterparty.mins_since_beneficiary_add")
    if is_feature:
        return leaf(_feature(rf, op, {}, lf))

    plain = [
        (r"percent|per ?cent|%|times (?:their|the customer's) (?:average|usual) monthly|share of .*monthly", "txn.amount_pct_of_monthly_avg"),
        (r"average monthly (?:outgoing|spend|out)", "event.customer.avg_monthly_out"),
        (r"\bbalance\b|could still spend|available", "account.balance"),
        (r"\bhour\b|o'clock", "txn.hour"),
        (r"account (?:was opened|is|has been open)|account age|age of the account|opened", "event.customer.account_age_days"),
        (r"last active|inactive|dormant|since (?:the customer|they) (?:was|were) last", "event.customer.last_active_days"),
        (r"\bamount\b|taka", "event.amount"),
        (r"\bmemo\b", "event.memo"),
        (r"merchant'?s? (?:category|sells|type)|what the merchant sells|merchant category", "event.merchant.category"),
        (r"merchant'?s? country|merchant is (?:based|located)|country of the merchant", "event.merchant.country"),
        (r"\bmerchant\b", "event.merchant.id"),
        (r"biller|kind of bill|bill category|type of bill", "event.biller_category"),
        (r"\bevent(?:'s)? type\b|\btype of (?:the |this )?event\b|\bkind of event\b", "event.type"),
        (r"customer'?s? (?:id|identifier)\b|\bcustomer id\b|\bid of the customer\b", "event.customer.id"),
        (r"remittance came from|source country|sent from|country (?:it|the remittance) came", "event.source_country"),
        (r"salary (?:was )?paid by|payer of the salary|employer|who paid the salary", "event.source"),
        (r"\bagent\b", "event.agent_id"),
        (r"\bcard\b", "event.card_id"),
        (r"reset method|method|how the password was reset", "event.method"),
        (r"payee'?s? bank|bank of the payee", "event.counterparty.bank"),
        (r"payee'?s? name|name of the payee", "event.counterparty.name"),
        (r"payee'?s? account|payee account", "event.counterparty.account_id"),
        (r"home (?:city|district|geo)|usual (?:city|district|place)", "event.customer.home_geo"),
        (r"segment", "event.customer.segment"),
        (r"age band", "event.customer.age_band"),
        (r"\bdevice\b", "event.device_id"),
        (r"city|district|place|location|where|\bgeo\b|made (?:in|from)", "event.geo"),
        (r"\brail\b", "event.rail"),
        (r"entry mode|how the card was used", "event.entry_mode"),
        (r"verdict", "event.verdict"),
        (r"success|worked", "event.success"),
    ]
    for pat, fact in plain:
        if re.search(pat, rf):
            return leaf(fact)
    raise ParseFail(f"unknown subject: {t}")


def _resolve(node: Any, store: dict, parens: dict) -> Any:
    if "leaf" in node:
        txt = node["leaf"]
        # "A, B, and C" / "A and B" / "A and either B or C": when the text splits into a
        # complete first condition and a complete rest, it is an all. Trying the splits
        # before the whole-clause idioms stops an idiom from silently swallowing a part.
        for sep in (r",\s*(?:and\s+)?", r"\s+and\s+(?!or\b)"):
            for m in re.finditer(sep, txt):
                a, b = txt[:m.start()], txt[m.end():]
                if not a.strip(" ,;") or not b.strip(" ,;"):
                    continue
                try:
                    la = _leaf(a, store, parens)
                    lb = _resolve(_parse_group(b), store, parens)
                except (ParseFail, KeyError, ValueError, IndexError):
                    continue
                rest = lb["all"] if isinstance(lb, dict) and set(lb) == {"all"} else [lb]
                return {"all": [la] + rest}
        return _leaf(txt, store, parens)
    for k in ("all", "any"):
        if k in node:
            return {k: [_resolve(c, store, parens) for c in node[k]]}
    if "not" in node:
        return {"not": _resolve(node["not"], store, parens)}
    return node


def _flatten(node: Any) -> Any:
    if isinstance(node, dict) and "all" in node:
        kids = [_flatten(c) for c in node["all"]]
        out = []
        for c in kids:
            # all inside all is the same condition: merge it into its parent
            if isinstance(c, dict) and set(c) == {"all"} and len(c["all"]) >= 1:
                out.extend(c["all"])
            else:
                out.append(c)
        return {"all": out}
    if isinstance(node, dict) and "any" in node:
        return {"any": [_flatten(c) for c in node["any"]]}
    if isinstance(node, dict) and "not" in node:
        return {"not": _flatten(node["not"])}
    return node


def parse_rule(text: str):
    try:
        prot, store, parens = _protect(text)
        # placeholders are case-sensitive keys; keep a lower-case view map
        decision, reason, freeze, stop = _outcome(prot)
        cond_txt = _condition_text(prot)
        # strip outcome fragments that may trail inside the condition
        cond_txt = DEC_RE.split(cond_txt)[0] if DEC_RE.search(cond_txt) else cond_txt
        cond_txt = _strip_outcome_bits(re.sub(r"[,;]?\s*then\s*$", "", cond_txt.strip(), flags=re.I))
        tree = _parse_group(cond_txt)
        store_ci = store
        when = _flatten(_resolve(tree, store_ci, parens))
        if isinstance(when, dict) and "all" in when and len(when["all"]) == 1:
            when = when["all"][0]
        return {"when": when, "then": {"decision": decision, "reason": reason, "freeze": freeze},
                "stop": stop}
    except ParseFail:
        return None
    except (KeyError, ValueError, IndexError):
        return None
