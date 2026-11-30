"""F01: known credentials cannot cross decoded JSON or typed receipt boundaries."""

import json
import socket

import pytest
from pydantic import SecretStr

from tests.researcher.test_openai_adapter import config
from tests.researcher.test_openai_adapter import valid_envelope as valid_envelope
from trading_lab_agents import CatalogContext, QuantResearcher, ReceiptBook
from trading_lab_agents.context import ResearchError
from trading_lab_agents.openai_researcher import OfflineResponsesTransport, OpenAIResearcherProvider
from trading_lab_catalog.verification import parse
from trading_lab_orchestration.contracts import canonical

CANARY = "sk-F01-SYNTHETIC-NEVER-A-REAL-KEY-012345"
ENCODINGS = ("literal", "one", "many", "upper", "spaced")


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def denied(*args, **kwargs):
        pytest.fail("NETWORK_FORBIDDEN_F01")

    monkeypatch.setattr(socket.socket, "connect", denied)


def encoded(value, style):
    text = json.dumps(value, indent=2) if style == "spaced" else canonical(value)
    if style != "literal":
        if style in {"one", "spaced"}:
            replacement = "\\u0073" + CANARY[1:]
        else:
            replacement = "".join(
                "\\u" + format(ord(char), "04X" if style == "upper" else "04x") for char in CANARY
            )
        text = text.replace(CANARY, replacement)
    raw = text.encode()
    if style != "literal":
        assert CANARY.encode() not in raw
    return raw


def envelope(hypothesis, model):
    return {
        "id": "resp_f01_safe_001",
        "model": model,
        "status": "completed",
        "service_tier": "default",
        "error": None,
        "incomplete_details": None,
        "usage": {"input_tokens": 100, "output_tokens": 200, "total_tokens": 300},
        "output": [
            {
                "type": "message",
                "role": "assistant",
                "status": "completed",
                "content": [{"type": "output_text", "text": canonical(hypothesis)}],
            }
        ],
    }


def adapter(raw=None, *, secret=CANARY, scenario="valid"):
    transport = OfflineResponsesTransport(raw, scenario=scenario)
    provider = OpenAIResearcherProvider(config(), transport, credentials=SecretStr(secret))
    return provider, transport


def safe(value, secret=CANARY):
    """Inspect persisted JSON values and the book's recognised hex byte fields."""
    assert secret not in canonical(value), "KNOWN_CREDENTIAL_PERSISTED"
    if isinstance(value, dict):
        for key in ("request_hex", "context_hex", "response_hex"):
            if value.get(key):
                assert secret.encode() not in bytes.fromhex(value[key]), "PRIVATE_BYTES_PERSISTED"


def blocked(result, book):
    assert result["status"] == "BLOCKED" and result["hypothesis"] is None
    assert result["error_code"] == "CREDENTIAL_CONTENT_FORBIDDEN"
    assert result["receipt"]["simulated_invocations"] == 1
    metadata = result["receipt"]["provider_metadata"]
    assert metadata["observation"]["state"] == "RESPONSE_RECEIVED"
    assert "response_id" not in metadata["observation"]
    assert metadata["observation"]["usage"] is None
    safe(result)
    safe(metadata)
    safe(book.export("req_01"))


@pytest.mark.parametrize("style", ENCODINGS)
def test_f01_a01_decoded_response_id_rejected_before_receipt(
    exercise, request_data, documents, valid_envelope, capsys, style
):
    valid_envelope["id"] = CANARY
    raw = encoded(valid_envelope, style)
    assert parse(raw)["id"] == CANARY
    provider, transport = adapter(raw)
    result, _, _, book = exercise(provider, request_data(), documents)
    blocked(result, book)
    assert transport.calls == 1
    assert CANARY not in repr(provider) + str(capsys.readouterr())


@pytest.mark.parametrize(
    "field", ["message_id", "metadata_value", "metadata_key", "usage_detail", "model", "error"]
)
def test_f01_all_decoded_envelope_text_is_checked(
    exercise, request_data, documents, valid_envelope, field
):
    if field == "message_id":
        valid_envelope["output"][0]["id"] = CANARY
    elif field == "metadata_value":
        valid_envelope["metadata"] = {"nested": [{"value": CANARY}]}
    elif field == "metadata_key":
        valid_envelope["metadata"] = {CANARY: "fixture"}
    elif field == "usage_detail":
        valid_envelope["usage"]["fixture_detail"] = [CANARY]
    elif field == "model":
        valid_envelope["model"] = CANARY
    else:
        valid_envelope["error"] = {"message": CANARY}
    provider, _ = adapter(encoded(valid_envelope, "many"))
    result, _, _, book = exercise(provider, request_data(), documents)
    blocked(result, book)


