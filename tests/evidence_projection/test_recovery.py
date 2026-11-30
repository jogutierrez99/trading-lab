"""An uncertain journal intent survives reopen without another simulated send."""

import pytest

from tests.coordinator.test_budget import quote
from trading_lab_agents.validator_provider import FakeValidatorProvider
from trading_lab_orchestration.agent_coordinator import AgentCoordinator, binding
from trading_lab_orchestration.agent_evidence_projection import projection_request
from trading_lab_orchestration.agent_store import SimulationWorkspace


def test_e28_after_intent_reopen_preserves_unknown_budget_no_resend(verified, monkeypatch):
    d, source = verified
    owner = d["controller"]
    raw = projection_request(source)
    provider = FakeValidatorProvider()
    inputs = owner.verified_validation_inputs(d["request_id"], raw, (source,), provider=provider)
    permission = owner.journal.approve(
        d["request_id"], "AUDIT", binding(inputs), actor="fixture_operator"
    )
    q = quote()

    def interrupted(point):
        if point == "AFTER_INTENT":
            raise KeyboardInterrupt("Simulated host exit after persisted intent")

    monkeypatch.setattr(owner, "fault", interrupted)
    with pytest.raises(KeyboardInterrupt):
        owner.validate_verified_projection(
            d["request_id"], permission, raw, (source,), provider=provider, quote=q
        )
    assert owner.journal.operation(d["request_id"], "AUDIT")["status"] == "INTENT"
    assert provider.calls == 0
    rows = owner.budget.attributable(d["request_id"])
    assert len(rows) == 1 and rows[0]["status"] == "UNKNOWN"
    restarted = AgentCoordinator(SimulationWorkspace(d["work"].root), d["coherent_catalogue"])
    replay_provider = FakeValidatorProvider()
    output = restarted.validate_verified_projection(
        d["request_id"], permission, raw, (source,), provider=replay_provider, quote=q
    )
    assert output["result"] is None
    assert output["decision"]["decision"] == "RECONCILE"
    assert replay_provider.calls == 0
    assert len(restarted.budget.attributable(d["request_id"])) == 1
