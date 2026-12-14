import sqlite3
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from threading import Barrier

import pytest

from tests.coordinator.test_design_execution import (
    authorize,
    circuit,
    design_data,
    execute,
    reopened,
    rows,
)
from trading_lab_agents.designer_provider import FakeDesignerProvider
from trading_lab_catalog.verification import parse, sha
from trading_lab_orchestration import pre_backtest_validation
from trading_lab_orchestration.agent_coordinator import AgentCoordinator
from trading_lab_orchestration.agent_store import AgentJournal
from trading_lab_orchestration.contracts import canonical
from trading_lab_orchestration.execution import Executor
from trading_lab_orchestration.operational_workspace import OperationalWorkspace

__all__ = ["circuit", "design_data"]


@pytest.fixture
def admission(design_data, monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Pre-Backtest must not dispatch the backtesting engine")

    monkeypatch.setattr(Executor, "prepare", forbidden)
    monkeypatch.setattr(Executor, "run", forbidden)
    return AgentCoordinator.pre_backtest_validation(design_data.owner)


def decisions(data):
    with data.work.queue.connection() as conn:
        return [
            event
            for row in conn.execute("SELECT payload FROM agent_events")
            if (event := parse(row[0])).get("kind") == "PRE_BACKTEST_DECISION"
        ]


def test_admission_is_durable_and_inert(design_data, admission, monkeypatch):
    data = design_data
    result = execute(data, authorize(data))
    execution_id = result["execution_id"]
    before_queue, before_ledger = rows(data.work.queue), rows(data.work.ledger)

    def replay(*args, **kwargs):
        pytest.fail("Pre-Backtest must not invoke the Designer")

    monkeypatch.setattr(FakeDesignerProvider, "respond", replay)
    assert admission.inspect(execution_id) is None
    decision = admission.admit(execution_id)
    assert decision["scope"] == "DECLARATIVE_PRE_BACKTEST_ADMISSION"
    assert decision["state"] == "PREPARED" and decision["admitted"] is True, decision
    assert decision["authorizes_execution"] is False
    assert decision["specification_sha"] == result["specification_sha"]
    assert decision["manifest_sha"] == result["manifest_sha"]
    assert decision["capabilities_sha"] == data.cap.fingerprint
    assert decision["request_id"] == data.entry.binding.request_id
    assert decision["candidate_id"] == data.entry.binding.candidate_id
    assert decision["projection_fingerprint"]
    assert admission.admit(execution_id) == decision
    recovered = AgentCoordinator.pre_backtest_validation(reopened(data))
    assert recovered.inspect(execution_id) == decision
    assert decisions(data) == [decision]
    assert data.provider.calls == 1
    assert rows(data.work.ledger) == before_ledger
    assert {k: v for k, v in rows(data.work.queue).items() if k != "agent_events"} == {
        k: v for k, v in before_queue.items() if k != "agent_events"
    }


def test_projection_rejection_is_persisted(design_data, admission, monkeypatch):
    result = execute(design_data, authorize(design_data))

    def rejected(spec, cap):
        assert spec.manifest is not None
        assert cap == design_data.cap.payload()
        raise ValueError("FORMULA_UNSUPPORTED")

    monkeypatch.setattr(pre_backtest_validation, "projection", rejected)
    decision = admission.admit(result["execution_id"])
    assert decision["state"] == "NEEDS_REVIEW"
    assert decision["admitted"] is False
    assert decision["reason"] == "FORMULA_UNSUPPORTED"
    assert decisions(design_data) == [decision]


@pytest.mark.parametrize("field", ["specification", "manifest", "capabilities", "binding"])
def test_modified_design_evidence_cannot_be_admitted(design_data, admission, field, monkeypatch):
    reference = authorize(design_data)
    stage = "RESULT" if field in {"specification", "manifest"} else "ATTEMPT"
    injected = []
    append_event = AgentJournal.event

    def append_inconsistent_evidence(conn, request_id, payload):
        if payload.get("kind") == "DESIGN_EXECUTION_" + stage:
            event = deepcopy(payload)
            if field == "specification":
                event["result"]["specification"]["notes"] = "Altered"
            elif field == "manifest":
                event["result"]["specification"]["manifest"]["title"] = "Altered"
            elif field == "binding":
                event["binding"]["candidate_id"] = "different_candidate"
            else:
                event["capabilities"]["protocol"]["version"] = "different"
            if stage == "RESULT":
                event["book"]["result"] = event["result"]
            injected.append(event)
            payload = event
        append_event(conn, request_id, payload)

    def stop_after_commit(point):
        if point == "AFTER_RESULT_COMMIT":
            raise RuntimeError("synthetic stop after result commit")

    with monkeypatch.context() as patch:
        patch.setattr(AgentJournal, "event", staticmethod(append_inconsistent_evidence))
        patch.setattr(design_data.owner, "fault", stop_after_commit)
        with pytest.raises(RuntimeError, match="synthetic stop after result commit"):
            execute(design_data, reference)

    (event,) = injected
    execution_id = event["execution_id"]
    encoded = canonical(event)
    with design_data.work.queue.connection() as conn:
        count = conn.execute(
            "SELECT COUNT(*) FROM agent_events WHERE payload=? AND payload_sha=?",
            (encoded, sha(encoded.encode())),
        ).fetchone()[0]
        assert count == 1
    for read in (admission.admit, admission.inspect):
        decision = read(execution_id)
        assert decision["state"] == "BLOCKED"
        assert decision["admitted"] is False
        assert decision["authorizes_execution"] is False
        assert decision["reason"] == "DESIGN_EVIDENCE_INCONSISTENT"
    assert not decisions(design_data)
    assert design_data.provider.calls == 1


@pytest.mark.parametrize(
    "scenario,expected",
    [("incomplete", "DESIGN_NOT_PREPARED"), ("timeout", "DESIGN_RECONCILIATION_REQUIRED")],
)
def test_unprepared_or_unknown_is_never_admitted(design_data, admission, scenario, expected):
    design_data.provider = FakeDesignerProvider(scenario=scenario)
    result = execute(design_data, authorize(design_data))
    decision = admission.admit(result["execution_id"])
    assert decision["admitted"] is False
    assert decision["reason"] == expected
    assert len(decisions(design_data)) == (scenario != "timeout")
    assert design_data.provider.calls == 1


@pytest.fixture
def empty_journal(tmp_path):
    workspace = OperationalWorkspace.create(
        tmp_path,
        tmp_path / "operations",
        project_id="pre_backtest_tests",
        process_id="pre_backtest_fixture",
        synthetic_test_only=True,
    )
    return AgentJournal(workspace)


def test_missing_or_invalid_execution(tmp_path, empty_journal):
    design = AgentCoordinator.design_execution(empty_journal, tmp_path / "catalogue")
    admission = AgentCoordinator.pre_backtest_validation(design)
    with pytest.raises(ValueError, match="PRE_BACKTEST_EXECUTION_ID_INVALID"):
        admission.admit("request_01")
    result = admission.admit("0" * 64)
    assert not result["admitted"]
    assert result["reason"] == "DESIGN_EXECUTION_NOT_FOUND"
    with empty_journal.store.connection() as conn:
        assert conn.execute("SELECT COUNT(*) FROM agent_events").fetchone()[0] == 0


def test_stored_agent_event_is_immutable(empty_journal):
    request_id = "request_01"
    payload = {"kind": "SYNTHETIC_IMMUTABILITY_CHECK"}
    empty_journal.admit(request_id, "fixture_origin", {"synthetic": True})
    with empty_journal.store.transaction() as conn:
        empty_journal.event(conn, request_id, payload)

    for sql in (
        "UPDATE agent_events SET payload='{}' WHERE request_id=?",
        "DELETE FROM agent_events WHERE request_id=?",
    ):
        with (
            pytest.raises(sqlite3.IntegrityError, match="immutable agent record"),
            empty_journal.store.transaction() as conn,
        ):
            conn.execute(sql, (request_id,))
    encoded = canonical(payload)
    with empty_journal.store.connection() as conn:
        (row,) = conn.execute("SELECT payload,payload_sha FROM agent_events")
        assert tuple(row) == (encoded, sha(encoded.encode()))


def test_independent_connections_admit_once(design_data, admission):
    result = execute(design_data, authorize(design_data))
    barrier = Barrier(2)

    def admit(owner):
        barrier.wait(timeout=10)
        return owner.admit(result["execution_id"])

    other = AgentCoordinator.pre_backtest_validation(reopened(design_data))
    with ThreadPoolExecutor(2) as pool:
        left, right = tuple(pool.map(admit, (admission, other)))
    assert left == right == decisions(design_data)[0]
    assert left["admitted"] is True
    assert len(decisions(design_data)) == 1


def test_persistence_fault_rolls_back_without_favorable_return(design_data, admission, monkeypatch):
    result = execute(design_data, authorize(design_data))
    original = AgentJournal.event

    def interrupted(conn, request_id, payload):
        original(conn, request_id, payload)
        raise OSError("test interruption after insert")

    with monkeypatch.context() as patch:
        patch.setattr(AgentJournal, "event", staticmethod(interrupted))
        with pytest.raises(OSError, match="interruption"):
            admission.admit(result["execution_id"])
    assert admission.inspect(result["execution_id"]) is None
    assert not decisions(design_data)
    assert admission.admit(result["execution_id"])["admitted"] is True
