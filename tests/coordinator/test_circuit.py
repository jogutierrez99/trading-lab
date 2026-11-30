"""Complete simulated handoffs, real deterministic readers, no backtest runner."""

import pytest

from tests.protocol_bridge.test_protocol_bridge import bridge as bridge
from tests.protocol_bridge.test_protocol_bridge import run
from trading_lab_catalog.verification import parse
from trading_lab_orchestration.agent_coordinator import AgentCoordinator
from trading_lab_orchestration.agent_effects import checked_draft, notice, reconcile_notice
from trading_lab_orchestration.agent_store import SimulationWorkspace

from .synthetic_support import approve, execution


@pytest.fixture
def implemented(bridge):
    d = bridge
    value = run(d)
    assert value["result"]["implementation_status"] == "SUCCEEDED", value
    return d


@pytest.fixture
def executed(implemented):
    d = implemented
    evidence, request, root = execution(d)
    permission = approve(d, "BACKTEST", evidence)
    result = d["controller"].accept_execution(d["request_id"], permission, evidence)
    assert result["result"]["status"] == "COMPLETE", result
    d.update(
        execution_evidence=evidence,
        execution_permission=permission,
        audit_request=request,
        run_root=root,
    )
    return d


@pytest.fixture
def assessed(tmp_path_factory, record_property):
    # The original CONSUMED fixture stays negative in E13. This independent
    # coherent source exercises the explicit verified route, not PreparedAudit.
    from tests.evidence_projection.conftest import coherent_case
    from trading_lab_agents.validator_provider import FakeValidatorProvider
    from trading_lab_orchestration.agent_evidence_projection import projection_request

    with coherent_case(tmp_path_factory) as d:
        owner, req = d["controller"], d["request_id"]
        source = owner.verified_audit_projection(req)
        raw = projection_request(source)
        fake = FakeValidatorProvider()
        inputs = owner.verified_validation_inputs(req, raw, (source,), provider=fake)
        permission = approve(d, "AUDIT", inputs)
        value = owner.validate_verified_projection(req, permission, raw, (source,), provider=fake)
        assert value["result"]["status"] == "COMPLETE", value
        assert value["result"]["assessment"]["model_review"]["verdict"] == "NO_DECISION"
        assert fake.calls == 1
        d["assessment"] = value
        d["validation_catalogue"] = d["coherent_catalogue"]
        for key, val in source.metrics.items():
            record_property(key, val)
        record_property("primary_verdict_sha256", source.snapshot()["expected_sha256"])
        yield d


def billing(d):
    inputs = {"proofs": []}
    permission = approve(d, "BILLING", inputs)
    result = d["controller"].reconcile_billing(d["request_id"], permission, [])
    assert result["result"]["status"] == "COMPLETE", result
    return result, permission


def draft(d):
    billing(d)
    audit_id = d["primary_result"]["result"]["audit_id"]
    op = d["controller"].journal.operation(d["request_id"], "AUDIT")
    permission = approve(d, "NOTICE", {"assessment_sha": op["result_sha"], "audit_id": audit_id})
    return notice(d["controller"], d["request_id"], permission, audit_id), permission, audit_id


def test_c01_c10_c11_end_to_end_and_restart_without_duplicates(assessed, record_property):
    d = assessed
    row = d["controller"].journal.operation(d["request_id"], "AUDIT")
    result = parse(row["result_json"])
    assert result["assessment"]["does_not_override_source"] is True
    primary_sha = d["primary_result"]["result"]["verdict_sha256"]
    assert result["receipt"]["source_verdict_sha256"] == [primary_sha]
    value, permission, audit_id = draft(d)
    assert value["result"]["outbox_status"] == "DRAFT" and value["result"]["sent"] is False
    before = checked_draft(d["controller"], d["request_id"])
    with d["work"].queue.connection() as c:
        counts = {
            t: c.execute(f"SELECT count(*) FROM {t}").fetchone()[0]
            for t in (
                "agent_requests",
                "agent_operations",
                "attempts",
                "executions",
                "audits",
                "audit_outbox",
            )
        }
    restarted = AgentCoordinator(SimulationWorkspace(d["work"].root), d["validation_catalogue"])
    assert notice(restarted, d["request_id"], permission, audit_id)["result"] == value["result"]
    assert checked_draft(restarted, d["request_id"]) == before
    closed = restarted.close(d["request_id"])
    assert closed["decision"] == "CLOSE" and restarted.close(d["request_id"]) == closed
    with d["work"].queue.connection() as c:
        assert counts == {t: c.execute(f"SELECT count(*) FROM {t}").fetchone()[0] for t in counts}
    assert len(d["fake"].script.with_suffix(".calls").read_text().splitlines()) == 1
    record_property("stages", ",".join(sorted(counts)))
    record_property("primary_verdict_sha256", primary_sha)
    record_property("final_state", "CLOSED_WITH_DRAFT_ONLY")


