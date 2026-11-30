"""Durable host journal + canonical synthetic Budget, never ReceiptBook durability."""

import pytest

from tests.coordinator.test_budget import proof, quote
from trading_lab_agents.validator_provider import FakeValidatorProvider
from trading_lab_catalog.verification import parse
from trading_lab_orchestration.agent_coordinator import AgentCoordinator, binding
from trading_lab_orchestration.agent_evidence_projection import projection_request
from trading_lab_orchestration.agent_store import SimulationWorkspace


def test_e25_e29_e31_durable_admission_reopen_and_attributable_budget(verified):
    d, source = verified
    owner = d["controller"]
    raw = projection_request(source)
    fake = FakeValidatorProvider()
    inputs = owner.verified_validation_inputs(d["request_id"], raw, (source,), provider=fake)
    permission = owner.journal.approve(
        d["request_id"], "AUDIT", binding(inputs), actor="fixture_operator"
    )
    q = quote()
    result = owner.validate_verified_projection(
        d["request_id"], permission, raw, (source,), provider=fake, quote=q
    )
    assert result["result"]["status"] == "COMPLETE", result
    assert fake.calls == 1
    rows = owner.budget.attributable(d["request_id"])
    assert len(rows) == 1 and rows[0]["status"] == "UNKNOWN"
    op = owner.journal.operation(d["request_id"], "AUDIT")
    assert (
        parse(bytes.fromhex(op["context_hex"]))["verified_projections"][0]["projection_id"]
        == source.projection().projection_id
    )
    restarted = AgentCoordinator(SimulationWorkspace(d["work"].root), d["coherent_catalogue"])
    again = FakeValidatorProvider()
    reopened = restarted.verified_audit_projection(d["request_id"])
    replay = restarted.validate_verified_projection(
        d["request_id"], permission, raw, (reopened,), provider=again, quote=q
    )
    assert replay["result"] == result["result"]
    assert again.calls == 0
    assert len(restarted.budget.attributable(d["request_id"])) == 1
    call = rows[0]["call_id"]
    receipt = proof(call)
    assert restarted.budget.reconcile(call, 3, receipt)
    assert not restarted.budget.reconcile(call, 3, receipt)
    altered = raw + b" "
    changed_inputs = restarted.verified_validation_inputs(
        d["request_id"], altered, (reopened,), provider=again
    )
    changed_permission = restarted.journal.approve(
        d["request_id"], "AUDIT", binding(changed_inputs), actor="fixture_operator"
    )
    with pytest.raises(ValueError, match="CONFLICT"):
        restarted.validate_verified_projection(
            d["request_id"], changed_permission, altered, (reopened,), provider=again
        )
    assert again.calls == 0
    assert len(restarted.budget.attributable(d["request_id"])) == 1


def test_e26_permission_is_not_inherited_from_verification(verified):
    d, source = verified
    owner = d["controller"]
    provider = FakeValidatorProvider()
    with pytest.raises(ValueError):
        owner.validate_verified_projection(
            d["request_id"],
            "made_up_permission",
            projection_request(source),
            (source,),
            provider=provider,
        )
    assert provider.calls == 0
