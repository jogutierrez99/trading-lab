"""Closed B4-C Responses circuit. Only exact in-memory transports are admitted.

No credentials, sockets, environment resolution or operational dispatch live here.
The host must explicitly create and verify each durable permit in OperationalAuthority.
"""

import os
import sqlite3
from uuid import uuid4

from trading_lab_agents.models import OUTPUT_LIMIT, ResearchHypothesis, ResearchRequest, decode
from trading_lab_agents.openai_researcher import response_schema
from trading_lab_agents.researcher import SYSTEM_INSTRUCTIONS, validate_proposal
from trading_lab_catalog.verification import parse, sha

from .agent_store import safe_path
from .contracts import canonical
from .real_cost import calculate
from .real_permits import CountOnlyPermit, GenerateOncePermit, RealCostBound

MODEL = "gpt-5.4-mini-2026-03-17"
ORIGIN = "https://api.openai.com"
COUNT_PATH = "/v1/responses/input_tokens"
GENERATE_PATH = "/v1/responses"
ENVELOPE_LIMIT = 256 * 1024
TRANSPORT_POLICY = {
    "tls_verified": True,
    "follow_redirects": False,
    "automatic_retries": 0,
    "timeout_seconds": 30,
}


def reference_guidance(request: ResearchRequest) -> str:
    """Derive permitted identities from the request, never from model output."""
    if type(request) is not ResearchRequest:
        raise TypeError("RESEARCH_REQUEST_REQUIRED")
    catalog = [r.model_dump(mode="json") for r in request.catalog_context]
    source_ids = [r.reference_id for r in request.source_refs]
    return (
        "catalog_refs may contain only exact references in ResearchRequest.catalog_context "
        "and the accredited catalogue capture. If the catalogue is empty, return "
        "catalog_refs=[]. Never turn synthetic data, source IDs or evidence IDs into "
        "catalogue references. source_ids and evidence_ids must come only from "
        "ResearchRequest.source_refs. Do not invent identifiers, metrics, profitability "
        "or catalogue properties. Preserve risks, limitations and falsification.\n"
        + canonical({"catalog_context": catalog, "source_ids": source_ids})
    )


def freeze_responses_body(packet: dict, request: ResearchRequest, *, max_output_tokens: int):
    """Build the exact COUNT projection and GENERATE body for later host review."""
    if type(packet) is not dict or packet.get("request") != request.model_dump(mode="json"):
        raise ValueError("SCIENTIFIC_CONTEXT_MISMATCH")
    if type(max_output_tokens) is not int or not 128 <= max_output_tokens <= 1200:
        raise ValueError("OUTPUT_LIMIT_INVALID")
    instructions = SYSTEM_INSTRUCTIONS + reference_guidance(request)
    packet = dict(packet, instructions=instructions)
    projection = {
        "model": MODEL,
        "instructions": instructions,
        "input": canonical(packet),
        "text": {
            "format": {
                "type": "json_schema",
                "name": "research_hypothesis",
                "strict": True,
                "schema": response_schema(),
            }
        },
        "reasoning": {"effort": "none"},
        "tools": [],
    }
    body = dict(
        projection,
        max_output_tokens=max_output_tokens,
        store=False,
        stream=False,
        background=False,
        service_tier="default",
        truncation="disabled",
    )
    return canonical(projection).encode(), canonical(body).encode()


class ClosedCountTransport:
    """A deterministic fixture with no network primitives or credential fields."""

    def __init__(self, response: bytes, *, status=200, failure=None, provider_request_id=None):
        if type(response) is not bytes or type(status) is not int:
            raise TypeError("CLOSED_TRANSPORT_FIXTURE_REQUIRED")
        self.response, self.status, self.failure = response, status, failure
        self.provider_request_id = provider_request_id
        self.calls = 0
        self.last = None

    def send(self, *, method, origin, path, body, headers, timeout_seconds):
        self.calls += 1
        self.last = (method, origin, path, sha(body), dict(headers), timeout_seconds)
        if self.failure == "timeout":
            raise TimeoutError("OFFLINE_COUNT_TIMEOUT")
        if self.failure == "connection":
            raise OSError("OFFLINE_COUNT_CONNECTION")
        return self.status, self.response, self.provider_request_id


