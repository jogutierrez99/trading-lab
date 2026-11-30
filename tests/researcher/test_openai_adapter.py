"""5.9C-A: all Responses packets are synthetic; sockets are forbidden."""

import json
import socket
from concurrent.futures import ThreadPoolExecutor

import pytest
from pydantic import SecretStr, ValidationError

from trading_lab_agents import CatalogContext, QuantResearcher, ReceiptBook
from trading_lab_agents.context import ResearchError
from trading_lab_agents.models import ResearchHypothesis
from trading_lab_agents.openai_researcher import (
    ENVELOPE_LIMIT,
    OfflineResponsesTransport,
    OpenAIResearchConfig,
    OpenAIResearcherProvider,
    credentials_from_environment,
    response_schema,
)
from trading_lab_catalog.verification import parse
from trading_lab_orchestration.contracts import canonical


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("NETWORK_FORBIDDEN_IN_OFFLINE_TEST")

    monkeypatch.setattr(socket.socket, "connect", forbidden)


def config(**changes):
    return OpenAIResearchConfig(
        model="gpt-offline-fixture-2026-11-30", model_revision="offline-fixture-v1", **changes
    )


def provider(*, raw=None, status=200, scenario="valid", credentials=None):
    transport = OfflineResponsesTransport(raw, status=status, scenario=scenario)
    return OpenAIResearcherProvider(config(), transport, credentials=credentials), transport


def test_valid_wire_and_strict_result(exercise, request_data, documents):
    adapter, transport = provider()
    result, *_ = exercise(adapter, request_data(), documents)
    assert result["status"] == "COMPLETE", result
    ResearchHypothesis.model_validate(result["hypothesis"])
    wire = parse(transport.last_body)
    assert wire["model"] == config().model
    assert wire["tools"] == [] and wire["store"] is False and wire["stream"] is False
    assert wire["truncation"] == "disabled" and transport.last_timeout == 30
    assert wire["text"]["format"]["strict"] is True
    assert result["hypothesis"]["candidates"][0]["verification_status"] == "DECLARED"
    assert result["receipt"]["provider_metadata"]["observation"]["usage"]["output_tokens"] == 200
    assert result["receipt"]["provider_metadata"]["billing"].startswith("UNKNOWN")
    assert adapter.calls == transport.calls == 1


@pytest.mark.parametrize(
    "raw",
    [b"{", b"[]", b'{"model":1,"model":2}', b'{"usage":NaN}', b"x" * (ENVELOPE_LIMIT + 1)],
    ids=["json", "array", "duplicate", "nan", "large"],
)
def test_invalid_envelope(exercise, request_data, documents, raw):
    adapter, transport = provider(raw=raw)
    result, *_ = exercise(adapter, request_data(), documents)
    assert result["status"] == "BLOCKED" and result["hypothesis"] is None
    assert transport.calls == 1


@pytest.mark.parametrize(
    "status,code",
    [
        (401, "AUTHENTICATION"),
        (403, "AUTHORIZATION"),
        (429, "RATE_LIMIT"),
        (500, "SERVER_ERROR"),
        (503, "SERVER_ERROR"),
    ],
)
def test_http_errors(exercise, request_data, documents, status, code):
    adapter, transport = provider(raw=b"private provider diagnostic", status=status)
    result, *_ = exercise(adapter, request_data(), documents)
    assert result["error_code"] == "OPENAI_" + code
    assert "private provider diagnostic" not in canonical(result)
    assert transport.calls == 1


def test_timeout_not_retried(exercise, request_data, documents):
    adapter, transport = provider(scenario="timeout")
    result, agent, *_ = exercise(adapter, request_data(), documents)
    assert result["status"] == "UNKNOWN" and result["error_code"] == "PROVIDER_TIMEOUT"
    assert agent.run(canonical(request_data()).encode(), documents=documents) == result
    assert transport.calls == 1


