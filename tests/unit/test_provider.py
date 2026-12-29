"""extract_json salvage paths: code fences, prose, thinking-model preambles."""

import pytest
from pydantic import BaseModel

from faro.llm.provider import SchemaFailure, extract_json, validate_or_raise


class Out(BaseModel):
    value: str


def test_plain_json():
    assert extract_json('{"value": "x"}') == '{"value": "x"}'


def test_code_fence():
    assert extract_json('```json\n{"value": "x"}\n```') == '{"value": "x"}'


def test_prose_wrapping():
    assert extract_json('Sure! Here it is: {"value": "x"} Hope that helps.') == '{"value": "x"}'


def test_closed_think_block_stripped():
    raw = '<think>The user wants {"maybe": 1}... reasoning</think>\n{"value": "x"}'
    assert extract_json(raw) == '{"value": "x"}'


def test_unclosed_think_block_truncated_reasoning():
    raw = 'preamble <think>endless reasoning that never closes {"trap": 1}'
    with pytest.raises(SchemaFailure):
        validate_or_raise(Out, raw)  # no salvageable JSON → schema failure, not a crash


def test_validate_or_raise_roundtrip():
    out = validate_or_raise(Out, '<think>hmm</think>```json\n{"value": "ok"}\n```')
    assert out.value == "ok"
