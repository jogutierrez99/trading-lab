"""Versioned offline exercise of COUNT and GENERATE, owned by AgentCoordinator."""

import sqlite3
from datetime import timedelta
from threading import Lock

from trading_lab_agents.context import Capture, CatalogContext, ResearchError
from trading_lab_agents.models import INSTRUCTIONS_VERSION, CatalogRef
from trading_lab_agents.openai_researcher import (
    OfflineResponsesTransport,
    OpenAIResearchConfig,
    OpenAIResearcherProvider,
    response_schema,
)
from trading_lab_agents.receipts import ReceiptBook
from trading_lab_agents.researcher import SYSTEM_INSTRUCTIONS, QuantResearcher
from trading_lab_catalog.read_models import public_data
from trading_lab_catalog.verification import parse, sha

from .admission_phases import check, now
from .agent_store import EXTENSION
from .contracts import canonical
from .real_permits import (
    CountOnlyPermit,
    CountProof,
    GenerateOncePermit,
    RealCostBound,
    RecordRef,
    SlotBinding,
    timestamp,
)

SNAPSHOT = "gpt-5.4-mini-2026-03-17"
ROUTE = "TLAgents.openai-real-research/1.0"


class OfflineCountTransport:
    """Bounded wire fixture. Its reply is never evidence of OpenAI tokenization."""

    def __init__(self, *, input_tokens=4000, response=None, scenario="valid"):
        if type(input_tokens) is not int or not 1 <= input_tokens <= 4000:
            raise ValueError("OFFLINE_COUNT_TOKENS_REQUIRED")
        if response is not None and type(response) is not bytes:
            raise TypeError("OFFLINE_COUNT_BYTES_REQUIRED")
        if scenario not in ("valid", "timeout", "error", "interrupted"):
            raise ValueError("OFFLINE_COUNT_SCENARIO_INVALID")
        self._reply = (
            response
            if response is not None
            else canonical(
                {"object": "response.input_tokens", "input_tokens": input_tokens}
            ).encode()
        )
        self._scenario = scenario
        self._lock = Lock()
        self._calls = 0
        self.last_body = None

    @property
    def calls(self):
        with self._lock:
            return self._calls

    def post(self, body):
        with self._lock:
            self._calls += 1
            self.last_body = body
        if self._scenario == "timeout":
            raise TimeoutError("OFFLINE_COUNT_TIMEOUT")
        if self._scenario == "interrupted":
            raise KeyboardInterrupt("OFFLINE_COUNT_INTERRUPTED")
        if self._scenario == "error":
            raise OSError("OFFLINE_COUNT_FAILURE")
        return self._reply


def record_ref(name, raw):
    return RecordRef(
        record_id=name,
        sha256=sha(raw),
        bytes=len(raw),
        encoding="UTF-8",
        media_type="application/json",
    ).model_dump()


def capture_packet(owner, host, request_id):
    request, raw, admitted = owner._request(request_id)
    host.private(raw.decode())
    host.private(request.model_dump(mode="json"))
    for data in admitted["documents"]:
        content = bytes.fromhex(data["content_hex"])
        # Text is checked using the same decoded representation as source_context.
        host.private(content.decode("utf-8", errors="replace"))
    check(request.status == "PREPARED" and request.max_hypotheses == 1, "REQUEST_NEEDS_REVIEW")
    limits = owner.limits.model_copy(update={"max_pages": 1})
    capture = CatalogContext(owner.catalogue, fixture_root=owner.workspace.root, limits=limits)
    packet = dict(
        namespace="TLAgents",
        mode="SIMULATED",
        tools=[],
        agent_id="quant_researcher_v1",
        instructions_version=INSTRUCTIONS_VERSION,
        instructions=SYSTEM_INSTRUCTIONS,
        request=request.model_dump(mode="json"),
        documents=admitted["source_projection"],
        catalogue=capture.capture(request).payload(),
    )
    host.private(packet)
    check(public_data(packet) == packet, "PRIVATE_PROVIDER_CONTEXT")
    check(len(canonical(packet).encode()) <= limits.max_bytes, "CONTEXT_LIMIT_EXCEEDED")
    return raw, packet


