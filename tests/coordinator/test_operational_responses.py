"""B4-C closed transport: no credentials, sockets or operational database."""

import json
import os
import socket
import sqlite3
from multiprocessing import get_context
from pathlib import Path

import pytest

from tests.coordinator.test_real_admission import Fixture, approve_doc, ref, wire
from trading_lab_agents.context import CatalogContext, ContextLimits
from trading_lab_agents.models import ResearchRequest
from trading_lab_agents.openai_researcher import OfflineResponsesTransport
from trading_lab_catalog.verification import parse, sha
from trading_lab_orchestration.agent_store import AgentJournal
from trading_lab_orchestration.audit_model import Budget
from trading_lab_orchestration.operational_responses import (
    ClosedCountTransport,
    ClosedGenerateTransport,
    OperationalResponses,
    freeze_responses_body,
    reference_guidance,
)
from trading_lab_orchestration.operational_workspace import OperationalWorkspace
from trading_lab_orchestration.real_permits import (
    CountOnlyPermit,
    CountProof,
    GenerateOncePermit,
    RealCostBound,
)


def _consume_generate_in_process(authorized_root, root, barrier, results):
    work = OperationalWorkspace(authorized_root, root)
    authority = AgentJournal(work).operational_authority(host_verifier=lambda *_: None)
    barrier.wait()
    try:
        authority.generate_intent("generate")
        results.put("INTENT")
    except ValueError as error:
        results.put(str(error))


@pytest.fixture
def circuit(setup, tmp_path, monkeypatch):
    def forbidden(*_args, **_kwargs):
        raise AssertionError("NETWORK_FORBIDDEN")

    monkeypatch.setattr(socket, "getaddrinfo", forbidden)
    monkeypatch.setattr(socket.socket, "connect", forbidden)
    fixture = Fixture(setup, tmp_path)
    original_records = dict(fixture.records)
    old_generate, old_bound = fixture.prepare_generation()
    request = ResearchRequest.model_validate(parse(original_records["request"]))
    packet = parse(original_records["context"])
    count_raw, body_raw = freeze_responses_body(packet, request, max_output_tokens=1200)
    new_packet = parse(parse(body_raw)["input"])
    count_ref, body_ref = ref("count", count_raw), ref("body", body_raw)
    count_data = fixture.count.model_dump(exclude={"operator_approval"})
    count_data["inference"]["count_request_ref"] = count_ref
    count_data["inference"]["body_ref"] = body_ref
    count_data["scientific"]["context_ref"] = ref("context", wire(new_packet))
    count_data["scientific"]["instructions_ref"] = ref(
        "instructions", wire(parse(body_raw)["instructions"])
    )
    count_data["consent"]["transmitted_records"] = [count_ref]
    count = approve_doc(count_data, CountOnlyPermit)
    work = OperationalWorkspace.create(
        tmp_path,
        tmp_path / "operational",
        project_id="project",
        process_id="b4c-test",
        synthetic_test_only=True,
    )
    journal = AgentJournal(work)
    journal.admit(fixture.req, fixture.slot.origin_key, {"synthetic": True})
    count_response = wire({"object": "response.input_tokens", "input_tokens": 4000})

    def verifier(document, phase):
        if phase == "COST_BOUND":
            evidence = document.economic_evidence["tariff_profile_ref"].sha256
        elif phase == "COUNT_ZERO_COST":
            evidence = document.zero_cost_evidence.sha256
        elif phase == "COUNT_PROOF":
            evidence = sha(count_response)
        else:
            evidence = document.operator_approval.authorization_record_sha256
        return {
            "source": "SYNTHETIC_TEST",
            "operator": "operator",
            "permit_sha": document.digest(),
            "evidence_sha": evidence,
            "workspace_id": work.environment_id,
        }

    authority = journal.operational_authority(host_verifier=verifier)
    circuit = OperationalResponses(authority)
    capture = CatalogContext(
        setup["catalog"][0].path,
        fixture_root=setup["work"].root,
        limits=ContextLimits(max_pages=1),
    ).capture(request)
    return (
        fixture,
        work,
        authority,
        circuit,
        count,
        count_raw,
        body_raw,
        count_response,
        old_generate,
        old_bound,
        request,
        capture,
        verifier,
    )


