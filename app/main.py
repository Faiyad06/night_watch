"""Night Watch: real-time fraud rule engine for Byte City Bank.

GET  /health  -> {"status":"ok"}
POST /decide  -> one decision per event (see README)
"""
from __future__ import annotations

import asyncio
import json
from contextlib import asynccontextmanager
import logging
import os

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from .compiler import warm_up
from .engine import Bank
from .validation import ValidationError, validate_event

logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"),
                    format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("nightwatch")

bank = Bank()


async def keep_awake() -> None:
    """Free hosting tiers (Render) sleep after ~15 idle minutes, and a sleeping service
    would miss the 8 s limit. Ping our own public URL every 10 minutes to stay awake."""
    url = os.environ.get("KEEPALIVE_URL") or os.environ.get("RENDER_EXTERNAL_URL")
    if not url:
        return
    import httpx
    async with httpx.AsyncClient(timeout=10) as client:
        while True:
            await asyncio.sleep(600)
            try:
                await client.get(url.rstrip("/") + "/health")
            except Exception as e:  # noqa: BLE001
                log.warning("keep-alive ping failed: %s", e)


@asynccontextmanager
async def lifespan(_app):
    tasks = [asyncio.ensure_future(warm_up()), asyncio.ensure_future(keep_awake())]
    yield
    for t in tasks:
        t.cancel()


app = FastAPI(title="Night Watch", docs_url=None, redoc_url=None, lifespan=lifespan)


@app.api_route("/health", methods=["GET", "HEAD"])
async def health():
    return {"status": "ok"}


@app.get("/")
async def root():
    return {"service": "Night Watch", "status": "ok"}


@app.post("/decide")
async def decide(request: Request):
    raw = await request.body()
    try:
        ev = json.loads(raw)
    except (ValueError, UnicodeDecodeError):
        return JSONResponse({"error": "MALFORMED_JSON"}, status_code=400)
    try:
        validate_event(ev)
        status, body = await bank.handle(ev)
    except ValidationError as e:
        return JSONResponse({"error": e.code}, status_code=e.status)
    except Exception:  # noqa: BLE001
        log.exception("unexpected error")
        return JSONResponse({"decision": "ACK", "reason_codes": ["NONE"],
                             "matched_rules": [], "actions": []}, status_code=200)
    return JSONResponse(body, status_code=status)
