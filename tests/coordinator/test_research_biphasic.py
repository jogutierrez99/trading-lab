"""Exercise the coordinator's durable offline route, including independent processes."""

import sqlite3
from multiprocessing import get_context

import pytest
from pydantic import SecretStr

from tests.coordinator.test_real_admission import Fixture, wire
from trading_lab_agents.context import ContextLimits, ResearchError
from trading_lab_agents.openai_http import OpenAIHTTPTransport
from trading_lab_agents.openai_researcher import OfflineResponsesTransport
from trading_lab_catalog.verification import parse
from trading_lab_orchestration.agent_coordinator import AgentCoordinator
from trading_lab_orchestration.agent_store import SimulationWorkspace
from trading_lab_orchestration.real_permits import CountProof, RealCostBound
from trading_lab_orchestration.research_biphasic import OfflineCountTransport


@pytest.fixture
def circuit(setup, tmp_path):
    from catalog_read_support import make_catalogue

    def controller(workspace):
        catalog = make_catalogue(workspace.root / "research-catalog", audited=True)
        return AgentCoordinator(workspace, catalog[0].path)

    return Fixture(setup, tmp_path, controller_factory=controller)


def reopen(circuit):
    return AgentCoordinator(
        SimulationWorkspace(circuit.work.root, admission_copy=True), circuit.controller.catalogue
    )


def count(circuit, transport=None):
    circuit.host.approve(circuit.count, actor="operator")
    return circuit.controller.count_research_offline(
        circuit.req, "count", transport if transport is not None else OfflineCountTransport()
    )


def approval(circuit, outcome=None):
    if outcome is None:
        outcome = count(circuit)
    proof = CountProof.model_validate(outcome["proof"])
    return circuit.generation_for(proof, outcome["event_id"], outcome["event_key"])


def finance(circuit):
    uri = circuit.work.ledger.path.as_uri() + "?mode=ro"
    with sqlite3.connect(uri, uri=True) as conn:
        conn.execute("PRAGMA query_only=ON")
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        return conn.execute(
            "SELECT status,reserved_cents,actual_cents FROM api_calls ORDER BY call_id"
        ).fetchall()


def test_biphasic_hypothesis_ready_for_review(circuit):
    counter, generator = OfflineCountTransport(), OfflineResponsesTransport()
    outcome = count(circuit, counter)
    assert counter.calls == 1
    with circuit.work.queue.connection() as conn:
        _, records, _ = circuit.host.common(conn, circuit.count)
    assert counter.last_body == records["count"].encode()
    assert finance(circuit) == []
    permit, bound = approval(circuit, outcome)
    with pytest.raises(ValueError, match="HOST_PERMISSION_REQUIRED"):
        circuit.controller.generate_research_offline(circuit.req, "generate", bound, generator)
    assert generator.calls == 0
    circuit.host.approve(permit, actor="operator", bound=bound)
    result = circuit.controller.generate_research_offline(circuit.req, "generate", bound, generator)
    assert result["status"] == "COMPLETE", result["result"]["error_code"]
    assert generator.last_body == records["body"].encode()
    assert result["result"]["hypothesis"]["status"] == "HYPOTHESIS_PROPOSED"
    assert result["result"]["receipt"]["execution"] == "OFFLINE_FIXTURE"
    assert result["result"]["receipt"]["provider_metadata"]["observation"]["usage"] == {
        "input_tokens": 100,
        "output_tokens": 200,
        "scope": "OFFLINE_FIXTURE_NOT_REAL_BILLING",
    }
    assert result["result"]["receipt"]["operational_effects"] == []
    assert finance(circuit) == [("UNKNOWN", 5, None)]
    restored = reopen(circuit)
    assert restored.count_research_offline(circuit.req, "count", counter) == outcome
    assert restored.generate_research_offline(circuit.req, "generate", bound, generator) == result
    assert generator.calls == counter.calls == 1
    assert restored._book(circuit.req).export(circuit.req) == result["receipt"]["book"]
    with pytest.raises(ValueError, match="REVIEW_ONLY"):
        restored.design_binding(circuit.req, "anything", None)
    with circuit.work.queue.connection() as conn:
        assert conn.execute("SELECT COUNT(*) FROM agent_operations").fetchone()[0] == 1
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"


@pytest.mark.parametrize(
    "cut,calls",
    [("COUNT_BEFORE_INTENT", 0), ("COUNT_AFTER_INTENT", 0), ("COUNT_AFTER_RESPONSE", 1)],
)
def test_count_cuts(circuit, monkeypatch, cut, calls):
    transport = OfflineCountTransport()

    def interrupt(point):
        if point == cut:
            raise KeyboardInterrupt

    monkeypatch.setattr(circuit.controller, "fault", interrupt)
    with pytest.raises(KeyboardInterrupt):
        count(circuit, transport)
    assert transport.calls == calls
    result = reopen(circuit).count_research_offline(circuit.req, "count", transport)
    if cut == "COUNT_BEFORE_INTENT":
        assert result["status"] == "COUNT_VALID" and transport.calls == 1
    else:
        assert result["status"] == "COUNT_UNCERTAIN" and transport.calls == calls
    assert finance(circuit) == []