def generation_ready(circuit, *, reserve=True):
    (
        fixture,
        work,
        authority,
        runner,
        count,
        count_raw,
        body_raw,
        count_response,
        old_generate,
        old_bound,
        request,
        capture,
        _,
    ) = circuit
    authority.approve_count(count)
    counter = ClosedCountTransport(count_response)
    count_result = runner.count("count", count_raw, counter)
    assert count_result["input_tokens"] == 4000
    with work.queue.connection() as conn:
        intent = conn.execute(
            "SELECT event_id,payload_sha FROM operational_phase_events "
            "WHERE permit_id='count' AND kind='COUNT_INTENT'"
        ).fetchone()
        prepared = conn.execute(
            "SELECT payload FROM operational_phase_events WHERE permit_id='count' "
            "AND kind='COUNT_DISPATCH_PREPARED'"
        ).fetchone()
        assert (
            json.loads(prepared["payload"])["client_request_id"]
            == (count_result["client_request_id"])
        )
    with fixture.work.queue.connection() as conn:
        _, payload = fixture.host.read_event(conn, fixture.slot, "COUNT_VALID")
    data = payload["proof"]
    data.update(
        count_permit_sha256=count.digest(),
        count_intent_event_id=intent["event_id"],
        count_intent_sha256=intent["payload_sha"],
        generation_body_ref=ref("body", body_raw),
        generation_body_sha256=sha(body_raw),
        count_request_ref=ref("count", count_raw),
        count_request_sha256=sha(count_raw),
        validated_by_host_record_ref=f"intent_{intent['event_id']}",
    )
    proof = CountProof.model_validate(data)
    authority.record_count_proof("count", proof, count_response)
    with work.queue.connection() as conn:
        event = conn.execute(
            "SELECT event_id FROM operational_phase_events WHERE permit_id='count' "
            "AND kind='COUNT_PROOF'"
        ).fetchone()
    bound_data = old_bound.model_dump()
    bound_data["count_proof_sha256"] = proof.digest()
    bound_data["body_sha256"] = sha(body_raw)
    bound = RealCostBound.model_validate(bound_data)
    gen_data = old_generate.model_dump(exclude={"operator_approval"})
    gen_data["scientific"] = count.scientific.model_dump()
    gen_data["inference"] = count.inference.model_dump()
    gen_data["consent"]["transmitted_records"] = [ref("body", body_raw)]
    gen_data["count_parent"].update(
        count_permit_sha256=count.digest(),
        count_proof_sha256=proof.digest(),
        count_intent_event_id=intent["event_id"],
        count_result_event_id=event["event_id"],
        count_proof_ref=f"proof_{event['event_id']}",
    )
    gen_data["economic"]["exact_costbound_ref"] = bound.digest()
    gen_data["economic"]["exact_costbound_sha256"] = bound.digest()
    generate = approve_doc(gen_data, GenerateOncePermit)
    authority.approve_generate(generate, bound)
    Budget(work.ledger).open_month(0, "synthetic opening fixture")
    if reserve:
        authority.reserve_generate("generate", bound, body=body_raw)
    return runner, authority, work, body_raw, bound, request, capture


def test_count_freeze_identity_and_no_network(circuit):
    _, work, authority, runner, count, count_raw, _, response, *_ = circuit
    assert "catalog_refs=[]" in reference_guidance(circuit[10])
    authority.approve_count(count)
    transport = ClosedCountTransport(response)
    result = runner.count("count", count_raw, transport)
    assert result["input_tokens"] == 4000 and transport.calls == 1
    assert transport.last[2] == "/v1/responses/input_tokens"
    assert transport.last[4]["OpenAI-Project"] == "project"
    with work.queue.connection() as conn:
        assert (
            conn.execute(
                "SELECT COUNT(*) FROM operational_phase_events WHERE kind='COUNT_DISPATCH_PREPARED'"
            ).fetchone()[0]
            == 1
        )
    with pytest.raises(ValueError, match="COUNT_ALREADY_ATTEMPTED_NO_RETRY"):
        runner.count("count", count_raw, transport)
    assert transport.calls == 1


def test_count_rejects_body_and_transport_substitution(circuit):
    _, _, authority, runner, count, count_raw, _, response, *_ = circuit
    authority.approve_count(count)
    with pytest.raises(ValueError, match="FROZEN_BODY_CHANGED"):
        runner.count("count", count_raw + b" ", ClosedCountTransport(response))
    with pytest.raises(TypeError, match="CLOSED_COUNT_TRANSPORT_REQUIRED"):
        runner.count("count", count_raw, ClosedGenerateTransport(response))


def test_count_without_permit_cannot_reach_transport(circuit):
    _, _, _, runner, _, count_raw, _, response, *_ = circuit
    transport = ClosedCountTransport(response)
    with pytest.raises(ValueError, match="OPERATIONAL_PERMISSION_REQUIRED"):
        runner.count("count", count_raw, transport)
    assert transport.calls == 0


def test_generate_without_reservation_cannot_reach_transport(circuit):
    runner, _, _, body, bound, request, capture = generation_ready(circuit, reserve=False)
    transport = ClosedGenerateTransport(b"{}")
    with pytest.raises(ValueError, match="LEDGER_BINDING_REQUIRED_OR_CONSUMED"):
        runner.generate("generate", body, transport, bound=bound, request=request, capture=capture)
    assert transport.calls == 0


def test_generate_rejects_body_change_before_intent(circuit):
    runner, _, _, body, bound, request, capture = generation_ready(circuit)
    transport = ClosedGenerateTransport(b"{}")
    with pytest.raises(ValueError, match="FROZEN_BODY_CHANGED"):
        runner.generate(
            "generate",
            body + b" ",
            transport,
            bound=bound,
            request=request,
            capture=capture,
        )
    assert transport.calls == 0


