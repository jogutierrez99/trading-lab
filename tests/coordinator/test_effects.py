from pathlib import Path

import pytest

from tests.protocol_bridge.test_protocol_bridge import bridge as bridge
from trading_lab_orchestration.agent_effects import (
    SimulatedCodex,
    implement,
)

from .conftest import design


def implementation_fixture(setup, monkeypatch):

    monkeypatch.syspath_prepend(str(Path(__file__).parents[1] / "integration"))
    from tests.integration.test_codex_orchestration import setup as old_setup

    # Reuse the real Coordinator's existing isolated Git/scaffold fixture.
    root = setup["work"].root / "implementation-fixture"
    root.mkdir()
    fixture = old_setup.__wrapped__(root)
    _, repo, artifacts, plan, _, _ = fixture
    result, *_ = design(setup)
    assert result["result"]["status"] == "COMPLETE", result
    return repo, artifacts, plan


def test_c09_existing_coordinator_with_simulated_executable(bridge):
    data = bridge
    result = implement(
        data["controller"],
        data["request_id"],
        data["permit"],
        data["plan"],
        data["repo"],
        data["artifacts"],
        data["fake"],
        compatibility_reference=data["ref"],
    )
    assert result["result"]["implementation_status"] == "SUCCEEDED", result
    repeated = implement(
        data["controller"],
        data["request_id"],
        data["permit"],
        data["plan"],
        data["repo"],
        data["artifacts"],
        data["fake"],
        compatibility_reference=data["ref"],
    )
    assert repeated["result"] == result["result"]
    assert len(data["fake"].script.with_suffix(".calls").read_text().splitlines()) == 1


def test_c09_fake_executable_tampering_rejected(setup):
    fake = SimulatedCodex(setup["work"].root / "fake-tamper")
    fake.script.write_text("raise SystemExit(0)", encoding="utf-8")
    with pytest.raises(ValueError, match="SIMULATED_CODEX_CHANGED"):
        fake.command()


def test_c09_real_executable_cannot_be_injected(setup, monkeypatch):
    repo, artifacts, plan = implementation_fixture(setup, monkeypatch)
    with pytest.raises(TypeError, match="SIMULATED_CODEX_REQUIRED"):
        implement(
            setup["controller"], setup["request_id"], "unused", plan, repo, artifacts, "codex"
        )


def test_c10_designed_specification_is_not_execution_evidence(setup):
    design(setup)
    with pytest.raises(ValueError, match="SYNTHETIC_EXECUTION_EVIDENCE_REQUIRED"):
        setup["controller"].accept_execution(setup["request_id"], "unknown", {"status": "COMPLETE"})
