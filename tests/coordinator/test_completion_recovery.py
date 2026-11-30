"""Recovery of actual locally registered synthetic evidence; never repeat an executor."""

import pytest

from tests.coordinator.conftest import research
from tests.coordinator.conftest import setup as setup
from tests.coordinator.synthetic_support import approve, execution
from tests.coordinator.test_budget import quote
from tests.coordinator.test_circuit import assessed as assessed
from tests.coordinator.test_circuit import billing
from tests.coordinator.test_circuit import implemented as implemented
from tests.coordinator.test_completion import independent_proof
from tests.protocol_bridge.test_protocol_bridge import bridge as bridge
from trading_lab_catalog.verification import parse
from trading_lab_orchestration.agent_coordinator import AgentCoordinator, binding
from trading_lab_orchestration.agent_effects import checked_draft, notice, reconcile_notice
from trading_lab_orchestration.agent_store import SimulationWorkspace


def reopened(d, catalogue):
    return AgentCoordinator(SimulationWorkspace(d["work"].root), catalogue)


@pytest.mark.parametrize("point", ["BACKTEST_BEFORE_INTENT", "BACKTEST_AFTER_INTENT"])
def test_c03_c10_existing_sealed_execution_recovery_without_state_fabrication(implemented, point):
    d = implemented
    host = d["controller"]
    evidence, _, _ = execution(d)
    permit = approve(d, "BACKTEST", evidence)

    def stop(now):
        if now == point:
            raise KeyboardInterrupt("Synthetic interruption")

    host.fault = stop
    with pytest.raises(KeyboardInterrupt):
        host.accept_execution(d["request_id"], permit, evidence)
    owner = reopened(d, d["catalog"][0].path)
    assert owner.accept_execution(d["request_id"], permit, evidence)["result"] is None
    expected = owner.reconciliation_binding(d["request_id"], "BACKTEST", "VERIFY_EXISTING_EVIDENCE")
    review = owner.journal.approve(d["request_id"], "RECONCILE", expected, actor="fixture_operator")
    result = owner.reconcile_execution(d["request_id"], review)
    assert result["result"]["status"] == "COMPLETE"
    assert owner.accept_execution(d["request_id"], permit, evidence)["result"] == result["result"]
    with d["work"].queue.connection() as c:
        assert c.execute("SELECT count(*) FROM executions").fetchone()[0] == 1
        assert c.execute("SELECT status FROM executions").fetchone()[0] == "SUCCEEDED"
        assert c.execute("SELECT count(*) FROM audits").fetchone()[0] == 0


@pytest.mark.parametrize(
    "point", ["NOTICE_AFTER_RESERVATION", "NOTICE_AFTER_INTENT", "NOTICE_AFTER_COMMIT"]
)
def test_c03_c11_c12_notice_boundaries_without_send_or_new_draft(assessed, point):
    d = assessed
    host = d["controller"]
    billing(d)
    audit = d["primary_result"]["result"]["audit_id"]
    row = host.journal.operation(d["request_id"], "AUDIT")
    permit = host.journal.approve(
        d["request_id"],
        "NOTICE",
        binding({"assessment_sha": row["result_sha"], "audit_id": audit}),
        actor="fixture_operator",
    )

    def stop(now):
        if now == point:
            raise KeyboardInterrupt("Synthetic interruption")

    host.fault = stop
    with pytest.raises(KeyboardInterrupt):
        notice(host, d["request_id"], permit, audit)
    owner = reopened(d, d["validation_catalogue"])
    result = notice(owner, d["request_id"], permit, audit)
    if point == "NOTICE_AFTER_COMMIT":
        assert result["result"]["sent"] is False
        assert checked_draft(owner, d["request_id"])["attempts"] == 0
        assert owner.close(d["request_id"])["decision"] == "CLOSE"
    else:
        assert result["result"] is None and result["decision"]["decision"] == "RECONCILE"
        expected = owner.reconciliation_binding(d["request_id"], "NOTICE", "VERIFY_EXISTING_DRAFT")
        review = owner.journal.approve(
            d["request_id"], "RECONCILE", expected, actor="fixture_operator"
        )
        with pytest.raises(ValueError, match="NO_EXISTING_DRAFT"):
            reconcile_notice(owner, d["request_id"], review)
        with pytest.raises(ValueError, match="EXPEDIENT_NOT_CLOSABLE"):
            owner.close(d["request_id"])
    with d["work"].queue.connection() as c:
        assert c.execute("SELECT count(*) FROM audit_outbox").fetchone()[0] == (
            1 if point == "NOTICE_AFTER_COMMIT" else 0
        )


def test_c03_c13_billing_commit_gap_reconciles_only_existing_charge(setup):
    d = setup
    host = d["controller"]
    q = quote()
    assert research(d, quote=q)["result"]["status"] == "COMPLETE"
    rows = host.budget.attributable(d["request_id"])
    proof = independent_proof(d, rows[0])
    payload = {"proofs": [proof]}
    permit = approve(d, "BILLING", payload)

    def stop(now):
        if now == "BILLING_AFTER_RESULT":
            raise KeyboardInterrupt("After settlement, before local result commit")

    host.fault = stop
    with pytest.raises(KeyboardInterrupt):
        host.reconcile_billing(d["request_id"], permit, [proof])
    assert host.budget.attributable(d["request_id"])[0]["status"] == "SETTLED"
    owner = reopened(d, d["catalog"][0].path)
    assert owner.reconcile_billing(d["request_id"], permit, [proof])["result"] is None
    expected = owner.reconciliation_binding(d["request_id"], "BILLING", "VERIFY_EXISTING_BILLING")
    review = owner.journal.approve(d["request_id"], "RECONCILE", expected, actor="fixture_operator")
    result = owner.reconcile_billing_receipt(d["request_id"], review)
    assert result["result"]["status"] == "COMPLETE"
    assert owner.reconcile_billing(d["request_id"], permit, [proof])["result"] == result["result"]
    assert len(owner.budget.attributable(d["request_id"])) == 1
    assert owner.budget.attributable(d["request_id"])[0]["actual_cents"] == 3
    op = owner.journal.operation(d["request_id"], "RESEARCH")
    assert parse(op["receipt_json"])["observed_fake_calls"] == 1