def test_generate_complete_remains_financially_unknown(circuit):
    runner, _, work, body, bound, request, capture = generation_ready(circuit)
    _, response = OfflineResponsesTransport().post(body, timeout_seconds=30)
    transport = ClosedGenerateTransport(response, provider_request_id="req_fixture_01")
    result = runner.generate(
        "generate", body, transport, bound=bound, request=request, capture=capture
    )
    assert result["status"] == "SCIENTIFIC_PASS"
    assert result["financial"] == "UNKNOWN" and transport.calls == 1
    assert result["usage_status"] == "VALID_FIXTURE_ESTIMATE"
    assert result["estimated_cents"] == 5
    assert result["provider_request_id_sha"] == sha(b"req_fixture_01")
    assert runner.reopen_evidence("generate", "GENERATE", result["response_sha"]) == response
    with pytest.raises(ValueError, match="EVIDENCE_JOURNAL_BINDING_MISMATCH"):
        runner.reopen_evidence("generate", "GENERATE", sha(b"unrelated-response"))
    with work.queue.connection() as conn:
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
        evidence = conn.execute(
            "SELECT response_sha,content FROM operational_scientific_evidence "
            "WHERE permit_id='generate'"
        ).fetchone()
        assert evidence["response_sha"] == sha(response) and evidence["content"] == response
        kinds = [
            row[0]
            for row in conn.execute(
                "SELECT kind FROM operational_phase_events WHERE permit_id='generate'"
            )
        ]
        assert "GENERATE_DISPATCH_PREPARED" in kinds
        assert "SCIENCE_REVIEW" in kinds and "WAITING_BILLING" in kinds
        diagnostic = parse(
            conn.execute(
                "SELECT payload FROM operational_phase_events WHERE permit_id='generate' "
                "AND kind='GENERATE_DIAGNOSTIC'"
            ).fetchone()[0]
        )
        assert diagnostic["provider_request_id_sha"] == sha(b"req_fixture_01")
        assert diagnostic["parser"] == diagnostic["schema"] == diagnostic["science"] == "PASS"
        assert diagnostic["usage"] == {
            "input_tokens": 100,
            "output_tokens": 200,
            "reasoning_tokens": 0,
        }
    with work.ledger.connection() as conn:
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
        row = conn.execute("SELECT status,reserved_cents,actual_cents FROM api_calls").fetchone()
        assert tuple(row) == ("UNKNOWN", 5, None)
    with pytest.raises(ValueError, match="LEDGER_BINDING_REQUIRED_OR_CONSUMED"):
        runner.generate("generate", body, transport, bound=bound, request=request, capture=capture)
    assert transport.calls == 1


@pytest.mark.parametrize("variant", ["missing", "invalid", "reasoning"])
def test_usage_never_settles_without_invoice(circuit, variant):
    runner, _, work, body, bound, request, capture = generation_ready(circuit)
    _, raw = OfflineResponsesTransport().post(body, timeout_seconds=30)
    data = parse(raw)
    if variant == "missing":
        data.pop("usage")
    elif variant == "invalid":
        data["usage"]["total_tokens"] += 1
    else:
        data["usage"]["output_tokens_details"] = {"reasoning_tokens": 50}
    result = runner.generate(
        "generate",
        body,
        ClosedGenerateTransport(wire(data)),
        bound=bound,
        request=request,
        capture=capture,
    )
    assert result["status"] == "SCIENTIFIC_PASS"
    assert (
        result["usage_status"]
        == {"missing": "MISSING", "invalid": "INVALID", "reasoning": "VALID_FIXTURE_ESTIMATE"}[
            variant
        ]
    )
    assert (
        result["estimated_cents"] is None
        if variant != "reasoning"
        else result["estimated_cents"] == 5
    )
    with work.ledger.connection() as conn:
        assert tuple(
            conn.execute("SELECT status,reserved_cents,actual_cents FROM api_calls").fetchone()
        ) == ("UNKNOWN", 5, None)


def test_invented_catalog_reference_is_preserved_and_rejected(circuit):
    runner, _, work, body, bound, request, capture = generation_ready(circuit)
    _, raw = OfflineResponsesTransport().post(body, timeout_seconds=30)
    data = parse(raw)
    hypothesis = parse(data["output"][0]["content"][0]["text"])
    hypothesis["candidates"][0]["catalog_refs"] = [
        {
            "entity_type": "strategy",
            "entity_id": "synthetic_ohlcv_v1",
            "record_fingerprint": None,
            "checkpoint": None,
            "effective_status": "UNKNOWN",
        }
    ]
    data["output"][0]["content"][0]["text"] = wire(hypothesis).decode()
    response = wire(data)
    result = runner.generate(
        "generate",
        body,
        ClosedGenerateTransport(response),
        bound=bound,
        request=request,
        capture=capture,
    )
    assert result["status"] == "SCIENTIFIC_FAIL"
    assert result["code"] == "INVENTED_REFERENCE"
    assert runner.reopen_evidence("generate", "GENERATE", result["response_sha"]) == response
    with work.queue.connection() as conn:
        evidence = conn.execute(
            "SELECT response_sha,content FROM operational_scientific_evidence "
            "WHERE permit_id='generate'"
        ).fetchone()
        assert evidence["response_sha"] == sha(response) and evidence["content"] == response
        review = parse(
            conn.execute(
                "SELECT payload FROM operational_phase_events WHERE permit_id='generate' "
                "AND kind='SCIENCE_REVIEW'"
            ).fetchone()[0]
        )
        assert review["status"] == "FAIL" and review["code"] == "INVENTED_REFERENCE"


