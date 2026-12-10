"""The Claude compile path, with a fake client (no network)."""
import json
import types

import pytest

from app import compiler

GOOD = {"when": {"all": [{"fact": "f.failed_logins_45m", "op": "gte", "value": 2},
                         {"fact": "risk_score", "op": "gt", "value": 5}]},
        "then": {"decision": "HOLD", "reason": "ACCOUNT_TAKEOVER"}, "stop": False}


class FakeMessages:
    def __init__(self, outputs):
        self.outputs = list(outputs)
        self.calls = []

    async def create(self, **kw):
        self.calls.append(kw)
        text = self.outputs.pop(0)
        return types.SimpleNamespace(stop_reason="end_turn",
                                     content=[types.SimpleNamespace(type="thinking", thinking=""),
                                              types.SimpleNamespace(type="text", text=text)])


@pytest.mark.asyncio
async def test_llm_path(monkeypatch):
    fake = types.SimpleNamespace(messages=FakeMessages(["not json", "```json\n" + json.dumps(GOOD) + "\n```"]))
    monkeypatch.setattr(compiler, "_get_client", lambda: fake)
    monkeypatch.setattr(compiler, "PARSER_MODE", "off")
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    rule = await compiler._compile_one("some unique rule text 123")
    assert rule["then"] == {"decision": "HOLD", "reason": "ACCOUNT_TAKEOVER", "freeze": False}
    assert rule["when"]["all"][1]["fact"] == "undefined.risk_score"
    call = fake.messages.calls[0]
    assert call["model"] == compiler.MODEL and call["system"][0]["cache_control"]["type"] == "ephemeral"