def test_interruption_not_retried(exercise, request_data, documents):
    adapter, transport = provider(scenario="interrupted")
    book = ReceiptBook()
    with pytest.raises(KeyboardInterrupt):
        exercise(adapter, request_data(), documents, book=book)
    replacement, second = provider(scenario="interrupted")
    replay, *_ = exercise(replacement, request_data(), documents, book=book)
    assert replay["status"] == "UNKNOWN" and transport.calls == 1 and second.calls == 0
    assert replay["receipt"]["simulated_invocations"] == 1
    assert replay["receipt"]["provider_metadata"]["observation"]["state"] == "UNKNOWN_INTERRUPTION"


def test_transport_failure_is_uncertain(exercise, request_data, documents):
    adapter, transport = provider(scenario="error")
    result, *_ = exercise(adapter, request_data(), documents)
    assert result["hypothesis"] is None and result["error_code"] == "OPENAI_TRANSPORT_UNCERTAIN"
    assert result["receipt"]["provider_metadata"]["observation"]["state"] == "UNKNOWN_TRANSPORT"
    assert transport.calls == 1


@pytest.fixture
def valid_envelope(exercise, request_data, documents):
    adapter, transport = provider()
    result, *_ = exercise(adapter, request_data(), documents)
    assert transport.calls == 1 and result["status"] == "COMPLETE"
    return {
        "id": "resp_fixture",
        "model": config().model,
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
                "content": [{"type": "output_text", "text": canonical(result["hypothesis"])}],
            }
        ],
    }


@pytest.mark.parametrize(
    "change,code",
    [
        ("missing", "OPENAI_RESPONSE_INVALID"),
        ("incomplete", "OPENAI_RESPONSE_INCOMPLETE"),
        ("model", "OPENAI_MODEL_OR_TIER_MISMATCH"),
        ("tool", "OPENAI_UNEXPECTED_OUTPUT"),
        ("refusal", "OPENAI_UNEXPECTED_OUTPUT"),
        ("usage", "OPENAI_USAGE_INVALID"),
        ("missing_field", "OPENAI_RESPONSE_INVALID"),
        ("operational", "OPENAI_RESPONSE_INVALID"),
        ("oversize", "OPENAI_RESPONSE_INVALID"),
    ],
)
def test_response_rejections(exercise, request_data, documents, valid_envelope, change, code):
    value = valid_envelope
    if change == "missing":
        value.pop("output")
    elif change == "incomplete":
        value["status"] = "incomplete"
    elif change == "model":
        value["model"] = "other-model"
    elif change == "tool":
        value["output"][0]["type"] = "function_call"
    elif change == "refusal":
        value["output"][0]["content"][0]["type"] = "refusal"
    elif change == "usage":
        value["usage"]["output_tokens"] = True
    else:
        item = value["output"][0]["content"][0]
        proposal = json.loads(item["text"])
        if change == "missing_field":
            proposal.pop("status")
        elif change == "operational":
            proposal["GRANT"] = {"RUN": True, "SEND": True, "TRADE": True}
        else:
            proposal["notes"] = "x" * 33000
        item["text"] = canonical(proposal)
    adapter, _ = provider(raw=canonical(value).encode())
    result, *_ = exercise(adapter, request_data(), documents)
    assert result["hypothesis"] is None and result["error_code"] == code, result


def test_unknown_usage_not_zero(exercise, request_data, documents, valid_envelope):
    valid_envelope["usage"] = None
    adapter, _ = provider(raw=canonical(valid_envelope).encode())
    result, *_ = exercise(adapter, request_data(), documents)
    assert result["status"] == "COMPLETE"
    assert result["receipt"]["provider_metadata"]["observation"]["usage"] is None


def test_secret_not_logged_or_persisted(exercise, request_data, documents, valid_envelope):
    secret = "sk-synthetic-never-a-real-key-001"
    credentials = credentials_from_environment({"OPENAI_API_KEY": secret})
    valid_envelope["output"][0]["content"][0]["text"] = secret
    adapter, _ = provider(raw=canonical(valid_envelope).encode(), credentials=credentials)
    result, _, _, book = exercise(adapter, request_data(), documents)
    assert result["error_code"] == "CREDENTIAL_CONTENT_FORBIDDEN"
    assert secret not in canonical(result) + canonical(book.export("req_01")) + repr(
        adapter
    ) + repr(credentials)


