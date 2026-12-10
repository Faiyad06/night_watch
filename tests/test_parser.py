"""The deterministic fallback parser on Night 0's texts and on texts written in the desk's style."""
import json

import pytest

from app.parser import parse_rule
from tests.parser_cases import CASES

NIGHT0 = json.load(open("tests/night0_rules.json", encoding="utf-8"))


@pytest.mark.parametrize("text", list(NIGHT0))
def test_night0_texts(text):
    assert parse_rule(text) == NIGHT0[text]


@pytest.mark.parametrize("text,expected", [c for c in CASES if c[1] is not None])
def test_desk_style_texts(text, expected):
    assert parse_rule(text) == expected