def test_invalid_schema_keeps_evidence_and_unknown(circuit):
    runner, _, work, body, bound, request, capture = generation_ready(circuit)
    _, raw = OfflineResponsesTransport().post(body, timeout_seconds=30)
    data = parse(raw)
    hypothesis = parse(data["output"][0]["content"][0]["text"])
    hypothesis["contract_kind"] = "WrongContract"
    data["output"][0]["content"][0]["text"] = wire(hypothesis).decode()
    result = runner.generate(
        "generate",
        body,
        ClosedGenerateTransport(wire(data)),
        bound=bound,
        request=request,
        capture=capture,
    )
    assert result["status"] == "SCIENTIFIC_FAIL"
    with work.queue.connection() as conn:
        diagnostic = parse(
            conn.execute(
                "SELECT payload FROM operational_phase_events WHERE permit_id='generate' "
                "AND kind='GENERATE_DIAGNOSTIC'"
            ).fetchone()[0]
        )
        assert diagnostic["parser"] == "PASS"
        assert diagnostic["schema"] == "NOT_RUN" and diagnostic["science"] == "NOT_RUN"
    with work.ledger.connection() as conn:
        assert tuple(
            conn.execute("SELECT status,reserved_cents,actual_cents FROM api_calls").fetchone()
        ) == ("UNKNOWN", 5, None)


def test_malformed_response_cannot_be_saved_or_replayed(circuit):
    runner, _, work, body, bound, request, capture = generation_ready(circuit)
    transport = ClosedGenerateTransport(b'{"output": [')
    result = runner.generate(
        "generate", body, transport, bound=bound, request=request, capture=capture
    )
    assert result == {"status": "INCOMPLETE_EVIDENCE", "financial": "UNKNOWN"}
    assert transport.calls == 1
    with work.queue.connection() as conn:
        assert (
            conn.execute(
                "SELECT COUNT(*) FROM operational_phase_events WHERE kind='SCIENCE_REVIEW'"
            ).fetchone()[0]
            == 0
        )
    with work.ledger.connection() as conn:
        assert tuple(
            conn.execute("SELECT status,reserved_cents,actual_cents FROM api_calls").fetchone()
        ) == ("UNKNOWN", 5, None)
    with pytest.raises(ValueError, match="LEDGER_BINDING_REQUIRED_OR_CONSUMED"):
        runner.generate("generate", body, transport, bound=bound, request=request, capture=capture)
    assert transport.calls == 1


def test_evidence_write_failure_marks_incomplete_and_no_replay(circuit, monkeypatch):
    runner, _, work, body, bound, request, capture = generation_ready(circuit)
    _, raw = OfflineResponsesTransport().post(body, timeout_seconds=30)
    capture_calls = []

    def failed_capture(*args, **kwargs):
        capture_calls.append((args, kwargs))
        raise OSError("synthetic disk failure")

    monkeypatch.setattr(runner, "_capture", failed_capture)
    transport = ClosedGenerateTransport(raw)
    result = runner.generate(
        "generate", body, transport, bound=bound, request=request, capture=capture
    )
    assert result == {"status": "INCOMPLETE_EVIDENCE", "financial": "UNKNOWN"}
    assert len(capture_calls) == 1
    assert capture_calls[0][0][1:] == ("GENERATE", raw)
    assert set(capture_calls[0][1]) == {"authorized_max"}
    with work.queue.connection() as conn:
        assert (
            conn.execute(
                "SELECT COUNT(*) FROM operational_phase_events WHERE kind='SCIENCE_REVIEW'"
            ).fetchone()[0]
            == 0
        )
        diagnostic = parse(
            conn.execute(
                "SELECT payload FROM operational_phase_events WHERE kind='GENERATE_DIAGNOSTIC'"
            ).fetchone()[0]
        )
        assert diagnostic["stage"] == "EVIDENCE_FAILURE"
        assert diagnostic["code"] == "OSError"
    with work.ledger.connection() as conn:
        assert tuple(
            conn.execute("SELECT status,reserved_cents,actual_cents FROM api_calls").fetchone()
        ) == ("UNKNOWN", 5, None)
    with pytest.raises(ValueError, match="LEDGER_BINDING_REQUIRED_OR_CONSUMED"):
        runner.generate("generate", body, transport, bound=bound, request=request, capture=capture)
    assert transport.calls == 1


def test_journal_evidence_write_failure_keeps_unknown(circuit, monkeypatch):
    runner, authority, work, body, bound, request, capture = generation_ready(circuit)
    _, raw = OfflineResponsesTransport().post(body, timeout_seconds=30)

    def failed_store(*_args):
        raise sqlite3.OperationalError("SYNTHETIC_JOURNAL_WRITE_FAILURE")

    monkeypatch.setattr(authority, "record_scientific_evidence", failed_store)
    transport = ClosedGenerateTransport(raw)
    result = runner.generate(
        "generate", body, transport, bound=bound, request=request, capture=capture
    )
    assert result == {"status": "INCOMPLETE_EVIDENCE", "financial": "UNKNOWN"}
    with work.queue.connection() as conn:
        assert (
            conn.execute(
                "SELECT COUNT(*) FROM operational_phase_events WHERE kind='SCIENCE_REVIEW'"
            ).fetchone()[0]
            == 0
        )
        assert (
            conn.execute("SELECT COUNT(*) FROM operational_scientific_evidence").fetchone()[0] == 0
        )
    with work.ledger.connection() as conn:
        assert tuple(
            conn.execute("SELECT status,reserved_cents,actual_cents FROM api_calls").fetchone()
        ) == ("UNKNOWN", 5, None)
    with pytest.raises(ValueError, match="LEDGER_BINDING_REQUIRED_OR_CONSUMED"):
        runner.generate("generate", body, transport, bound=bound, request=request, capture=capture)
    assert transport.calls == 1