class ClosedGenerateTransport(ClosedCountTransport):
    """Separate type prevents a COUNT fixture being substituted for GENERATE."""


class OperationalResponses:
    """B4-C simulated wiring; opening a real workspace never grants dispatch."""

    def __init__(self, authority, *, known_test_secrets=()):
        from .operational_authority import OperationalAuthority

        if type(authority) is not OperationalAuthority:
            raise TypeError("OPERATIONAL_AUTHORITY_REQUIRED")
        if not authority.workspace.synthetic_test_only:
            raise ValueError("REAL_RESPONSES_DISPATCH_CLOSED")
        if type(known_test_secrets) not in (tuple, list) or not all(
            type(s) is str and s for s in known_test_secrets
        ):
            raise ValueError("KNOWN_TEST_SECRETS_INVALID")
        self.authority = authority
        self.workspace = authority.workspace
        self._secrets = tuple(known_test_secrets)

    def _private(self, value):
        pending = [value]
        while pending:
            item = pending.pop()
            if isinstance(item, str) and any(secret in item for secret in self._secrets):
                raise ValueError("PRIVATE_RESPONSE_CONTENT")
            if isinstance(item, dict):
                pending.extend(item.keys())
                pending.extend(item.values())
            elif isinstance(item, (list, tuple)):
                pending.extend(item)

    def _capture(self, permit_id, phase, raw, *, authorized_max):
        if (
            type(raw) is not bytes
            or type(authorized_max) is not int
            or len(raw) > min(authorized_max, ENVELOPE_LIMIT)
        ):
            raise ValueError("RESPONSE_BYTES_LIMIT")
        self._private(raw.decode("utf-8"))
        # A malformed or contaminated JSON value is never written as raw evidence.
        parsed = parse(raw)
        self._private(parsed)
        if phase == "GENERATE" and type(parsed) is dict:
            for message in parsed.get("output", []):
                if type(message) is not dict:
                    continue
                for content in message.get("content", []):
                    if type(content) is dict and content.get("type") == "output_text":
                        inner = parse(content["text"])
                        self._private(inner)
        if phase == "GENERATE":
            return sha(raw)
        return self._archive(permit_id, phase, raw)

    def _archive(self, permit_id, phase, raw):
        """Write an auxiliary copy; GENERATE authority lives exclusively in SQLite."""
        folder = safe_path(self.workspace.root, self.workspace.root / "scientific-evidence")
        folder.mkdir(exist_ok=True)
        digest = sha(raw)
        target = safe_path(folder, folder / f"{permit_id}-{phase}-{digest}.json")
        if target.exists():
            if sha(target.read_bytes()) != digest:
                raise ValueError("SCIENTIFIC_EVIDENCE_CHANGED")
            return digest
        temporary = safe_path(folder, folder / ("." + uuid4().hex + ".tmp"))
        try:
            with temporary.open("xb") as stream:
                stream.write(raw)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, target)
        finally:
            if temporary.exists():
                temporary.unlink()
        return digest

    def reopen_evidence(self, permit_id, phase, response_sha):
        """Verify a previously captured response without sending another request."""
        if phase not in {"COUNT", "GENERATE"} or type(response_sha) is not str:
            raise ValueError("EVIDENCE_REFERENCE_INVALID")
        if len(response_sha) != 64 or any(c not in "0123456789abcdef" for c in response_sha):
            raise ValueError("EVIDENCE_SHA_INVALID")
        kind = "COUNT_DIAGNOSTIC" if phase == "COUNT" else "GENERATE_RESULT"
        with self.authority.journal.store.connection() as conn:
            row = conn.execute(
                "SELECT payload FROM operational_phase_events WHERE permit_id=? AND kind=?",
                (permit_id, kind),
            ).fetchone()
        if not row or parse(row["payload"]).get("response_sha") != response_sha:
            raise ValueError("EVIDENCE_JOURNAL_BINDING_MISMATCH")
        if phase == "GENERATE":
            with self.authority.journal.store.connection() as conn:
                self.authority._permit(conn, permit_id, GenerateOncePermit)
                stored = conn.execute(
                    "SELECT response_sha,content FROM operational_scientific_evidence "
                    "WHERE permit_id=?",
                    (permit_id,),
                ).fetchone()
            if (
                not stored
                or stored["response_sha"] != response_sha
                or type(stored["content"]) is not bytes
                or sha(stored["content"]) != response_sha
            ):
                raise ValueError("SCIENTIFIC_EVIDENCE_STORE_MISMATCH")
            raw = stored["content"]
        else:
            folder = safe_path(self.workspace.root, self.workspace.root / "scientific-evidence")
            target = safe_path(folder, folder / f"{permit_id}-{phase}-{response_sha}.json")
            raw = target.read_bytes()
            if sha(raw) != response_sha:
                raise ValueError("SCIENTIFIC_EVIDENCE_CHANGED")
        self._private(parse(raw))
        return raw

    @staticmethod
    def _usage(value, bound, max_output_tokens):
        """Validate declared usage and calculate a provisional fixture estimate."""
        if value is None:
            return "MISSING", None, None
        if (
            type(value) is not dict
            or not {"input_tokens", "output_tokens", "total_tokens"} <= set(value)
            or set(value)
            - {
                "input_tokens",
                "output_tokens",
                "total_tokens",
                "input_tokens_details",
                "output_tokens_details",
            }
        ):
            return "INVALID", None, None
        inp, out, total = (value["input_tokens"], value["output_tokens"], value["total_tokens"])
        if any(type(n) is not int for n in (inp, out, total)):
            return "INVALID", None, None
        details = value.get("output_tokens_details")
        input_details = value.get("input_tokens_details")
        if details is None:
            reasoning = 0
        elif type(details) is dict and set(details) == {"reasoning_tokens"}:
            reasoning = details["reasoning_tokens"]
        else:
            return "INVALID", None, None
        if input_details is not None and (
            type(input_details) is not dict
            or set(input_details) != {"cached_tokens"}
            or type(input_details["cached_tokens"]) is not int
            or not 0 <= input_details["cached_tokens"] <= inp
        ):
            return "INVALID", None, None
        if (
            type(reasoning) is not int
            or not 0 < inp <= bound.inputs["N_in"]
            or not 0 <= reasoning <= out <= min(max_output_tokens, bound.inputs["N_out"])
            or total != inp + out
        ):
            return "INVALID", None, None
        estimate = calculate(dict(bound.inputs, N_in=inp, N_out=out))["R_cents"]
        return (
            "VALID_FIXTURE_ESTIMATE",
            {
                "input_tokens": inp,
                "output_tokens": out,
                "reasoning_tokens": reasoning,
            },
            estimate,
        )

    def _permit(self, permit_id, cls, body, phase):
        if type(body) is not bytes or len(body) > 131072:
            raise ValueError("FROZEN_BODY_REQUIRED")
        with self.authority.journal.store.connection() as conn:
            row = self.authority._permit(conn, permit_id, cls)
        if row["source"] != "SYNTHETIC_TEST":
            raise ValueError("FIXTURE_AUTHORITY_REQUIRED")
        permit = cls.decode(row["permit_json"].encode())
        expected = (
            permit.inference.count_request_ref
            if phase == "COUNT_ONLY"
            else permit.inference.body_ref
        )
        if sha(body) != expected.sha256 or len(body) != expected.bytes:
            raise ValueError("FROZEN_BODY_CHANGED")
        value = parse(body)
        self._private(value)
        if (
            type(value) is not dict
            or set(value)
            != (
                {"model", "instructions", "input", "text", "reasoning", "tools"}
                if phase == "COUNT_ONLY"
                else {
                    "model",
                    "instructions",
                    "input",
                    "text",
                    "reasoning",
                    "tools",
                    "max_output_tokens",
                    "store",
                    "stream",
                    "background",
                    "service_tier",
                    "truncation",
                }
            )
            or value.get("model") != MODEL
            or value.get("model") != permit.inference.model_snapshot
            or value.get("tools") != []
            or value.get("reasoning") != {"effort": "none"}
            or value.get("text", {}).get("format", {}).get("schema") != response_schema()
            or value.get("text", {}).get("format", {}).get("strict") is not True
        ):
            raise ValueError("RESPONSES_BODY_POLICY_MISMATCH")
        if phase == "GENERATE_ONCE" and (
            value.get("service_tier") != "default"
            or value.get("store") is not False
            or value.get("stream") is not False
            or value.get("background") is not False
            or value.get("truncation") != "disabled"
            or type(value.get("max_output_tokens")) is not int
            or value.get("max_output_tokens") != permit.limits.max_output_tokens
        ):
            raise ValueError("RESPONSES_GENERATE_POLICY_MISMATCH")
        return permit

    def _send(self, permit_id, phase, body, transport, path, project_id):
        client_id = "tl_" + uuid4().hex
        self.authority.prepare_transport_attempt(
            permit_id, phase=phase, body_sha=sha(body), client_request_id=client_id
        )
        return transport.send(
            method="POST",
            origin=ORIGIN,
            path=path,
            body=body,
            headers={"X-Client-Request-Id": client_id, "OpenAI-Project": project_id},
            timeout_seconds=TRANSPORT_POLICY["timeout_seconds"],
        )

    def count(self, permit_id, body, transport):
        if type(transport) is not ClosedCountTransport:
            raise TypeError("CLOSED_COUNT_TRANSPORT_REQUIRED")
        permit = self._permit(permit_id, CountOnlyPermit, body, "COUNT_ONLY")
        self.authority.count_intent(permit_id)
        status = None
        raw = None
        request_id = None
        try:
            status, raw, request_id = self._send(
                permit_id,
                "COUNT_ONLY",
                body,
                transport,
                COUNT_PATH,
                permit.service.project_id,
            )
            if status != 200:
                raise ValueError("COUNT_HTTP_ERROR")
            digest = self._capture(
                permit_id, "COUNT", raw, authorized_max=permit.limits.response_bytes_max
            )
            value = parse(raw)
            if (
                type(value) is not dict
                or set(value) != {"object", "input_tokens"}
                or value["object"] != "response.input_tokens"
                or type(value["input_tokens"]) is not int
                or value["input_tokens"] <= 0
            ):
                raise ValueError("COUNT_RESPONSE_INVALID")
            self.authority.record_transport_diagnostic(
                permit_id,
                phase="COUNT_ONLY",
                code="COUNT_VALID",
                stage="RESPONSE_CAPTURED",
                http_status=status,
                provider_request_id=request_id,
                response_sha=digest,
                parser="PASS",
                schema="PASS",
                usage_status="COUNT_RESULT_NOT_BILLING",
                observed_model=MODEL,
            )
            return {
                "input_tokens": value["input_tokens"],
                "response_sha": digest,
                "client_request_id": transport.last[4]["X-Client-Request-Id"],
            }
        except BaseException as error:
            self.authority.mark_count_unknown(permit_id)
            with self.authority.journal.store.connection() as conn:
                prepared = self.authority._has(conn, permit_id, "COUNT_DISPATCH_PREPARED")
            if prepared:
                self.authority.record_transport_diagnostic(
                    permit_id,
                    phase="COUNT_ONLY",
                    code=type(error).__name__,
                    stage="OUTCOME_UNKNOWN",
                    http_status=status,
                    provider_request_id=request_id,
                    response_sha=sha(raw) if type(raw) is bytes else None,
                )
            raise

    def generate(self, permit_id, body, transport, *, bound, request, capture):
        if type(transport) is not ClosedGenerateTransport:
            raise TypeError("CLOSED_GENERATE_TRANSPORT_REQUIRED")
        permit = self._permit(permit_id, GenerateOncePermit, body, "GENERATE_ONCE")
        if type(bound) is not RealCostBound:
            raise TypeError("EXACT_COSTBOUND_REQUIRED")
        bound = RealCostBound.decode(bound.wire())
        if (
            bound.digest() != permit.economic.exact_costbound_sha256
            or bound.body_sha256 != sha(body)
            or bound.service_binding_sha256 != permit.service.digest()
            or bound.inputs["N_out"] != permit.limits.max_output_tokens
        ):
            raise ValueError("COSTBOUND_TRANSPORT_BINDING_MISMATCH")
        if type(request) is not ResearchRequest:
            raise TypeError("RESEARCH_REQUEST_REQUIRED")
        value = parse(body)
        packet = parse(value["input"])
        if (
            value["instructions"] != SYSTEM_INSTRUCTIONS + reference_guidance(request)
            or packet.get("request") != request.model_dump(mode="json")
            or packet.get("catalogue") != capture.payload()
        ):
            raise ValueError("FROZEN_SCIENTIFIC_CONTEXT_MISMATCH")
        self.authority.generate_intent(permit_id)
        status = None
        raw = None
        provider_request_id = None
        try:
            status, raw, provider_request_id = self._send(
                permit_id,
                "GENERATE_ONCE",
                body,
                transport,
                GENERATE_PATH,
                permit.service.project_id,
            )
        except BaseException as error:
            self.authority.mark_unknown(permit_id)
            with self.authority.journal.store.connection() as conn:
                prepared = self.authority._has(conn, permit_id, "GENERATE_DISPATCH_PREPARED")
            if prepared:
                self.authority.record_transport_diagnostic(
                    permit_id,
                    phase="GENERATE_ONCE",
                    code=type(error).__name__,
                    stage="OUTCOME_UNKNOWN",
                    http_status=status,
                    provider_request_id=provider_request_id,
                    response_sha=sha(raw) if type(raw) is bytes else None,
                )
            raise
        try:
            digest = self._capture(
                permit_id, "GENERATE", raw, authorized_max=permit.limits.response_bytes_max
            )
            self.authority.record_scientific_evidence(permit_id, raw)
        except (
            ValueError,
            TypeError,
            UnicodeError,
            OSError,
            sqlite3.DatabaseError,
            RecursionError,
            OverflowError,
        ) as error:
            self.authority.mark_unknown(permit_id)
            self.authority.record_transport_diagnostic(
                permit_id,
                phase="GENERATE_ONCE",
                code=type(error).__name__,
                stage="EVIDENCE_FAILURE",
                http_status=status,
                provider_request_id=provider_request_id,
                response_sha=sha(raw) if type(raw) is bytes else None,
            )
            return {"status": "INCOMPLETE_EVIDENCE", "financial": "UNKNOWN"}
        try:
            self._archive(permit_id, "GENERATE", raw)
        except (OSError, ValueError):
            # Auxiliary copy failure cannot invalidate committed SQLite evidence (AUD-04).
            pass
        self.authority.record_result_reference(permit_id, digest)
        try:
            raw = self.reopen_evidence(permit_id, "GENERATE", digest)
        except (ValueError, TypeError, UnicodeError, OSError, sqlite3.DatabaseError) as error:
            self.authority.record_science_review(
                permit_id, digest, status="INCOMPLETE_EVIDENCE", code="EVIDENCE_UNAVAILABLE"
            )
            self.authority.record_transport_diagnostic(
                permit_id,
                phase="GENERATE_ONCE",
                code=type(error).__name__,
                stage="EVIDENCE_FAILURE",
                http_status=status,
                provider_request_id=provider_request_id,
                response_sha=digest,
            )
            return {"status": "INCOMPLETE_EVIDENCE", "financial": "UNKNOWN"}
        parser_status = "NOT_RUN"
        schema_status = "NOT_RUN"
        science_status = "NOT_RUN"
        usage_status = "NOT_REPORTED"
        usage = None
        estimated_cents = None
        observed_model = None
        observed_tier = None
        try:
            if status != 200:
                raise ValueError("RESPONSES_HTTP_ERROR")
            data = parse(raw)
            if type(data) is not dict:
                raise ValueError("RESPONSES_ENVELOPE_INVALID")
            parser_status = "PASS"
            observed_model = MODEL if data.get("model") == MODEL else "MISMATCH"
            observed_tier = "default" if data.get("service_tier") == "default" else "MISMATCH"
            usage_status, usage, estimated_cents = self._usage(
                data.get("usage"), bound, permit.limits.max_output_tokens
            )
            if (
                estimated_cents is not None
                and estimated_cents > permit.economic.required_reserved_cents
            ):
                usage_status = "BOUND_EXCEEDED"
            if (
                type(data) is not dict
                or data.get("model") != MODEL
                or data.get("service_tier") != "default"
                or data.get("status") != "completed"
                or data.get("error") is not None
                or data.get("incomplete_details") is not None
                or type(data.get("output")) is not list
                or len(data["output"]) != 1
            ):
                raise ValueError("RESPONSES_ENVELOPE_INVALID")
            message = data["output"][0]
            if (message.get("type"), message.get("role"), message.get("status")) != (
                "message",
                "assistant",
                "completed",
            ) or len(message.get("content", [])) != 1:
                raise ValueError("RESPONSES_OUTPUT_INVALID")
            output = message["content"][0]
            if output.get("type") != "output_text" or type(output.get("text")) is not str:
                raise ValueError("RESPONSES_OUTPUT_INVALID")
            proposal_raw = output["text"].encode()
            hypothesis = decode(proposal_raw, ResearchHypothesis, OUTPUT_LIMIT)
            schema_status = "PASS"
            self._private(hypothesis.model_dump(mode="json"))
            validate_proposal(hypothesis, request, capture)
            science_status = "PASS"
        except (ValueError, TypeError, KeyError) as error:
            code = type(error).__name__ if not str(error) else str(error).split("\n", 1)[0]
            if len(code) > 80 or not code.replace("_", "").isalnum():
                code = "SCIENTIFIC_REJECTED"
            self.authority.record_science_review(permit_id, digest, status="FAIL", code=code)
            self.authority.record_transport_diagnostic(
                permit_id,
                phase="GENERATE_ONCE",
                code=code,
                stage="VALIDATION_COMPLETE",
                http_status=status,
                provider_request_id=provider_request_id,
                response_sha=digest,
                parser=parser_status,
                schema=schema_status,
                science=science_status,
                usage_status=usage_status,
                usage=usage,
                observed_model=observed_model,
                observed_tier=observed_tier,
                estimated_cents=estimated_cents,
            )
            return {
                "status": "SCIENTIFIC_FAIL",
                "code": code,
                "financial": "UNKNOWN",
                "response_sha": digest,
            }
        try:
            self.authority.record_science_review(permit_id, digest, status="PASS", code="VALIDATED")
        except (ValueError, TypeError, OSError, sqlite3.DatabaseError) as error:
            self.authority.record_science_review(
                permit_id, digest, status="INCOMPLETE_EVIDENCE", code="EVIDENCE_UNAVAILABLE"
            )
            self.authority.record_transport_diagnostic(
                permit_id,
                phase="GENERATE_ONCE",
                code=type(error).__name__,
                stage="EVIDENCE_FAILURE",
                http_status=status,
                provider_request_id=provider_request_id,
                response_sha=digest,
                parser=parser_status,
                schema=schema_status,
                science="NOT_RUN",
                usage_status=usage_status,
                usage=usage,
                observed_model=observed_model,
                observed_tier=observed_tier,
                estimated_cents=estimated_cents,
            )
            return {"status": "INCOMPLETE_EVIDENCE", "financial": "UNKNOWN"}
        self.authority.record_transport_diagnostic(
            permit_id,
            phase="GENERATE_ONCE",
            code="VALIDATED",
            stage="VALIDATION_COMPLETE",
            http_status=status,
            provider_request_id=provider_request_id,
            response_sha=digest,
            parser=parser_status,
            schema=schema_status,
            science=science_status,
            usage_status=usage_status,
            usage=usage,
            observed_model=observed_model,
            observed_tier=observed_tier,
            estimated_cents=estimated_cents,
        )
        return {
            "status": "SCIENTIFIC_PASS",
            "financial": "UNKNOWN",
            "hypothesis": hypothesis,
            "response_sha": digest,
            "usage": usage,
            "usage_status": usage_status,
            "estimated_cents": estimated_cents,
            "estimated_scope": "OFFLINE_FIXTURE_NOT_BILLING",
            "provider_request_id_sha": (
                sha(provider_request_id.encode()) if provider_request_id else None
            ),
        }