@pytest.mark.parametrize("field", ["notes", "candidate_statement"])
def test_f01_inner_typed_contract_is_checked_after_its_own_decode(
    exercise, request_data, documents, valid_envelope, field
):
    text = valid_envelope["output"][0]["content"][0]
    proposal = parse(text["text"])
    if field == "notes":
        proposal["notes"] = CANARY
    else:
        proposal["candidates"][0]["statement"] = CANARY
    text["text"] = encoded(proposal, "many").decode()
    raw = canonical(valid_envelope).encode()
    assert (
        CANARY.encode() not in raw and CANARY not in parse(raw)["output"][0]["content"][0]["text"]
    )
    provider, _ = adapter(raw)
    result, _, _, book = exercise(provider, request_data(), documents)
    blocked(result, book)


def test_f01_legitimate_metadata_and_response_id_preserved(
    exercise, request_data, documents, valid_envelope
):
    valid_envelope["id"] = "resp_f01_legitimate_001"
    provider, _ = adapter(canonical(valid_envelope).encode())
    result, _, _, book = exercise(provider, request_data(), documents)
    assert result["status"] == "COMPLETE"
    observation = result["receipt"]["provider_metadata"]["observation"]
    assert observation["response_id"] == "resp_f01_legitimate_001"
    assert observation["model"] == config().model and observation["usage"]["output_tokens"] == 200
    safe(result)
    safe(book.export("req_01"))


def test_f01_near_match_does_not_redact_or_reject_legitimate_values(
    exercise, request_data, documents, valid_envelope
):
    known = "f01canaryvalue00001"
    valid_envelope["id"] = "resp_f01canaryvalue00002"
    provider, _ = adapter(canonical(valid_envelope).encode(), secret=known)
    result, _, _, book = exercise(provider, request_data(), documents)
    assert result["status"] == "COMPLETE"
    assert (
        result["receipt"]["provider_metadata"]["observation"]["response_id"] == valid_envelope["id"]
    )
    safe(book.export("req_01"), known)


def test_f01_credential_colliding_with_fixed_metadata_rejected_at_construction(capsys):
    transport = OfflineResponsesTransport()
    with pytest.raises(ResearchError, match="CREDENTIAL_CONTENT_FORBIDDEN") as caught:
        OpenAIResearcherProvider(config(), transport, credentials=SecretStr("openai"))
    assert "openai" not in str(caught.value) + str(capsys.readouterr())
    assert transport.calls == 0


@pytest.mark.parametrize("field", ["objective", "request_id"])
def test_f01_decoded_request_is_checked_before_book_admission(
    catalogue, tmp_path, request_data, documents, field
):
    known = "f01canaryvalue00001"
    payload = request_data(**{field: known})
    raw = canonical(payload).replace(known, "\\u0066" + known[1:]).encode()
    assert known.encode() not in raw
    provider, transport = adapter(secret=known)
    book = ReceiptBook()
    agent = QuantResearcher(
        CatalogContext(catalogue[0].path, fixture_root=tmp_path), provider, book
    )
    result = agent.run(raw, documents=documents)
    assert result["status"] == "BLOCKED" and result["error_code"] == "CREDENTIAL_CONTENT_FORBIDDEN"
    assert result["receipt"]["request_id"] is None and transport.calls == 0
    safe(result, known)
    with pytest.raises(ResearchError, match="NOT_FOUND"):
        book.export(payload["request_id"])


def test_f01_blocked_memory_replay_new_instance_has_no_new_invocation(
    exercise, request_data, documents, valid_envelope
):
    valid_envelope["id"] = CANARY
    raw = encoded(valid_envelope, "one")
    first, _ = adapter(raw)
    result, _, context, book = exercise(first, request_data(), documents)
    snapshot = book.export("req_01")
    second, transport = adapter(raw)
    replay, *_ = exercise(second, request_data(), documents, context=context, book=book)
    assert replay == result and book.export("req_01") == snapshot and transport.calls == 0
    blocked(replay, book)


@pytest.mark.parametrize("scenario", ["timeout", "interrupted"])
def test_f01_uncertain_memory_outcomes_do_not_resend_or_emit_credentials(
    catalogue, tmp_path, request_data, documents, scenario
):
    provider, _ = adapter(scenario=scenario)
    book = ReceiptBook()
    context = CatalogContext(catalogue[0].path, fixture_root=tmp_path)
    agent = QuantResearcher(context, provider, book)
    raw = canonical(request_data()).encode()
    if scenario == "interrupted":
        with pytest.raises(KeyboardInterrupt):
            agent.run(raw, documents=documents)
    else:
        assert agent.run(raw, documents=documents)["status"] == "UNKNOWN"
    second, transport = adapter(scenario=scenario)
    result = QuantResearcher(context, second, book).run(raw, documents=documents)
    assert result["status"] == "UNKNOWN" and transport.calls == 0
    assert result["receipt"]["simulated_invocations"] == 1
    safe(result)
    safe(book.export("req_01"))
