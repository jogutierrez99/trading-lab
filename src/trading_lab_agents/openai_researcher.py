"""Responses API wire adapter. 5.9C-A admits only an explicit offline transport.

No SDK import, environment scan, credential discovery, network or paid fallback.
The existing live audit transport is deliberately not enabled by this component.
"""

from collections.abc import Mapping
from copy import deepcopy
from threading import Lock
from typing import Literal, Protocol

from pydantic import Field, SecretStr

from trading_lab_catalog.read_models import public_data
from trading_lab_catalog.verification import parse, sha
from trading_lab_orchestration.contracts import canonical

from .context import ResearchError
from .models import INPUT_LIMIT, OUTPUT_LIMIT, Contract, ResearchHypothesis, decode, identity
from .provider import FakeProvider

ADAPTER_VERSION = "TLAgents.openai-researcher/1.1"
ENDPOINT = "https://api.openai.com/v1/responses"
WIRE_LIMIT = 128 * 1024
ENVELOPE_LIMIT = 64 * 1024


class OpenAIResearchConfig(Contract):
    model: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$")
    model_revision: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$")
    timeout_seconds: int = Field(default=30, ge=1, le=60)
    max_output_tokens: int = Field(default=2048, ge=128, le=4096)
    mode: Literal["OFFLINE"] = "OFFLINE"

    @classmethod
    def from_environment(cls, env: Mapping[str, str]):
        """Caller supplies its environment; only named non-secret fields are read."""
        if env.get("TL_RESEARCH_OPENAI_MODE", "OFFLINE") != "OFFLINE":
            raise ResearchError("REAL_RESEARCH_DISABLED_5_9C_A")
        try:
            return cls(
                model=env["TL_RESEARCH_OPENAI_MODEL"],
                model_revision=env["TL_RESEARCH_OPENAI_REVISION"],
                timeout_seconds=int(env.get("TL_RESEARCH_OPENAI_TIMEOUT", "30")),
                max_output_tokens=int(env.get("TL_RESEARCH_OPENAI_OUTPUT_TOKENS", "2048")),
            )
        except (KeyError, ValueError):
            raise ResearchError("OPENAI_RESEARCH_CONFIGURATION_INVALID") from None


def credentials_from_environment(env: Mapping[str, str]) -> SecretStr:
    """Explicit opt-in resolver for a future host, never called by offline execution."""
    value = env.get("OPENAI_API_KEY")
    if not value or len(value) > 512 or any(c.isspace() for c in value):
        raise ResearchError("OPENAI_CREDENTIALS_UNAVAILABLE")
    return SecretStr(value)


def response_schema() -> dict:
    """Structural API schema; full historical bounds remain mandatory locally."""
    schema = deepcopy(ResearchHypothesis.model_json_schema())

    def visit(value):
        if isinstance(value, dict):
            for key in (
                "default",
                "title",
                "minLength",
                "maxLength",
                "pattern",
                "minimum",
                "maximum",
                "minItems",
                "maxItems",
            ):
                value.pop(key, None)
            if "const" in value:
                value["enum"] = [value.pop("const")]
            if value.get("type") == "object":
                value["additionalProperties"] = False
                value["required"] = list(value.get("properties", {}))
            for item in value.values():
                visit(item)
        elif isinstance(value, list):
            for item in value:
                visit(item)

    visit(schema)
    return schema


class ResponsesTransport(Protocol):
    """Trusted dependency; future network admission needs a separately reviewed host."""

    def post(self, body: bytes, *, timeout_seconds: int) -> tuple[int, bytes]: ...


class OfflineResponsesTransport:
    """Deterministic Responses-shaped fixture, without sockets or API credentials."""

    def __init__(self, response: bytes | None = None, *, status=200, scenario="valid"):
        if response is not None and type(response) is not bytes:
            raise TypeError("OFFLINE_RESPONSE_BYTES_REQUIRED")
        if type(status) is not int or not 100 <= status <= 599:
            raise ValueError("INVALID_OFFLINE_STATUS")
        if scenario not in {"valid", "timeout", "interrupted", "error"}:
            raise ValueError("INVALID_OFFLINE_SCENARIO")
        self._response, self._status, self._scenario = response, status, scenario
        self._calls, self._lock = 0, Lock()
        self.last_body = None
        self.last_timeout = None

    @property
    def fingerprint(self):
        return identity(
            "OfflineResponsesFixture",
            {
                "response_sha256": sha(self._response) if self._response is not None else None,
                "status": self._status,
                "scenario": self._scenario,
            },
        )

    @property
    def calls(self):
        with self._lock:
            return self._calls

    def post(self, body, *, timeout_seconds):
        with self._lock:
            self._calls += 1
            self.last_body, self.last_timeout = bytes(body), timeout_seconds
        if self._scenario == "timeout":
            raise TimeoutError("OFFLINE_TIMEOUT")
        if self._scenario == "interrupted":
            raise KeyboardInterrupt("OFFLINE_INTERRUPTION")
        if self._scenario == "error":
            raise OSError("OFFLINE_TRANSPORT_FAILURE")
        if self._response is not None:
            return self._status, self._response
        wire = parse(body)
        proposal = FakeProvider().respond(wire["input"].encode()).decode()
        return self._status, canonical(
            {
                "id": "resp_offline_01",
                "model": wire["model"],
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
                        "content": [{"type": "output_text", "text": proposal}],
                    }
                ],
            }
        ).encode()


