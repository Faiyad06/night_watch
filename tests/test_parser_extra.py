"""More desk-style wordings (outcome first/last, comma lists, nested groups, every feature
said in other words) with the exact compiled rule each must give."""
import json
import pathlib

import pytest

from app.parser import parse_rule

CASES = json.loads((pathlib.Path(__file__).parent / "parser_cases_extra.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize("text,expected", CASES)
def test_extra_desk_wordings(text, expected):
    assert parse_rule(text) == expected