def prepare(owner, request_id, max_output_tokens, known_credentials):
    """Produce the exact records to review and freeze before approving COUNT."""
    host = owner.journal.offline_admission(known_credentials=known_credentials)
    check(
        type(max_output_tokens) is int and 128 <= max_output_tokens <= 1200, "OUTPUT_LIMIT_INVALID"
    )
    raw, packet = capture_packet(owner, host, request_id)
    with host.journal.store.connection() as conn:
        origin = conn.execute(
            "SELECT origin_key FROM agent_requests WHERE request_id=?", (request_id,)
        ).fetchone()[0]
    slot = SlotBinding(
        request_id=request_id,
        origin_key=origin,
        stage="RESEARCH",
        revision=1,
        slot_key=sha(canonical([EXTENSION, request_id, "RESEARCH", 1]).encode()),
        agent_id="quant_researcher_v1",
    )
    records = {"request": raw}

    def put(name, value):
        data = canonical(value).encode()
        records[name] = data
        return record_ref(name, data)

    schema = response_schema()
    checkpoint = put("checkpoint", packet["catalogue"]["checkpoint"])
    scientific = dict(
        research_request_ref=record_ref("request", raw),
        source_set_ref=put("sources", packet["documents"]),
        catalogue_capture_ref=put("catalogue", packet["catalogue"]),
        context_ref=put("context", packet),
        checkpoint_ref=checkpoint,
        checkpoint_sha256=checkpoint["sha256"],
        instructions_ref=put("instructions", SYSTEM_INSTRUCTIONS),
        schema_ref=put("schema", schema),
    )
    projection = dict(
        model=SNAPSHOT,
        instructions=SYSTEM_INSTRUCTIONS,
        input=canonical(packet),
        text={
            "format": {
                "type": "json_schema",
                "name": "research_hypothesis",
                "strict": True,
                "schema": schema,
            }
        },
        reasoning={"effort": "none"},
        tools=[],
    )
    body = dict(
        projection,
        max_output_tokens=max_output_tokens,
        store=False,
        stream=False,
        background=False,
        service_tier="default",
        truncation="disabled",
    )
    model_profile = put(
        "mini",
        dict(
            mode="OFFLINE_ONLY", version="v1", snapshot=SNAPSHOT, tier="default", reasoning="none"
        ),
    )
    parser_profile = put(
        "strict",
        dict(
            mode="OFFLINE_ONLY",
            version="v1",
            adapter=OpenAIResearcherProvider.version,
            contract="ResearchHypothesis/1.0",
        ),
    )
    inference = dict(
        provider="openai",
        model_id=SNAPSHOT,
        model_snapshot=SNAPSHOT,
        model_profile_id="mini",
        model_profile_version="v1",
        model_profile_sha256=model_profile["sha256"],
        adapter_protocol=ROUTE,
        response_contract="ResearchHypothesis/1.0",
        parser_profile_id="strict",
        parser_profile_version="v1",
        parser_profile_sha256=parser_profile["sha256"],
        body_ref=put("body", body),
        count_request_ref=put("count", projection),
        mapping_rule="TLAgents.CountProjection/1.0",
    )
    return slot, scientific, inference, records


def permit_for(host, request_id, ref, cls):
    """Read immutable authority even for expired replays; never authorize here."""
    with host.journal.store.connection() as conn:
        return host.permit(conn, ref, cls, request_id=request_id, historical=True)


def prior_count(host, permit):
    with host.journal.store.connection() as conn:
        kinds = {
            row[0]
            for row in conn.execute(
                "SELECT event_kind FROM agent_events WHERE slot_key=?", (permit.slot.slot_key,)
            )
        }
        if "COUNT_INTENT" in kinds:
            event, data = host.read_event(conn, permit.slot, "COUNT_INTENT")
            check(
                event["permission_ref"] == permit.permit_id
                and data.get("fixture_dispatch") is True,
                "COUNT_ROUTE_CONFLICT",
            )
        if "COUNT_VALID" in kinds:
            event, data = host.read_event(conn, permit.slot, "COUNT_VALID")
            check(event["permission_ref"] == permit.permit_id, "COUNT_PERMIT_MISMATCH")
            return {
                "status": "COUNT_VALID",
                "proof": data["proof"],
                "event_id": event["event_id"],
                "event_key": event["event_key"],
            }
        if "COUNT_INTENT" in kinds:
            return {"status": "COUNT_UNCERTAIN", "proof": None}
    return None