@pytest.mark.parametrize(
    "cut,calls,financial",
    [
        ("GENERATE_BEFORE_RESERVATION", 0, []),
        ("GENERATE_AFTER_LEDGER_RESERVATION", 0, [("RESERVED", 5, None)]),
        ("GENERATE_AFTER_INTENT", 0, [("RESERVED", 5, None)]),
        ("GENERATE_AFTER_RESPONSE", 1, [("UNKNOWN", 5, None)]),
        ("GENERATE_AFTER_COMMIT", 1, [("UNKNOWN", 5, None)]),
    ],
)
def test_generate_cuts(circuit, monkeypatch, cut, calls, financial):
    permit, bound = approval(circuit)
    circuit.host.approve(permit, actor="operator", bound=bound)
    transport = OfflineResponsesTransport()

    def interrupt(point):
        if point == cut:
            raise KeyboardInterrupt

    monkeypatch.setattr(circuit.controller, "fault", interrupt)
    with pytest.raises(KeyboardInterrupt):
        circuit.controller.generate_research_offline(circuit.req, "generate", bound, transport)
    assert transport.calls == calls
    assert finance(circuit) == financial
    saved = reopen(circuit).generate_research_offline(circuit.req, "generate", bound, transport)
    if not financial:
        assert saved["status"] == "COMPLETE" and transport.calls == 1
    else:
        assert saved["status"] == (
            "COMPLETE" if cut == "GENERATE_AFTER_COMMIT" else "RECONCILIATION_REQUIRED"
        )
        assert transport.calls == calls
        assert finance(circuit) == financial


@pytest.mark.parametrize(
    "response",
    [
        b'{"object":"response.input_tokens","input_tokens":true}',
        b'{"object":"response.input_tokens","input_tokens":4001}',
        b'{"object":"response.input_tokens","input_tokens":4,"extra":1}',
    ],
)
def test_invalid_count_cannot_be_replayed(circuit, response):
    fake = OfflineCountTransport(response=response)
    assert count(circuit, fake)["status"] == "COUNT_UNCERTAIN"
    assert reopen(circuit).count_research_offline(circuit.req, "count", fake)["proof"] is None
    assert finance(circuit) == [] and fake.calls == 1


def test_generate_timeout_retains_uncertain_charge(circuit):
    permit, bound = approval(circuit)
    circuit.host.approve(permit, actor="operator", bound=bound)
    fake = OfflineResponsesTransport(scenario="timeout")
    result = circuit.controller.generate_research_offline(circuit.req, "generate", bound, fake)
    assert result["status"] == "UNKNOWN" and result["result"]["hypothesis"] is None
    assert finance(circuit) == [("UNKNOWN", 5, None)]
    assert reopen(circuit).generate_research_offline(circuit.req, "generate", bound, fake) == result
    assert fake.calls == 1


@pytest.mark.parametrize("where", ["id", "hypothesis", "scientific"])
def test_invalid_generation_leaves_only_safe_receipt(circuit, where):
    permit, bound = approval(circuit)
    circuit.host.approve(permit, actor="operator", bound=bound)
    with circuit.work.queue.connection() as conn:
        _, records, _ = circuit.host.common(conn, permit)
    _, body = OfflineResponsesTransport().post(records["body"].encode(), timeout_seconds=30)
    envelope = parse(body)
    secret = "b1b_fixture_canary"
    output = envelope["output"][0]["content"][0]
    if where == "id":
        envelope["id"] = secret
        raw = wire(envelope).replace(secret.encode(), rb"\u00621b_fixture_canary")
    else:
        hypothesis = parse(output["text"])
        candidate = hypothesis["candidates"][0]
        if where == "scientific":
            candidate["source_ids"] = ["source_invented"]
            output["text"] = wire(hypothesis).decode()
        else:
            candidate["bias_risks"] = [secret]
            output["text"] = (
                wire(hypothesis).replace(secret.encode(), rb"\u00621b_fixture_canary").decode()
            )
        raw = wire(envelope)
    fake = OfflineResponsesTransport(response=raw)
    result = circuit.controller.generate_research_offline(
        circuit.req, "generate", bound, fake, known_credentials=(SecretStr(secret),)
    )
    assert result["status"] == "BLOCKED"
    assert result["result"]["hypothesis"] is None
    assert result["receipt"]["book"]["response_hex"] is None
    assert "provider_metadata" not in result["result"]["receipt"]
    assert secret not in str(result) and fake.calls == 1
    assert finance(circuit) == [("UNKNOWN", 5, None)]
    restored = reopen(circuit)
    assert restored._book(circuit.req).export(circuit.req) == result["receipt"]["book"]
    for store in (circuit.work.queue, circuit.work.ledger):
        with sqlite3.connect(store.path.as_uri() + "?mode=ro", uri=True) as conn:
            conn.execute("PRAGMA query_only=ON")
            dump = "\n".join(conn.iterdump())
            # Check literal, escaped and hex-encoded variants used by the receipt protocol.
            assert all(
                value not in dump
                for value in (secret, r"\u00621b_fixture_canary", secret.encode().hex(), raw.hex())
            )