@pytest.mark.parametrize(
    "status,seal,expected",
    [
        ("UNKNOWN", True, "EXECUTION_UNKNOWN"),
        ("RUNNING", True, "EXECUTION_UNKNOWN"),
        ("SUCCEEDED", False, "EXECUTION_SEAL_REQUIRED"),
    ],
)
def test_c10_missing_seal_or_unknown_never_admitted(implemented, status, seal, expected):
    d = implemented
    evidence, *_ = execution(d, status=status, seal=seal)
    permit = approve(d, "BACKTEST", evidence)
    value = d["controller"].accept_execution(d["request_id"], permit, evidence)
    assert (
        value["result"] is None
        if expected == "EXECUTION_UNKNOWN"
        else value["result"]["status"] == "BLOCKED"
    )
    row = d["controller"].journal.operation(d["request_id"], "BACKTEST")
    assert parse(row["result_json"])["error_code"] == expected
    assert d["controller"].accept_execution(d["request_id"], permit, evidence) == value or (
        d["controller"].inspect(d["request_id"], "BACKTEST")["result"] == value["result"]
    )
    with d["work"].queue.connection() as c:
        assert c.execute("SELECT count(*) FROM executions").fetchone()[0] == 1
        assert c.execute("SELECT count(*) FROM audits").fetchone()[0] == 0


def test_c10_explicit_reconcile_existing_seal_no_second_effect(implemented):
    d = implemented
    evidence, *_ = execution(d, status="UNKNOWN")
    permit = approve(d, "BACKTEST", evidence)
    assert d["controller"].accept_execution(d["request_id"], permit, evidence)["result"] is None
    with d["work"].queue.transaction() as c:
        c.execute(
            "UPDATE executions SET status='SUCCEEDED' WHERE execution_id=?",
            (evidence["execution_id"],),
        )
    expected = d["controller"].reconciliation_binding(
        d["request_id"], "BACKTEST", "VERIFY_EXISTING_EVIDENCE"
    )
    review = d["controller"].journal.approve(
        d["request_id"], "RECONCILE", expected, actor="fixture_operator"
    )
    assert (
        d["controller"].reconcile_execution(d["request_id"], review)["result"]["status"]
        == "COMPLETE"
    )
    assert (
        d["controller"].accept_execution(d["request_id"], permit, evidence)["result"]["status"]
        == "COMPLETE"
    )
    with pytest.raises(ValueError, match="NO_UNCERTAIN"):
        d["controller"].reconcile_execution(d["request_id"], review)


@pytest.mark.parametrize("state", ["SENDING", "UNKNOWN"])
def test_c12_uncertain_notice_restart_blocks_close_without_send(assessed, state):
    d = assessed
    result, permission, audit_id = draft(d)
    identifier = result["result"]["notification_id"]
    with d["work"].queue.transaction() as c:
        c.execute(
            "UPDATE audit_outbox SET status=?,attempts=1,recipient_sha256=? "
            "WHERE notification_id=?",
            (state, "f" * 64, identifier),
        )
    restarted = AgentCoordinator(SimulationWorkspace(d["work"].root), d["validation_catalogue"])
    value = notice(restarted, d["request_id"], permission, audit_id)
    assert value["decision"]["decision"] == "RECONCILE" and value["result"] is None
    with pytest.raises(ValueError, match="NOTICE_RECONCILIATION"):
        restarted.close(d["request_id"])
    with d["work"].queue.connection() as c:
        saved = c.execute("SELECT * FROM audit_outbox").fetchone()
        assert saved["status"] == state and saved["attempts"] == 1 and saved["message_id"] is None
        assert c.execute("SELECT count(*) FROM audit_outbox").fetchone()[0] == 1


def test_c12_preview_interruption_reconcile_existing_draft(assessed, monkeypatch):
    d = assessed

    def fault(point):
        if point == "NOTICE_AFTER_PREVIEW":
            raise KeyboardInterrupt()

    monkeypatch.setattr(d["controller"], "fault", fault)
    with pytest.raises(KeyboardInterrupt):
        draft(d)
    expected = d["controller"].reconciliation_binding(
        d["request_id"], "NOTICE", "VERIFY_EXISTING_DRAFT"
    )
    permit = d["controller"].journal.approve(
        d["request_id"], "RECONCILE", expected, actor="fixture_operator"
    )
    value = reconcile_notice(d["controller"], d["request_id"], permit)
    assert value["result"]["sent"] is False
    assert checked_draft(d["controller"], d["request_id"])["attempts"] == 0


def test_c07_c13_billing_attribution_once_and_unknown_global_blocks_notice(assessed):
    from .test_budget import proof, quote

    d = assessed
    guard = d["controller"].budget
    call = guard.reserve(d["request_id"], "AUDIT", "e" * 64, quote())
    guard.pending(call)
    payload = {"proofs": [proof(call)]}
    permission = approve(d, "BILLING", payload)
    value = d["controller"].reconcile_billing(d["request_id"], permission, payload["proofs"])
    assert value["result"]["status"] == "COMPLETE", value
    assert (
        d["controller"].reconcile_billing(d["request_id"], permission, payload["proofs"])["result"]
        == value["result"]
    )
    assert guard.attributable(d["request_id"])[0]["actual_cents"] == 3
    foreign = guard.reserve("other_request", "RESEARCH", "d" * 64, quote())
    guard.pending(foreign)
    with pytest.raises(ValueError, match="UNKNOWN_API_SPEND"):
        d["controller"].close(d["request_id"])