class OpenAIResearcherProvider:
    """Wire encoder/parser for OpenAI; operational network admission remains closed.

    Exact offline dependencies prevent an environment switch or arbitrary injected
    callable from silently enabling real effects through the integrated Researcher.
    """

    version = ADAPTER_VERSION

    def __init__(self, config, transport, *, credentials: SecretStr | None = None):
        if (
            type(config) is not OpenAIResearchConfig
            or type(transport) is not OfflineResponsesTransport
        ):
            raise ResearchError("OFFLINE_OPENAI_COMPONENTS_REQUIRED")
        if credentials is not None and type(credentials) is not SecretStr:
            raise TypeError("SECRET_CREDENTIAL_REQUIRED")
        self.config = OpenAIResearchConfig.model_validate(config.model_dump())
        public_identity = {"model": self.config.model, "revision": self.config.model_revision}
        if public_data(public_identity) != public_identity:
            raise ResearchError("PRIVATE_PROVIDER_CONFIGURATION")
        self._transport, self._credentials = transport, credentials
        self.check_private_bytes(canonical(self.config.model_dump()).encode())
        self.check_private_value(self.config.model_dump())
        self._calls = 0
        self._invocation_lock = Lock()
        self._frozen_context_sha = None
        self._observation = {"state": "NOT_INVOKED", "usage": None}
        self.metadata()  # Reject a known credential colliding with safe public metadata.

    def __repr__(self):
        return "OpenAIResearcherProvider(OFFLINE; credentials=REDACTED)"

    @property
    def calls(self):
        return self._transport.calls

    def freeze_context(self, fingerprint):
        from pydantic import TypeAdapter

        from .models import SHA

        TypeAdapter(SHA).validate_python(fingerprint, strict=True)
        if self._frozen_context_sha not in (None, fingerprint):
            raise ResearchError("FROZEN_RESEARCH_CONTEXT_CHANGED")
        self._frozen_context_sha = fingerprint

    @property
    def fingerprint(self):
        return identity(
            "OpenAIResearcherAdapter",
            {
                "version": self.version,
                "config": self.config.model_dump(),
                "transport": self._transport.fingerprint,
                "schema_sha256": sha(canonical(response_schema()).encode()),
            },
        )

    def metadata(self):
        metadata = {
            "adapter_version": self.version,
            "provider": "openai",
            "execution": "OFFLINE_NO_NETWORK",
            "endpoint": ENDPOINT,
            "configured_model": self.config.model,
            "model_revision": self.config.model_revision,
            "configuration_sha256": self.fingerprint,
            "observation": parse(canonical(self._observation)),
            "billing": "UNKNOWN_UNTIL_INDEPENDENT_RECONCILIATION",
            "real_cost_bound": "NOT_ACCREDITED_REAL_EXECUTION_BLOCKED",
        }
        self.check_private_value(metadata)
        return metadata

    def check_private_bytes(self, raw):
        if self._credentials and self._credentials.get_secret_value().encode() in raw:
            raise ResearchError("CREDENTIAL_CONTENT_FORBIDDEN")

    def check_private_value(self, value):
        """Check decoded JSON/typed values, including keys, without rewriting them.

        Only existing strict decoders interpret JSON. Strings are never recursively
        unescaped or parsed here; each recognised contract layer is checked by its
        caller after decoding. Original-byte checks remain an additional defence.
        """
        if not self._credentials:
            return
        secret = self._credentials.get_secret_value()
        pending = [value]
        while pending:
            item = pending.pop()
            if isinstance(item, str):
                if secret in item:
                    raise ResearchError("CREDENTIAL_CONTENT_FORBIDDEN")
            elif isinstance(item, dict):
                pending.extend(item.keys())
                pending.extend(item.values())
            elif isinstance(item, (list, tuple)):
                pending.extend(item)

    def respond(self, packet: bytes) -> bytes:
        if type(packet) is not bytes or len(packet) > INPUT_LIMIT:
            raise ResearchError("CONTEXT_LIMIT_EXCEEDED")
        self.check_private_bytes(packet)
        if self._frozen_context_sha is not None and sha(packet) != self._frozen_context_sha:
            raise ResearchError("FROZEN_RESEARCH_CONTEXT_CHANGED")
        data = parse(packet)
        self.check_private_value(data)
        if data.get("mode") != "SIMULATED" or data.get("tools") != []:
            raise ResearchError("REAL_RESEARCH_DISABLED_5_9C_A")
        if public_data(data) != data:
            raise ResearchError("PRIVATE_PROVIDER_CONTEXT")
        from .researcher import SYSTEM_INSTRUCTIONS

        if data.get("instructions") != SYSTEM_INSTRUCTIONS:
            raise ResearchError("RESEARCH_INSTRUCTIONS_CHANGED")
        body = canonical(
            {
                "model": self.config.model,
                "instructions": SYSTEM_INSTRUCTIONS,
                "input": packet.decode(),
                "store": False,
                "stream": False,
                "service_tier": "default",
                "truncation": "disabled",
                "tools": [],
                "max_output_tokens": self.config.max_output_tokens,
                "text": {
                    "format": {
                        "type": "json_schema",
                        "name": "research_hypothesis",
                        "strict": True,
                        "schema": response_schema(),
                    }
                },
            }
        ).encode()
        if len(body) > WIRE_LIMIT:
            raise ResearchError("OPENAI_WIRE_INPUT_LIMIT")
        with self._invocation_lock:
            if self._calls:
                raise ResearchError("OPENAI_INVOCATION_ALREADY_ATTEMPTED")
            self._observation = {"state": "INVOCATION_INTENT", "usage": None}
            self._calls += 1
        try:
            status, raw = self._transport.post(body, timeout_seconds=self.config.timeout_seconds)
        except TimeoutError:
            self._observation["state"] = "UNKNOWN_TIMEOUT"
            raise TimeoutError("PROVIDER_TIMEOUT") from None
        except KeyboardInterrupt:
            self._observation["state"] = "UNKNOWN_INTERRUPTION"
            raise
        except OSError:
            self._observation["state"] = "UNKNOWN_TRANSPORT"
            raise ResearchError("OPENAI_TRANSPORT_UNCERTAIN") from None
        return self._decode_response(status, raw)

    def _decode_response(self, status, raw, *, check_private_value=None):
        private = check_private_value or self.check_private_value
        self._observation["state"] = "RESPONSE_RECEIVED"
        self._observation["http_status"] = status
        if status != 200:
            codes = {401: "AUTHENTICATION", 403: "AUTHORIZATION", 429: "RATE_LIMIT"}
            raise ResearchError(
                "OPENAI_" + codes.get(status, "SERVER_ERROR" if status >= 500 else "HTTP_ERROR")
            )
        if type(raw) is not bytes or len(raw) > ENVELOPE_LIMIT:
            raise ResearchError("OPENAI_RESPONSE_LIMIT")
        self.check_private_bytes(raw)
        if check_private_value is not None:
            private(raw.decode("utf-8"))
        self._observation["envelope_sha256"] = sha(raw)
        try:
            response = parse(raw)
            # Check before assigning any decoded field to persistent observations.
            private(response)
            if not isinstance(response, dict):
                raise ValueError()
            if (
                response.get("model") != self.config.model
                or response.get("service_tier") != "default"
            ):
                raise ResearchError("OPENAI_MODEL_OR_TIER_MISMATCH")
            if (
                response.get("status") != "completed"
                or response.get("error") is not None
                or response.get("incomplete_details") is not None
            ):
                raise ResearchError("OPENAI_RESPONSE_INCOMPLETE")
            output = response["output"]
            if type(output) is not list or len(output) != 1:
                raise ResearchError("OPENAI_UNEXPECTED_OUTPUT")
            message = output[0]
            content = message["content"]
            if (
                message["type"] != "message"
                or message["role"] != "assistant"
                or message.get("status") != "completed"
                or len(content) != 1
                or content[0]["type"] != "output_text"
            ):
                raise ResearchError("OPENAI_UNEXPECTED_OUTPUT")
            text = content[0]["text"]
            if type(text) is not str:
                raise ValueError()
            proposal = text.encode()
            parsed = decode(proposal, ResearchHypothesis, OUTPUT_LIMIT)
            # output_text is itself a recognised JSON contract, not an opaque
            # string. An inner Unicode escape becomes visible only at this layer.
            private(parsed.model_dump(mode="json"))
            if public_data(parsed.model_dump(mode="json")) != parsed.model_dump(mode="json"):
                raise ResearchError("PRIVATE_RESPONSE_CONTEXT")
            usage = response.get("usage")
            if usage is not None:
                inp, out = usage["input_tokens"], usage["output_tokens"]
                if (
                    type(inp) is not int
                    or type(out) is not int
                    or not 0 <= inp <= 1_000_000
                    or not 0 <= out <= self.config.max_output_tokens
                ):
                    raise ResearchError("OPENAI_USAGE_INVALID")
                if type(usage.get("total_tokens")) is not int or usage["total_tokens"] != inp + out:
                    raise ResearchError("OPENAI_USAGE_INVALID")
                self._observation["usage"] = {
                    "input_tokens": inp,
                    "output_tokens": out,
                    "scope": "OFFLINE_FIXTURE_NOT_REAL_BILLING",
                }
            self._observation["model"] = response["model"]
            from pydantic import TypeAdapter

            from .models import ID

            self._observation["response_id"] = TypeAdapter(ID).validate_python(
                response["id"], strict=True
            )
            self._observation["state"] = "OUTPUT_VALIDATED"
            return proposal
        except (KeyError, TypeError, ValueError, RecursionError) as exc:
            if isinstance(exc, ResearchError):
                raise
            raise ResearchError("OPENAI_RESPONSE_INVALID") from None