def test_closed_transport_and_catalogue_page_limit(circuit):
    assert OpenAIHTTPTransport is not OfflineResponsesTransport
    with pytest.raises(ValueError, match="OFFLINE_COUNT_TRANSPORT_REQUIRED"):
        circuit.controller.count_research_offline(circuit.req, "count", object())
    with pytest.raises(ValueError, match="OFFLINE_RESPONSES_TRANSPORT_REQUIRED"):
        circuit.controller.generate_research_offline(circuit.req, "generate", None, object())
    limited = ContextLimits(page_size=1)
    restricted = AgentCoordinator(circuit.work, circuit.controller.catalogue, limits=limited)
    # Admit a new request under the same one-page scientific policy.
    original, _, payload = circuit.controller._request(circuit.req)
    from trading_lab_agents.context import SourceDocument

    request = original.model_copy(update={"request_id": "page_test"})
    docs = tuple(
        SourceDocument(
            reference_id=d["reference_id"], kind=d["kind"], content=bytes.fromhex(d["content_hex"])
        )
        for d in payload["documents"]
    )
    restricted.admit(wire(request.model_dump(mode="json")), docs, origin_key="page_limit")
    with pytest.raises(ResearchError, match="CONTEXT_PAGE_LIMIT"):
        restricted.prepare_biphasic_research(request.request_id, max_output_tokens=1200)
    assert finance(circuit) == []


def test_expired_generate_cannot_reserve(circuit, monkeypatch):
    from trading_lab_orchestration import admission_phases

    permit, bound = approval(circuit)
    circuit.host.approve(permit, actor="operator", bound=bound)
    monkeypatch.setattr(admission_phases, "now", lambda: permit.validity.expires_at_utc)
    fake = OfflineResponsesTransport()
    with pytest.raises(ValueError, match="PERMIT_EXPIRED"):
        circuit.controller.generate_research_offline(circuit.req, "generate", bound, fake)
    assert fake.calls == 0 and finance(circuit) == []


def test_persistence_fixture_is_not_a_dispatched_count(circuit):
    permit, bound = circuit.prepare_generation()
    circuit.host.approve(permit, actor="operator", bound=bound)
    fake = OfflineResponsesTransport()
    with pytest.raises(ValueError, match="COUNT_ROUTE_CONFLICT"):
        circuit.controller.generate_research_offline(circuit.req, "generate", bound, fake)
    assert fake.calls == 0 and finance(circuit) == []


def compete(root, catalog, request, phase, bound_bytes, barrier, pipe):
    ctl = AgentCoordinator(SimulationWorkspace(root, admission_copy=True), catalog)
    transport = OfflineCountTransport() if phase == "count" else OfflineResponsesTransport()
    barrier.wait(timeout=45)
    try:
        if phase == "count":
            outcome = ctl.count_research_offline(request, "count", transport)
        else:
            bound = RealCostBound.decode(bound_bytes)
            outcome = ctl.generate_research_offline(request, "generate", bound, transport)
        pipe.send((outcome["status"], transport.calls))
    except ValueError as exc:
        pipe.send((str(exc), transport.calls))


@pytest.mark.parametrize("phase", ["count", "generate"])
def test_two_processes_one_effect(circuit, phase):
    bound_bytes = None
    if phase == "generate":
        permit, bound = approval(circuit)
        circuit.host.approve(permit, actor="operator", bound=bound)
        bound_bytes = bound.wire()
    else:
        circuit.host.approve(circuit.count, actor="operator")
    ctx = get_context("spawn")
    barrier = ctx.Barrier(2)
    workers = []
    for _ in range(2):
        reader, writer = ctx.Pipe(duplex=False)
        process = ctx.Process(
            target=compete,
            args=(
                circuit.work.root,
                circuit.controller.catalogue,
                circuit.req,
                phase,
                bound_bytes,
                barrier,
                writer,
            ),
        )
        process.start()
        writer.close()
        workers.append((process, reader))
    results = []
    try:
        for process, reader in workers:
            assert reader.poll(90)
            results.append(reader.recv())
            process.join(20)
            assert process.exitcode == 0
    finally:
        for process, reader in workers:
            reader.close()
            if process.is_alive():
                process.terminate()
                process.join(20)
    assert sum(calls for _, calls in results) == 1
    assert any(
        state == ("COMPLETE" if phase == "generate" else "COUNT_VALID") for state, _ in results
    )
    assert finance(circuit) == ([("UNKNOWN", 5, None)] if phase == "generate" else [])
