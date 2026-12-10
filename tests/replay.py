"""Replay a Night file (Night_Watch_Night_0.json format) against a running service
and compare every response with the expected status and body.

usage: python tests/replay.py [BASE_URL] [night.json ...]
"""
import asyncio
import json
import sys
import uuid

import httpx

GRADED = ["decision", "reason_codes", "matched_rules", "actions", "balance_after", "facts"]


def compare(exp_status, exp_body, status, body):
    errs = []
    if status != exp_status:
        errs.append(f"status {status} != {exp_status}")
    if "error" in exp_body:
        if body.get("error") != exp_body["error"]:
            errs.append(f"error {body.get('error')} != {exp_body['error']}")
        return errs
    for k in GRADED:
        if k not in exp_body:
            continue
        if k == "facts":
            for fk, fv in exp_body["facts"].items():
                got = (body.get("facts") or {}).get(fk, "<absent>")
                if got != fv or type(got) is not type(fv):
                    errs.append(f"facts.{fk} {got!r} != {fv!r}")
        elif body.get(k) != exp_body[k]:
            errs.append(f"{k} {body.get(k)!r} != {exp_body[k]!r}")
    return errs


async def run_night(client, base, path):
    night = json.load(open(path))
    sid = f"T-{uuid.uuid4().hex[:8]}"
    dels = night["deliveries"]
    results = [None] * len(dels)

    async def send(i, delay=0.0):
        await asyncio.sleep(delay)
        ev = dict(dels[i]["event"])
        ev["session_id"] = sid
        r = await client.post(f"{base}/decide", json=ev)
        try:
            body = r.json()
        except ValueError:
            body = {}
        results[i] = (r.status_code, body)

    i = 0
    while i < len(dels):
        w = dels[i].get("wave")
        if w == "seq" or w is None:
            await send(i)
            i += 1
            continue
        j = i
        blk = dels[i].get("block")
        while j < len(dels) and dels[j].get("wave") == w and dels[j].get("block") == blk:
            j += 1
        await asyncio.gather(*(send(k, 0.02 * (k - i)) for k in range(i, j)))
        i = j

    fails = 0
    for d, res in zip(dels, results):
        errs = compare(d["status"], d["body"], *res)
        if errs:
            fails += 1
            print(f"  seq {d['event'].get('seq')} {d['event'].get('type')}: " + "; ".join(errs))
    print(f"{path}: {len(dels) - fails}/{len(dels)} deliveries fully correct")
    return fails


async def main():
    base = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000"
    paths = sys.argv[2:] or ["tests/night0.json"]
    async with httpx.AsyncClient(timeout=10) as client:
        total = 0
        for p in paths:
            total += await run_night(client, base, p)
    sys.exit(1 if total else 0)


if __name__ == "__main__":
    asyncio.run(main())