def test_authorized_response_byte_limit_precedes_science(circuit):
    runner, _, work, body, bound, request, capture = generation_ready(circuit)
    _, raw = OfflineResponsesTransport().post(body, timeout_seconds=30)
    data = parse(raw)
    data["padding"] = "x" * 70000
    oversized = wire(data)
    assert len(oversized) > 65536
    transport = ClosedGenerateTransport(oversized)
    result = runner.generate(
        "generate", body, transport, bound=bound, request=request, capture=capture
    )
    assert result == {"status": "INCOMPLETE_EVIDENCE", "financial": "UNKNOWN"}
    with work.queue.connection() as conn:
        assert (
            conn.execute(
                "SELECT COUNT(*) FROM operational_phase_events WHERE kind='SCIENCE_REVIEW'"
            ).fetchone()[0]
            == 0
        )
        diagnostic = parse(
            conn.execute(
                "SELECT payload FROM operational_phase_events WHERE kind='GENERATE_DIAGNOSTIC'"
            ).fetchone()[0]
        )
        assert diagnostic["stage"] == "EVIDENCE_FAILURE"
        assert diagnostic["response_sha"] == sha(oversized)
    with work.ledger.connection() as conn:
        assert tuple(
            conn.execute("SELECT status,reserved_cents,actual_cents FROM api_calls").fetchone()
        ) == ("UNKNOWN", 5, None)
    with pytest.raises(ValueError, match="LEDGER_BINDING_REQUIRED_OR_CONSUMED"):
        runner.generate("generate", body, transport, bound=bound, request=request, capture=capture)
    assert transport.calls == 1


@pytest.mark.parametrize("damage", ["missing", "corrupt"])
def test_auxiliary_evidence_damage_allows_sqlite_pass(circuit, monkeypatch, damage):
    runner, authority, work, body, bound, request, capture = generation_ready(circuit)
    _, raw = OfflineResponsesTransport().post(body, timeout_seconds=30)
    original = authority.record_result_reference

    def remove_after_reference(permit_id, digest):
        original(permit_id, digest)
        path = work.root / "scientific-evidence" / f"{permit_id}-GENERATE-{digest}.json"
        if damage == "missing":
            path.unlink()
        else:
            path.write_bytes(b"{}")

    monkeypatch.setattr(authority, "record_result_reference", remove_after_reference)
    transport = ClosedGenerateTransport(raw)
    result = runner.generate(
        "generate", body, transport, bound=bound, request=request, capture=capture
    )
    assert result["status"] == "SCIENTIFIC_PASS"
    assert result["financial"] == "UNKNOWN"
    with work.queue.connection() as conn:
        review = parse(
            conn.execute(
                "SELECT payload FROM operational_phase_events WHERE kind='SCIENCE_REVIEW'"
            ).fetchone()[0]
        )
        assert review["status"] == "PASS"
    with work.ledger.connection() as conn:
        assert tuple(
            conn.execute("SELECT status,reserved_cents,actual_cents FROM api_calls").fetchone()
        ) == ("UNKNOWN", 5, None)
    with pytest.raises(ValueError, match="LEDGER_BINDING_REQUIRED_OR_CONSUMED"):
        runner.generate("generate", body, transport, bound=bound, request=request, capture=capture)
    assert transport.calls == 1


@pytest.mark.parametrize("loss", ["remove", "replace", "read_error"])
def test_auxiliary_loss_after_reopen_allows_sqlite_pass(circuit, monkeypatch, loss):
    runner, _, work, body, bound, request, capture = generation_ready(circuit)
    _, raw = OfflineResponsesTransport().post(body, timeout_seconds=30)
    original = runner.reopen_evidence

    def lose_after_reopen(permit_id, phase, digest):
        verified = original(permit_id, phase, digest)
        path = work.root / "scientific-evidence" / f"{permit_id}-{phase}-{digest}.json"
        if loss == "remove":
            path.unlink()
        elif loss == "replace":
            replacement = path.with_suffix(".replacement")
            replacement.write_bytes(b"{}")
            os.replace(replacement, path)
        else:
            read_bytes = Path.read_bytes

            def unavailable(file):
                if file == path:
                    raise OSError("SYNTHETIC_EVIDENCE_READ_FAILURE")
                return read_bytes(file)

            monkeypatch.setattr(Path, "read_bytes", unavailable)
        return verified

    monkeypatch.setattr(runner, "reopen_evidence", lose_after_reopen)
    transport = ClosedGenerateTransport(raw)
    result = runner.generate(
        "generate", body, transport, bound=bound, request=request, capture=capture
    )
    assert result["status"] == "SCIENTIFIC_PASS"
    assert result["financial"] == "UNKNOWN"
    with work.queue.connection() as conn:
        review = parse(
            conn.execute(
                "SELECT payload FROM operational_phase_events WHERE kind='SCIENCE_REVIEW'"
            ).fetchone()[0]
        )
        assert review["status"] == "PASS"
        stored = conn.execute(
            "SELECT response_sha,content FROM operational_scientific_evidence "
            "WHERE permit_id='generate'"
        ).fetchone()
        assert stored["response_sha"] == sha(raw) and stored["content"] == raw
    with work.ledger.connection() as conn:
        assert tuple(
            conn.execute("SELECT status,reserved_cents,actual_cents FROM api_calls").fetchone()
        ) == ("UNKNOWN", 5, None)
    reopened = OperationalWorkspace(work.authorized_root, work.root)
    with reopened.queue.connection() as conn:
        assert (
            conn.execute(
                "SELECT COUNT(*) FROM operational_phase_events "
                "WHERE kind='SCIENCE_REVIEW' AND payload LIKE '%\"PASS\"%'"
            ).fetchone()[0]
            == 1
        )
    with pytest.raises(ValueError, match="LEDGER_BINDING_REQUIRED_OR_CONSUMED"):
        runner.generate("generate", body, transport, bound=bound, request=request, capture=capture)
    assert transport.calls == 1


