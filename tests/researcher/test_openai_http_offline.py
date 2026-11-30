"""HTTP mechanics with in-memory doubles only; never network or a real API key."""

import socket

import pytest
from pydantic import SecretStr

from trading_lab_agents.context import ResearchError
from trading_lab_agents.openai_http import OpenAIHTTPTransport
from trading_lab_agents.openai_researcher import (
    ENVELOPE_LIMIT,
    OpenAIResearchConfig,
    OpenAIResearcherProvider,
)


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def denied(*args, **kwargs):
        pytest.fail("NETWORK_FORBIDDEN")

    monkeypatch.setattr(socket.socket, "connect", denied)


class MemoryConnection:
    def __init__(self, *, raw=b"{}", status=200, failure=None):
        self.raw, self.status, self.failure = raw, status, failure
        self.closed, self.request_data, self.read_limit = False, None, None

    def request(self, *args, **kwargs):
        self.request_data = args, kwargs
        if self.failure:
            raise self.failure

    def getresponse(self):
        return self

    def read(self, limit):
        self.read_limit = limit
        return self.raw[:limit]

    def close(self):
        self.closed = True


def make(connection):
    def factory(host, *, timeout):
        assert host == "api.openai.com" and timeout == 12
        return connection

    return OpenAIHTTPTransport(SecretStr("sk-offline-fixture-key-000"), connection_factory=factory)


@pytest.mark.parametrize("status", [200, 401, 403, 429, 500, 302])
def test_single_post_fixed_endpoint_no_retries_or_redirects(status):
    memory = MemoryConnection(status=status)
    transport = make(memory)
    assert transport.post(b"{}", timeout_seconds=12) == (status, b"{}")
    assert transport.send_attempts == 1 and transport.response_received and memory.closed
    assert memory.request_data[0] == ("POST", "/v1/responses")
    assert memory.request_data[1]["headers"]["Authorization"].startswith("Bearer ")
    assert memory.read_limit == ENVELOPE_LIMIT + 1
    assert "sk-offline-fixture-key-000" not in repr(transport)


@pytest.mark.parametrize(
    "failure,expected",
    [(TimeoutError("sensitive"), TimeoutError), (OSError("sensitive"), ResearchError)],
)
def test_connection_error_diagnostic_and_cleanup(failure, expected):
    memory = MemoryConnection(failure=failure)
    transport = make(memory)
    with pytest.raises(expected) as caught:
        transport.post(b"{}", timeout_seconds=12)
    assert "sensitive" not in str(caught.value) and memory.closed
    assert transport.send_attempts == 1 and not transport.response_received


def test_response_limit_and_secret_cleanup():
    for raw in (b"x" * (ENVELOPE_LIMIT + 1), b"sk-offline-fixture-key-000"):
        memory = MemoryConnection(raw=raw)
        with pytest.raises(ResearchError):
            make(memory).post(b"{}", timeout_seconds=12)
        assert memory.closed


def test_transport_cannot_be_enabled_in_integrated_researcher():
    memory = MemoryConnection()
    config = OpenAIResearchConfig(model="gpt-fixture", model_revision="offline-v1")
    with pytest.raises(ResearchError, match="OFFLINE_OPENAI_COMPONENTS_REQUIRED"):
        OpenAIResearcherProvider(config, make(memory))
    assert memory.request_data is None


def test_missing_credentials_or_factory_is_not_discovered():
    with pytest.raises(TypeError):
        OpenAIHTTPTransport(SecretStr("fixture"))
    with pytest.raises(ResearchError):
        OpenAIHTTPTransport(SecretStr("invalid\r\nvalue"), connection_factory=object)
