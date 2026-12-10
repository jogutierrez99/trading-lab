"""B4-A1 local identity and Journal checks; all databases are disposable."""

import os
import shutil
import socket
import sqlite3

import pytest

from trading_lab_orchestration.admission_phases import OfflineAdmission
from trading_lab_orchestration.agent_budget import SimulationBudget
from trading_lab_orchestration.agent_store import AgentJournal, SimulationWorkspace
from trading_lab_orchestration.operational_workspace import OperationalWorkspace


def workspace(tmp_path, name="first"):
    return OperationalWorkspace.create(
        tmp_path, tmp_path / name, project_id="test-project", process_id="test-process"
    )


def test_create_reopen_and_local_intent(tmp_path):
    first = workspace(tmp_path)
    identity = first.identity
    journal = AgentJournal(first)
    journal.admit("request-1", "origin-1", {"synthetic": True})
    local = {"kind": "SYNTHETIC_LOCAL_INTENT"}
    assert journal.record_local_intent("request-1", "attempt-1", local)
    assert not journal.record_local_intent("request-1", "attempt-1", local)
    journal.admit("request-2", "origin-2", {"synthetic": True})
    with pytest.raises(ValueError, match="OPERATIONAL_ATTEMPT_CONFLICT"):
        journal.record_local_intent("request-2", "attempt-1", local)
    del journal, first
    reopened = OperationalWorkspace(tmp_path, tmp_path / "first")
    assert reopened.identity == identity
    assert AgentJournal(reopened).local_intent("attempt-1")["state"] == "INTENT"
    assert AgentJournal(reopened).request("request-1") == {"synthetic": True}
    with reopened.queue.connection() as conn:
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []


def test_cross_workspace_ledger_substitution_blocks(tmp_path):
    first = workspace(tmp_path)
    second = workspace(tmp_path, "second")
    shutil.copy2(second.ledger.path, first.ledger.path)
    with pytest.raises(ValueError, match="OPERATIONAL_DATABASE_IDENTITY_MISMATCH"):
        first.check()
    with pytest.raises(ValueError, match="OPERATIONAL_DATABASE_IDENTITY_MISMATCH"):
        OperationalWorkspace(tmp_path, tmp_path / "first")


def test_cross_workspace_journal_substitution_blocks(tmp_path):
    first = workspace(tmp_path)
    second = workspace(tmp_path, "second")
    shutil.copy2(second.queue.path, first.queue.path)
    with pytest.raises(ValueError, match="OPERATIONAL_DATABASE_IDENTITY_MISMATCH"):
        first.check()
    with pytest.raises(ValueError, match="OPERATIONAL_DATABASE_IDENTITY_MISMATCH"):
        OperationalWorkspace(tmp_path, tmp_path / "first")


@pytest.mark.parametrize("fault", ["after_marker", "after_journal", "after_ledger"])
def test_interrupted_initialization_stays_blocked(tmp_path, fault):
    with pytest.raises(RuntimeError, match="INJECTED_INITIALIZATION_FAILURE"):
        OperationalWorkspace.create(
            tmp_path, tmp_path / "partial", project_id="p", process_id="x", fault=fault
        )
    with pytest.raises(ValueError, match="OPERATIONAL_NOT_READY"):
        OperationalWorkspace(tmp_path, tmp_path / "partial")


def test_external_path_and_reuse_rejected(tmp_path):
    with pytest.raises(ValueError, match="SIMULATION_PATH_ESCAPE"):
        OperationalWorkspace.create(
            tmp_path / "allowed", tmp_path / "outside", project_id="p", process_id="x"
        )
    workspace(tmp_path)
    with pytest.raises(ValueError, match="OPERATIONAL_ROOT_MUST_BE_NEW"):
        workspace(tmp_path)


def test_whole_workspace_copy_cannot_reopen_at_another_path(tmp_path):
    workspace(tmp_path)
    shutil.copytree(tmp_path / "first", tmp_path / "copied")
    with pytest.raises(ValueError, match="OPERATIONAL_NOT_READY"):
        OperationalWorkspace(tmp_path, tmp_path / "copied")


def test_marker_change_blocks_existing_store_connection(tmp_path):
    opened = workspace(tmp_path)
    marker = opened.root / "operational.json"
    marker.write_text(marker.read_text().replace("READY", "PREPARING"))
    with pytest.raises(ValueError, match="OPERATIONAL_MARKER_CHANGED"):
        with opened.queue.connection():
            pass


def test_hardlinked_database_rejected_before_connection(tmp_path):
    opened = workspace(tmp_path)
    os.link(opened.queue.path, opened.root / "control/linked.sqlite3")
    with pytest.raises(ValueError, match="SIMULATION_HARDLINK"):
        opened.check()


def test_operational_admit_only_accepts_synthetic_preparation(tmp_path):
    journal = AgentJournal(workspace(tmp_path))
    with pytest.raises(ValueError, match="OPERATIONAL_SYNTHETIC_PREPARATION_ONLY"):
        journal.admit("r", "o", {"research": "real"})
    assert journal.admit("r", "o", {"synthetic": True})


def test_operational_permissions_and_dispatch_closed(tmp_path, monkeypatch):
    def forbidden(*_args, **_kwargs):
        raise AssertionError("NETWORK_ATTEMPT")

    monkeypatch.setattr(socket, "getaddrinfo", forbidden)
    monkeypatch.setattr(socket.socket, "connect", forbidden)
    journal = AgentJournal(workspace(tmp_path))
    with pytest.raises(ValueError, match="OPERATIONAL_DISPATCH_AND_PERMITS_CLOSED"):
        journal.offline_admission()
    with pytest.raises(ValueError, match="EXPLICIT_SIMULATION_WORKSPACE_REQUIRED"):
        OfflineAdmission(journal)
    with pytest.raises(ValueError, match="OPERATIONAL_DISPATCH_AND_PERMITS_CLOSED"):
        journal.approve("r", "RESEARCH", "0" * 64, actor="host")
    with pytest.raises(ValueError, match="OPERATIONAL_DISPATCH_AND_PERMITS_CLOSED"):
        journal.reserve("r", "RESEARCH", {}, "p", "0" * 64)
    with pytest.raises(TypeError, match="SIMULATION_WORKSPACE_REQUIRED"):
        SimulationBudget(journal.workspace)
    with journal.workspace.ledger.connection() as conn:
        assert conn.execute("SELECT COUNT(*) FROM api_calls").fetchone()[0] == 0
    with pytest.raises(ValueError, match="OPERATIONAL_LOCAL_INTENT_ONLY"):
        journal.record_local_intent("r", "a", {"kind": "GENERATE"})


def test_simulation_constructor_remains_supported(tmp_path):
    simulation = SimulationWorkspace.create(tmp_path / "simulation")
    assert AgentJournal(simulation).workspace is simulation
    with pytest.raises(ValueError, match="OPERATIONAL_WORKSPACE_REQUIRED"):
        AgentJournal(simulation).record_local_intent("r", "a", {})


def test_identity_record_is_immutable(tmp_path):
    opened = workspace(tmp_path)
    with pytest.raises(sqlite3.IntegrityError, match="immutable operational identity"):
        with opened.ledger.transaction() as conn:
            conn.execute("UPDATE operational_identity SET project_id='changed'")
    with pytest.raises(sqlite3.IntegrityError, match="immutable operational identity"):
        with opened.ledger.transaction() as conn:
            conn.execute("INSERT INTO operational_identity SELECT * FROM operational_identity")