def test_interruption_before_science_pass_keeps_durable_evidence_and_unknown(circuit, monkeypatch):
    runner, authority, work, body, bound, request, capture = generation_ready(circuit)
    _, raw = OfflineResponsesTransport().post(body, timeout_seconds=30)
    original = authority.record_science_review

    def interrupted(permit_id, response_sha, *, status, code):
        if status == "PASS":
            raise KeyboardInterrupt("SYNTHETIC_BEFORE_SCIENCE_COMMIT")
        return original(permit_id, response_sha, status=status, code=code)

    monkeypatch.setattr(authority, "record_science_review", interrupted)
    transport = ClosedGenerateTransport(raw)
    with pytest.raises(KeyboardInterrupt, match="SYNTHETIC_BEFORE_SCIENCE_COMMIT"):
        runner.generate("generate", body, transport, bound=bound, request=request, capture=capture)
    with work.queue.connection() as conn:
        assert (
            conn.execute(
                "SELECT COUNT(*) FROM operational_phase_events WHERE kind='SCIENCE_REVIEW'"
            ).fetchone()[0]
            == 0
        )
        assert (
            conn.execute(
                "SELECT content FROM operational_scientific_evidence WHERE permit_id='generate'"
            ).fetchone()[0]
            == raw
        )
    with work.ledger.connection() as conn:
        assert conn.execute("SELECT status FROM api_calls").fetchone()[0] == "UNKNOWN"
    with pytest.raises(ValueError, match="LEDGER_BINDING_REQUIRED_OR_CONSUMED"):
        runner.generate("generate", body, transport, bound=bound, request=request, capture=capture)
    assert transport.calls == 1


def test_timeout_blocks_replay_and_preserves_reservation(circuit):
    runner, _, work, body, bound, request, capture = generation_ready(circuit)
    transport = ClosedGenerateTransport(b"{}", failure="timeout")
    with pytest.raises(TimeoutError):
        runner.generate("generate", body, transport, bound=bound, request=request, capture=capture)
    assert transport.calls == 1
    with work.ledger.connection() as conn:
        assert tuple(
            conn.execute("SELECT status,reserved_cents,actual_cents FROM api_calls").fetchone()
        ) == ("UNKNOWN", 5, None)
    with pytest.raises(ValueError, match="LEDGER_BINDING_REQUIRED_OR_CONSUMED"):
        runner.generate("generate", body, transport, bound=bound, request=request, capture=capture)
    assert transport.calls == 1


@pytest.mark.parametrize("field", ["model", "service_tier"])
def test_observed_model_or_tier_mismatch_is_durable(circuit, field):
    runner, _, work, body, bound, request, capture = generation_ready(circuit)
    _, raw = OfflineResponsesTransport().post(body, timeout_seconds=30)
    data = parse(raw)
    data[field] = "unexpected"
    result = runner.generate(
        "generate",
        body,
        ClosedGenerateTransport(wire(data)),
        bound=bound,
        request=request,
        capture=capture,
    )
    assert result["status"] == "SCIENTIFIC_FAIL"
    with work.queue.connection() as conn:
        diagnostic = parse(
            conn.execute(
                "SELECT payload FROM operational_phase_events WHERE kind='GENERATE_DIAGNOSTIC'"
            ).fetchone()[0]
        )
        assert diagnostic["observed_model" if field == "model" else "observed_tier"] == ("MISMATCH")
    with work.ledger.connection() as conn:
        assert conn.execute("SELECT status FROM api_calls").fetchone()[0] == "UNKNOWN"


def test_count_timeout_remains_consumed_after_reopen(circuit):
    _, work, authority, runner, count, count_raw, _, response, *_ = circuit
    authority.approve_count(count)
    transport = ClosedCountTransport(response, failure="timeout")
    with pytest.raises(TimeoutError):
        runner.count("count", count_raw, transport)
    reopened = OperationalWorkspace(work.authorized_root, work.root)
    with reopened.queue.connection() as conn:
        kinds = [
            row[0]
            for row in conn.execute(
                "SELECT kind FROM operational_phase_events WHERE permit_id='count'"
            )
        ]
        assert "COUNT_INTENT" in kinds and "COUNT_UNKNOWN" in kinds
        assert "COUNT_DIAGNOSTIC" in kinds and "COUNT_PROOF" not in kinds
    with pytest.raises(ValueError, match="COUNT_ALREADY_ATTEMPTED_NO_RETRY"):
        runner.count("count", count_raw, transport)
    assert transport.calls == 1