def count(owner, request_id, ref, transport, known_credentials):
    check(type(transport) is OfflineCountTransport, "OFFLINE_COUNT_TRANSPORT_REQUIRED")
    host = owner.journal.offline_admission(known_credentials=known_credentials)
    permit = permit_for(host, request_id, ref, CountOnlyPermit)
    prior = prior_count(host, permit)
    if prior is not None:
        return prior
    _, packet = capture_packet(owner, host, request_id)
    with host.journal.store.connection() as conn:
        _, records, _ = host.common(conn, permit)
    context = records[permit.scientific.context_ref.record_id]
    check(context.encode() == canonical(packet).encode(), "FROZEN_RESEARCH_CONTEXT_CHANGED")
    body = records[permit.inference.count_request_ref.record_id].encode()
    owner.fault("COUNT_BEFORE_INTENT")
    try:
        host.count_intent(ref, fixture_dispatch=True)
    except sqlite3.IntegrityError:
        prior = prior_count(host, permit)
        if prior is not None:
            return prior
        raise
    owner.fault("COUNT_AFTER_INTENT")
    try:
        raw = transport.post(body)
        check(len(raw) <= permit.limits.response_bytes_max, "COUNT_RESPONSE_LIMIT")
        host.private(raw.decode())
        data = parse(raw.decode())
        host.private(data)
        proof = make_count_proof(host, permit, raw, data)
        owner.fault("COUNT_AFTER_RESPONSE")
        host.count_valid(ref, proof, raw)
    except KeyboardInterrupt:
        host.count_uncertain(permit.slot)
        raise
    except (OSError, ValueError, TypeError, KeyError, RecursionError):
        host.count_uncertain(permit.slot)
    return prior_count(host, permit)


def make_count_proof(host, permit, raw, data):
    with host.journal.store.connection() as conn:
        event, _ = host.read_event(conn, permit.slot, "COUNT_INTENT")
    received = now()
    expiry = min(
        permit.validity.expires_at_utc,
        (timestamp(received) + timedelta(minutes=15)).strftime("%Y-%m-%dT%H:%M:%SZ"),
    )
    inference = permit.inference
    return CountProof(
        slot_key=permit.slot.slot_key,
        count_permit_ref=permit.permit_id,
        count_permit_sha256=permit.digest(),
        count_intent_event_id=event["event_id"],
        count_intent_sha256=event["payload_sha"],
        generation_body_ref=inference.body_ref,
        generation_body_sha256=inference.body_ref.sha256,
        count_request_ref=inference.count_request_ref,
        count_request_sha256=inference.count_request_ref.sha256,
        mapping_rule=inference.mapping_rule,
        service_binding_sha=permit.service.digest(),
        requested_snapshot=SNAPSHOT,
        model_basis="PINNED_REQUEST_NO_MODEL_ECHO",
        response_object=data["object"],
        input_tokens=data["input_tokens"],
        safe_response_ref=record_ref("count_response", raw),
        safe_response_sha256=sha(raw),
        provider_request_id=None,
        received_at_utc=received,
        proof_expires_utc=expiry,
        validation_profile="CountProof/1.0",
        zero_cost_evidence_sha=permit.zero_cost_evidence.sha256,
        validated_by_host_record_ref=event["event_key"],
    )


def prior_generation(host, permit):
    with host.journal.store.connection() as conn:
        plan = conn.execute(
            "SELECT 1 FROM agent_events WHERE slot_key=? AND event_kind=?",
            (permit.slot.slot_key, "GENERATE_RESERVATION_PLAN"),
        ).fetchone()
        if plan is None:
            return None
        event, data = host.read_event(conn, permit.slot, "GENERATE_RESERVATION_PLAN")
        check(
            event["permission_ref"] == permit.permit_id
            and data["bound"] == permit.economic.exact_costbound_sha256,
            "BOUND_CONFLICT",
        )
        row = host.journal.operation(permit.slot.request_id, "RESEARCH")
        if row["result_json"] is None:
            return {"status": "RECONCILIATION_REQUIRED", "result": None, "receipt": None}
        result, receipt = parse(row["result_json"]), parse(row["receipt_json"])
        event, hashes = host.read_event(conn, permit.slot, "GENERATE_RESULT")
        check(
            event["permission_ref"] == permit.permit_id
            and hashes["status"] == row["status"]
            and hashes["result_sha"] == row["result_sha"]
            and hashes["receipt_sha"] == row["receipt_sha"]
            and receipt["book"]["result"] == result,
            "GENERATION_RESULT_MISMATCH",
        )
        host.private(result)
        host.private(receipt)
        for key in ("request_hex", "context_hex", "response_hex"):
            raw = receipt["book"][key]
            if raw is not None:
                decoded = bytes.fromhex(raw).decode()
                host.private(decoded)
                host.private(parse(decoded))
        return {"status": row["status"], "result": result, "receipt": receipt}