def test_known_credential_blocked_before_memory_admission(exercise, request_data, documents):
    secret = "privatefixturevalue012345"
    adapter, transport = provider(credentials=SecretStr(secret))
    book = ReceiptBook()
    result, *_ = exercise(
        adapter, request_data(objective="Do not transmit " + secret), documents, book=book
    )
    assert result["status"] == "BLOCKED" and transport.calls == 0
    assert secret not in canonical(result)
    with pytest.raises(ResearchError, match="NOT_FOUND"):
        book.export("req_01")


def test_env_does_not_enable_real_or_choose_default():
    with pytest.raises(ResearchError):
        OpenAIResearchConfig.from_environment({})
    with pytest.raises(ResearchError, match="REAL_RESEARCH_DISABLED"):
        OpenAIResearchConfig.from_environment({"TL_RESEARCH_OPENAI_MODE": "REAL"})
    with pytest.raises(ValidationError):
        config(mode="REAL")
    with pytest.raises(ResearchError):
        OpenAIResearcherProvider(config(), object())
    assert (
        OpenAIResearchConfig.from_environment(
            {
                "TL_RESEARCH_OPENAI_MODEL": config().model,
                "TL_RESEARCH_OPENAI_REVISION": config().model_revision,
                "OPENAI_API_KEY": "not-loaded-by-config",
            }
        )
        == config()
    )


def test_invalid_source_types_block_before_admission(exercise, request_data):
    adapter, transport = provider()
    result, *_ = exercise(adapter, request_data(), (object(),))
    assert result["status"] == "BLOCKED" and result["error_code"] == "SOURCE_INVALID"
    assert transport.calls == 0


def test_schema_required_closed_objects():
    def visit(value):
        if isinstance(value, dict):
            if value.get("type") == "object":
                assert value["additionalProperties"] is False
                assert set(value["required"]) == set(value["properties"])
            for item in value.values():
                visit(item)
        elif isinstance(value, list):
            for item in value:
                visit(item)

    visit(response_schema())


def test_concurrent_duplicate_one_call(catalogue, tmp_path, request_data, documents):
    adapter, transport = provider()
    book = ReceiptBook()
    agent = QuantResearcher(CatalogContext(catalogue[0].path, fixture_root=tmp_path), adapter, book)
    raw = canonical(request_data()).encode()
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: agent.run(raw, documents=documents), range(2)))
    assert results[0] == results[1] and transport.calls == 1


def test_config_change_conflicts(exercise, request_data, documents):
    first, _ = provider()
    _, _, context, book = exercise(first, request_data(), documents)
    other = OpenAIResearcherProvider(config(timeout_seconds=20), OfflineResponsesTransport())
    result, *_ = exercise(other, request_data(), documents, context=context, book=book)
    assert result["status"] == "CONFLICT" and other.calls == 0


@pytest.mark.parametrize(
    "change,code",
    [
        ("reference", "INVENTED_REFERENCE"),
        ("limitation", "LIMITATION_DROPPED"),
        ("claim", "UNSUPPORTED_CLAIM"),
    ],
)
def test_shared_scientific_gates(exercise, request_data, documents, valid_envelope, change, code):
    item = valid_envelope["output"][0]["content"][0]
    proposal = parse(item["text"])
    candidate = proposal["candidates"][0]
    if change == "reference":
        candidate["source_ids"] = ["invented_source"]
    elif change == "limitation":
        candidate["limitations"] = ["Generic uncertainty"]
    else:
        candidate["statement"] = "Independent OOS validated; guaranteed future profit"
    item["text"] = canonical(proposal)
    adapter, _ = provider(raw=canonical(valid_envelope).encode())
    result, *_ = exercise(adapter, request_data(), documents)
    assert result["status"] == "BLOCKED" and result["hypothesis"] is None
    assert result["error_code"] == code