def test_http_error_is_captured_without_settlement(circuit):
    runner, _, work, body, bound, request, capture = generation_ready(circuit)
    transport = ClosedGenerateTransport(wire({"error": "fixture rate limit"}), status=429)
    result = runner.generate(
        "generate", body, transport, bound=bound, request=request, capture=capture
    )
    assert result["status"] == "SCIENTIFIC_FAIL"
    with work.queue.connection() as conn:
        diagnostic = parse(
            conn.execute(
                "SELECT payload FROM operational_phase_events WHERE kind='GENERATE_DIAGNOSTIC'"
            ).fetchone()[0]
        )
        assert diagnostic["http_status"] == 429
        assert diagnostic["code"] == "RESPONSES_HTTP_ERROR"
    with work.ledger.connection() as conn:
        assert tuple(
            conn.execute("SELECT status,reserved_cents,actual_cents FROM api_calls").fetchone()
        ) == ("UNKNOWN", 5, None)


def test_known_secret_is_not_persisted(circuit):
    _, authority, work, body, bound, request, capture = generation_ready(circuit)
    secret = "fixture_secret_canary_0123456789"
    runner = OperationalResponses(authority, known_test_secrets=(secret,))
    _, raw = OfflineResponsesTransport().post(body, timeout_seconds=30)
    data = parse(raw)
    data["id"] = secret
    result = runner.generate(
        "generate",
        body,
        ClosedGenerateTransport(wire(data)),
        bound=bound,
        request=request,
        capture=capture,
    )
    assert result["status"] == "INCOMPLETE_EVIDENCE"
    assert secret.encode() not in work.queue.path.read_bytes()
    assert secret.encode() not in work.ledger.path.read_bytes()
    evidence = work.root / "scientific-evidence"
    assert not evidence.exists() or all(
        secret.encode() not in p.read_bytes() for p in evidence.iterdir()
    )


def test_ledger_divergence_blocks_before_transport(circuit):
    runner, _, work, body, bound, request, capture = generation_ready(circuit)
    with work.ledger.transaction() as conn:
        conn.execute("UPDATE api_calls SET status='UNKNOWN' WHERE status='RESERVED'")
    transport = ClosedGenerateTransport(b"{}")
    with pytest.raises(ValueError, match="LEDGER_BINDING_MISMATCH"):
        runner.generate("generate", body, transport, bound=bound, request=request, capture=capture)
    assert transport.calls == 0


def test_reopen_after_intent_keeps_unknown_without_dispatch(circuit):
    _, authority, work, _, _, _, _ = generation_ready(circuit)
    authority.generate_intent("generate")
    reopened = OperationalWorkspace(work.authorized_root, work.root)
    recovered = AgentJournal(reopened).operational_authority(host_verifier=circuit[-1])
    recovered.mark_unknown("generate")
    with reopened.queue.connection() as conn:
        assert (
            conn.execute(
                "SELECT COUNT(*) FROM operational_phase_events "
                "WHERE kind='GENERATE_DISPATCH_PREPARED'"
            ).fetchone()[0]
            == 0
        )
    with reopened.ledger.connection() as conn:
        assert tuple(
            conn.execute("SELECT status,reserved_cents,actual_cents FROM api_calls").fetchone()
        ) == ("UNKNOWN", 5, None)
    with pytest.raises(ValueError, match="LEDGER_BINDING_REQUIRED_OR_CONSUMED"):
        recovered.generate_intent("generate")


def test_recover_captured_response_after_journal_cut(circuit, monkeypatch):
    runner, authority, work, body, bound, request, capture = generation_ready(circuit)
    _, raw = OfflineResponsesTransport().post(body, timeout_seconds=30)
    transport = ClosedGenerateTransport(raw)
    original = authority.record_result_reference

    def interrupted(permit_id, digest):
        original(permit_id, digest, fault="after_journal")

    monkeypatch.setattr(authority, "record_result_reference", interrupted)
    with pytest.raises(RuntimeError, match="INJECTED_AFTER_RESULT_EVENT"):
        runner.generate("generate", body, transport, bound=bound, request=request, capture=capture)
    assert transport.calls == 1
    with work.ledger.connection() as conn:
        assert conn.execute("SELECT status FROM api_calls").fetchone()[0] == "RESERVED"
    reopened = OperationalWorkspace(work.authorized_root, work.root)
    recovered = AgentJournal(reopened).operational_authority(host_verifier=circuit[-1])
    recovered.record_result_reference("generate", sha(raw))
    reread = OperationalResponses(recovered).reopen_evidence("generate", "GENERATE", sha(raw))
    assert reread == raw
    with reopened.ledger.connection() as conn:
        assert tuple(
            conn.execute("SELECT status,reserved_cents,actual_cents FROM api_calls").fetchone()
        ) == ("UNKNOWN", 5, None)
    with pytest.raises(ValueError, match="LEDGER_BINDING_REQUIRED_OR_CONSUMED"):
        recovered.generate_intent("generate")


