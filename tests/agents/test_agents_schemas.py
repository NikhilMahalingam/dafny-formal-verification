import json

import pytest

from dafny_agents.agents.base import ResponseParseError, parse_response
from dafny_agents.agents.schemas import (
    PROGRAM_MAX_BYTES,
    CorrectorResponse,
    Diagnosis,
    ProverResponse,
    TranslatorResponse,
)

MODELS = (TranslatorResponse, ProverResponse, CorrectorResponse)


@pytest.mark.parametrize("model", MODELS)
def test_each_example_round_trips_through_parse_response(model):
    parsed = parse_response(model.EXAMPLE, model)
    assert parsed.program.startswith("method SumUpTo")
    assert isinstance(json.loads(model.EXAMPLE), dict)


@pytest.mark.parametrize("model", MODELS)
def test_json_schema_is_available(model):
    schema = model.model_json_schema()
    assert schema["additionalProperties"] is False
    assert "program" in schema["properties"]


def test_missing_field_is_reported_by_name():
    with pytest.raises(ResponseParseError, match=r"assumptions: Field required"):
        parse_response(json.dumps({"program": "method M() {}"}), TranslatorResponse)


def test_extra_field_is_rejected():
    reply = json.dumps({"program": "method M() {}", "notes": "n", "extra": 1})
    with pytest.raises(ResponseParseError, match=r"extra: Extra inputs are not permitted"):
        parse_response(reply, ProverResponse)


def test_wrong_enum_value_is_rejected_readably():
    reply = json.dumps({"diagnosis": "typo", "explanation": "e", "program": "method M() {}"})
    with pytest.raises(ResponseParseError, match=r"diagnosis: Input should be"):
        parse_response(reply, CorrectorResponse)


def test_program_is_none_only_for_contract_suspect():
    suspect = parse_response(json.dumps({"diagnosis": "contract_suspect", "explanation": "e"}),
                             CorrectorResponse)
    assert suspect.diagnosis is Diagnosis.CONTRACT_SUSPECT and suspect.program is None
    with_program = parse_response(json.dumps(
        {"diagnosis": "contract_suspect", "explanation": "e", "program": "method M() {}"}),
        CorrectorResponse)
    assert with_program.program == "method M() {}\n"
    for diagnosis in ("implementation_bug", "missing_proof_annotation", "both"):
        with pytest.raises(ResponseParseError, match="program is required unless diagnosis"):
            parse_response(json.dumps({"diagnosis": diagnosis, "explanation": "e", "program": None}),
                           CorrectorResponse)


def test_surrounding_fence_and_program_fence_are_stripped():
    inner = {"program": "```dafny\nmethod M() {}\n```", "notes": "none"}
    reply = "```json\n" + json.dumps(inner) + "\n```"
    parsed = parse_response(reply, ProverResponse)
    assert parsed.program == "method M() {}\n"


def test_fenced_but_empty_program_is_rejected():
    with pytest.raises(ResponseParseError, match="program: Value error, program is empty"):
        parse_response(json.dumps({"program": "```dafny\n\n```", "notes": ""}), ProverResponse)


def test_program_over_32_kb_is_rejected_after_fence_stripping():
    at_limit = "x" * PROGRAM_MAX_BYTES
    assert parse_response(json.dumps({"program": f"```\n{at_limit}\n```", "notes": ""}),
                          ProverResponse).program == at_limit + "\n"
    with pytest.raises(ResponseParseError, match="limit is 32768 bytes") as error:
        parse_response(json.dumps({"program": "é" * (PROGRAM_MAX_BYTES // 2 + 1), "notes": ""}),
                       ProverResponse)
    assert "é" not in str(error.value)


@pytest.mark.parametrize(("reply", "fragment"), [
    ("not json at all", "not valid json"),
    ("{\"program\": ", "not valid json"),
    ("[1, 2]", "one json object"),
    ("\"text\"", "one json object"),
    ("[" * 100_000 + "]" * 100_000, "json"),
])
def test_malformed_json_gives_a_short_message(reply, fragment):
    with pytest.raises(ResponseParseError, match=fragment) as error:
        parse_response(reply, TranslatorResponse)
    assert len(str(error.value)) < 200


def test_errors_never_echo_the_payload_and_are_capped():
    secret_value = "PAYLOAD-" * 1000
    reply = json.dumps({"program": 12345, "assumptions": secret_value,
                        **{f"extra_{index}": secret_value for index in range(20)}})
    with pytest.raises(ResponseParseError) as error:
        parse_response(reply, TranslatorResponse)
    message = str(error.value)
    assert "PAYLOAD" not in message
    assert "more problems" in message
    assert len(message) < 1000