def generate(owner, request_id, ref, bound, transport, known_credentials):
    check(type(transport) is OfflineResponsesTransport, "OFFLINE_RESPONSES_TRANSPORT_REQUIRED")
    host = owner.journal.offline_admission(known_credentials=known_credentials)
    permit = permit_for(host, request_id, ref, GenerateOncePermit)
    check(type(bound) is RealCostBound, "EXACT_BOUND_REQUIRED")
    bound = RealCostBound.decode(bound.wire())
    host.private(bound.model_dump(mode="json"))
    check(bound.digest() == permit.economic.exact_costbound_sha256, "BOUND_CONFLICT")
    prior = prior_generation(host, permit)
    if prior is not None:
        return prior
    with host.journal.store.connection() as conn:
        _, records, body = host.common(conn, permit)
    counted = permit_for(host, request_id, permit.count_parent.count_permit_ref, CountOnlyPermit)
    outcome = prior_count(host, counted)
    check(outcome and outcome["status"] == "COUNT_VALID", "COUNT_PROOF_REQUIRED")
    raw_request = records[permit.scientific.research_request_ref.record_id].encode()
    context = records[permit.scientific.context_ref.record_id].encode()
    request, _, _ = owner._request(request_id)
    catalogue = parse(context)["catalogue"]
    capture = Capture(
        checkpoint=catalogue["checkpoint"],
        responses=tuple(catalogue["responses"]),
        references=tuple(CatalogRef.model_validate(ref) for ref in catalogue["references"]),
        match_status=catalogue["match_status"],
        limitations=tuple(catalogue["limitations"]),
        queries=len(catalogue["responses"]),
        attempts=1,
        warning_provenance=tuple(catalogue["warning_provenance"]),
        experiment_scope=tuple(catalogue["experiment_scope"]),
    )
    provider = OpenAIResearcherProvider(
        OpenAIResearchConfig(
            model=SNAPSHOT,
            model_revision=SNAPSHOT,
            mode="OFFLINE",
            timeout_seconds=permit.limits.timeout_seconds,
            max_output_tokens=body["max_output_tokens"],
        ),
        transport,
    )
    owner.fault("GENERATE_BEFORE_RESERVATION")
    try:
        host.reserve(ref, bound, checkpoint=owner.fault)
    except (sqlite3.IntegrityError, ValueError) as exc:
        # A contender can lose the OS lock or the unique reservation-plan insert.
        # Only a persisted plan allows a replay, and never another invocation.
        prior = prior_generation(host, permit)
        if prior is not None and (
            isinstance(exc, sqlite3.IntegrityError)
            or str(exc) == "Another implementation coordinator owns the OS lock"
        ):
            return prior
        raise
    owner.fault("GENERATE_AFTER_INTENT")
    host.mark_financial_unknown(permit.slot)
    response, proposal, metadata = None, None, None
    status, code = "UNKNOWN", "OFFLINE_GENERATION_UNCERTAIN"
    try:
        http_status, envelope = transport.post(
            records[permit.inference.body_ref.record_id].encode(),
            timeout_seconds=permit.limits.timeout_seconds,
        )
        check(len(envelope) <= permit.limits.response_bytes_max, "RESPONSE_LIMIT")
        candidate = provider._decode_response(
            http_status, envelope, check_private_value=host.private
        )
        observation = provider.metadata()
        # The endpoint and token-unit keys are fixed local protocol metadata.
        # Only the response identifier is free text from the envelope here.
        response_id = observation["observation"]["response_id"]
        check(public_data(response_id) == response_id, "PRIVATE_RESPONSE_METADATA")
        host.private(observation)
        proposal = QuantResearcher.validate_response(candidate, request, capture)
        metadata = observation
        response, status, code = candidate, "COMPLETE", None
    except OSError:
        pass
    except (ValueError, TypeError, RecursionError) as exc:
        status = "BLOCKED"
        code = exc.code if isinstance(exc, ResearchError) else "OFFLINE_GENERATION_INVALID"
        # Blocked receipts never include rejected response bytes or observations.
    owner.fault("GENERATE_AFTER_RESPONSE")
    result = QuantResearcher._result(
        status,
        code,
        request,
        permit.digest(),
        context=context,
        raw=response,
        proposal=proposal,
        capture=capture,
        calls=1,
    )
    result["receipt"].update(
        provider_version=OpenAIResearcherProvider.version,
        protocol=ROUTE,
        execution="OFFLINE_FIXTURE",
        billing="RECONCILIATION_REQUIRED",
    )
    if status == "COMPLETE":
        result["receipt"]["provider_metadata"] = metadata
    host.private(result)
    book = ReceiptBook()
    with book.claim(request_id, permit.digest(), raw_request) as (entry, _):
        entry.context_bytes, entry.response_bytes = context, response
        result = book.finish(entry, result)
    receipt = {"book_key": request_id, "book": book.export(request_id)}
    host.record_generation_result(permit.slot, ref, result, receipt)
    owner.fault("GENERATE_AFTER_COMMIT")
    return prior_generation(host, permit)