def test_two_processes_consume_one_generate_intent(circuit):
    _, _, work, _, _, _, _ = generation_ready(circuit)
    ctx = get_context("spawn")
    barrier = ctx.Barrier(2)
    results = ctx.Queue()
    processes = [
        ctx.Process(
            target=_consume_generate_in_process,
            args=(work.authorized_root, work.root, barrier, results),
        )
        for _ in range(2)
    ]
    for process in processes:
        process.start()
    for process in processes:
        process.join(20)
        assert process.exitcode == 0
    outcomes = [results.get(timeout=2) for _ in range(2)]
    assert outcomes.count("INTENT") == 1
    assert next(value for value in outcomes if value != "INTENT") in {
        "LEDGER_BINDING_REQUIRED_OR_CONSUMED",
        "GENERATE_ALREADY_INTENDED_NO_RETRY",
    }
    with work.queue.connection() as conn:
        assert (
            conn.execute(
                "SELECT COUNT(*) FROM operational_phase_events WHERE kind='GENERATE_INTENT'"
            ).fetchone()[0]
            == 1
        )
    with work.ledger.connection() as conn:
        assert conn.execute("SELECT COUNT(*) FROM api_calls").fetchone()[0] == 1
        assert conn.execute("SELECT status FROM api_calls").fetchone()[0] == "RESERVED"


@pytest.mark.parametrize("damage", ["missing", "content", "digest", "binding"])
@pytest.mark.parametrize("stage", ["before_reopen", "before_pass"])
def test_sqlite_evidence_damage_blocks_pass(circuit, monkeypatch, damage, stage):
    runner, authority, work, body, bound, request, capture = generation_ready(circuit)
    _, raw = OfflineResponsesTransport().post(body, timeout_seconds=30)

    def corrupt():
        # Simulate storage damage only in this disposable synthetic database.
        with work.queue.transaction() as conn:
            conn.execute("DROP TRIGGER operational_evidence_update")
            conn.execute("DROP TRIGGER operational_evidence_delete")
            if damage == "missing":
                conn.execute("DELETE FROM operational_scientific_evidence")
            elif damage == "content":
                conn.execute("UPDATE operational_scientific_evidence SET content=?", (b"{}",))
            elif damage == "digest":
                conn.execute(
                    "UPDATE operational_scientific_evidence SET response_sha=?", ("0" * 64,)
                )
            else:
                conn.execute("PRAGMA defer_foreign_keys=ON")
                conn.execute("UPDATE operational_scientific_evidence SET permit_id='count'")

    if stage == "before_reopen":
        original = authority.record_result_reference

        def damaged_reference(permit_id, digest):
            original(permit_id, digest)
            corrupt()

        monkeypatch.setattr(authority, "record_result_reference", damaged_reference)
    else:
        original = runner.reopen_evidence

        def damaged_reopen(permit_id, phase, digest):
            verified = original(permit_id, phase, digest)
            corrupt()
            return verified

        monkeypatch.setattr(runner, "reopen_evidence", damaged_reopen)
    transport = ClosedGenerateTransport(raw)
    result = runner.generate(
        "generate", body, transport, bound=bound, request=request, capture=capture
    )
    assert result == {"status": "INCOMPLETE_EVIDENCE", "financial": "UNKNOWN"}
    with work.queue.connection() as conn:
        review = parse(
            conn.execute(
                "SELECT payload FROM operational_phase_events WHERE kind='SCIENCE_REVIEW'"
            ).fetchone()[0]
        )
        assert review["status"] == "INCOMPLETE_EVIDENCE"
    with work.ledger.connection() as conn:
        assert tuple(
            conn.execute("SELECT status,reserved_cents,actual_cents FROM api_calls").fetchone()
        ) == ("UNKNOWN", 5, None)
    with pytest.raises(ValueError, match="LEDGER_BINDING_REQUIRED_OR_CONSUMED"):
        runner.generate("generate", body, transport, bound=bound, request=request, capture=capture)
    assert transport.calls == 1


def test_auxiliary_write_failure_allows_durable_sqlite_pass(circuit, monkeypatch):
    runner, _, work, body, bound, request, capture = generation_ready(circuit)
    _, raw = OfflineResponsesTransport().post(body, timeout_seconds=30)

    def unavailable(*args):
        raise OSError("SYNTHETIC_AUXILIARY_WRITE_FAILURE")

    monkeypatch.setattr(runner, "_archive", unavailable)
    transport = ClosedGenerateTransport(raw)
    result = runner.generate(
        "generate", body, transport, bound=bound, request=request, capture=capture
    )
    assert result["status"] == "SCIENTIFIC_PASS"
    reopened = OperationalWorkspace(work.authorized_root, work.root)
    recovered = AgentJournal(reopened).operational_authority(host_verifier=circuit[-1])
    assert OperationalResponses(recovered).reopen_evidence("generate", "GENERATE", sha(raw)) == raw
    with reopened.ledger.connection() as conn:
        assert tuple(
            conn.execute("SELECT status,reserved_cents,actual_cents FROM api_calls").fetchone()
        ) == ("UNKNOWN", 5, None)
    with pytest.raises(ValueError, match="LEDGER_BINDING_REQUIRED_OR_CONSUMED"):
        runner.generate("generate", body, transport, bound=bound, request=request, capture=capture)
    assert transport.calls == 1
