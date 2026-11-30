"""F02: recovery diagnostics preserve receipts, operations and synthetic reservations."""

from pathlib import Path

import pytest

from tests.coordinator.test_budget import quote
from tests.evidence_projection.conftest import coherent as coherent
from tests.evidence_projection.conftest import coherent_case
from tests.evidence_projection.conftest import verified as verified
from trading_lab_agents.receipts import ReceiptBook
from trading_lab_agents.validator import QuantValidator, validator_operation_id
from trading_lab_agents.validator_context import ValidatorContext
from trading_lab_agents.validator_provider import FakeValidatorProvider
from trading_lab_catalog.verification import sha
from trading_lab_orchestration.agent_coordinator import AgentCoordinator, binding
from trading_lab_orchestration.agent_evidence_projection import (
    build_verified_projection,
    projection_request,
)
from trading_lab_orchestration.agent_store import SimulationWorkspace


@pytest.mark.parametrize(
    "condition,code,phase",
    [
        ("source", "ORIGINAL_SOURCE_UNAVAILABLE", "ORIGINAL_SOURCES"),
        ("bundle_missing", "PRIVATE_BUNDLE_UNAVAILABLE", "PRIVATE_BUNDLE"),
        ("bundle_changed", "PRIVATE_BUNDLE_CHANGED", "PRIVATE_BUNDLE"),
    ],
)
def test_f02_replay_diagnostic_preserves_memory_receipt(verified, condition, code, phase):
    d, source = verified
    provider, book = FakeValidatorProvider(), ReceiptBook()
    agent = QuantValidator(
        ValidatorContext(d["coherent_catalogue"], fixture_root=d["work"].root), provider, book
    )
    raw = projection_request(source)
    result = agent.run_verified_projection(raw, sources=(source,))
    assert result["status"] == "COMPLETE"
    previous = book.export(validator_operation_id(d["request_id"]))
    path = (
        Path(source.verdict().references["native:summary.json"].path)
        if condition == "source"
        else source._path
    )
    saved = path.read_bytes()
    if condition == "bundle_changed":
        path.write_bytes(saved + b" ")
    else:
        path.unlink()
    try:
        blocked = agent.run_verified_projection(raw, sources=(source,))
        assert blocked["status"] == "BLOCKED" and blocked["error_code"] == code, blocked
        assert blocked["assessment"] is None and provider.calls == 1
        assert blocked["receipt"]["simulated_invocations"] == 0
        diagnostic = blocked["receipt"]["evidence_diagnostic"]
        assert diagnostic["phase"] == phase and diagnostic["action"] == "REVIEW_REQUIRED_NO_RESEND"
        assert diagnostic["original_verdict_sha256"] == source.snapshot()["expected_sha256"]
        assert blocked["receipt"]["recovery"]["prior_status"] == "COMPLETE"
        assert book.export(validator_operation_id(d["request_id"]))["result"] == previous["result"]
        assert len(book.export(validator_operation_id(d["request_id"]))["history"]) > len(
            previous["history"]
        )
    finally:
        path.write_bytes(saved)
    assert agent.run_verified_projection(raw, sources=(source,)) == result
    assert provider.calls == 1 and sha(path.read_bytes()) == sha(saved)


@pytest.fixture(scope="module")
def completed_audit(verified):
    d, source = verified
    owner = d["controller"]
    raw, provider, q = projection_request(source), FakeValidatorProvider(), quote()
    inputs = owner.verified_validation_inputs(d["request_id"], raw, (source,), provider=provider)
    permit = owner.journal.approve(
        d["request_id"], "AUDIT", binding(inputs), actor="fixture_operator"
    )
    result = owner.validate_verified_projection(
        d["request_id"], permit, raw, (source,), provider=provider, quote=q
    )
    assert result["result"]["status"] == "COMPLETE" and provider.calls == 1
    return d, source, raw, permit, q, result


@pytest.mark.parametrize(
    "condition,code",
    [
        ("source", "ORIGINAL_SOURCE_UNAVAILABLE"),
        ("bundle_missing", "PRIVATE_BUNDLE_UNAVAILABLE"),
        ("bundle_changed", "PRIVATE_BUNDLE_CHANGED"),
    ],
)
def test_f02_restart_diagnostic_no_new_reservation_or_state_rewrite(
    completed_audit, condition, code
):
    d, source, raw, permit, q, previous = completed_audit
    owner = AgentCoordinator(SimulationWorkspace(d["work"].root), d["coherent_catalogue"])
    saved_row = owner.journal.operation(d["request_id"], "AUDIT")
    budget = owner.budget.attributable(d["request_id"])
    assert len(budget) == 1 and budget[0]["status"] == "UNKNOWN"
    path = (
        Path(source.verdict().references["native:summary.json"].path)
        if condition == "source"
        else source._path
    )
    saved = path.read_bytes()
    if condition == "bundle_changed":
        path.write_bytes(saved + b" ")
    else:
        path.unlink()
    provider = FakeValidatorProvider()
    try:
        result = owner.validate_verified_projection(
            d["request_id"], permit, raw, (source,), provider=provider, quote=q
        )
        assert result["result"]["status"] == "BLOCKED" and result["result"]["error_code"] == code
        assert (
            result["persisted_operation_state"] == "COMPLETE"
            and result["result"]["assessment"] is None
        )
        assert owner.journal.operation(d["request_id"], "AUDIT") == saved_row
        assert owner.budget.attributable(d["request_id"]) == budget
        assert (
            result["result"]["receipt"]["recovery"]["prior_result_sha256"]
            == saved_row["result_sha"]
        )
        assert provider.calls == 0
        with pytest.raises(ValueError, match="CONFLICT"):
            owner.validate_verified_projection(
                d["request_id"], permit, raw + b" ", (source,), provider=provider, quote=q
            )
        with pytest.raises(ValueError):
            owner.validate_verified_projection(
                d["request_id"], "invented_permission", raw, (source,), provider=provider, quote=q
            )
    finally:
        path.write_bytes(saved)
    replay = owner.validate_verified_projection(
        d["request_id"], permit, raw, (source,), provider=provider, quote=q
    )
    assert replay["result"] == previous["result"] and provider.calls == 0
    assert owner.budget.attributable(d["request_id"]) == budget


def test_f02_programming_error_not_hidden_as_missing_source(verified, monkeypatch):
    from trading_lab_orchestration import agent_evidence_projection

    _, source = verified

    def error(*args, **kwargs):
        raise RuntimeError("Injected programming failure, not evidence I/O")

    monkeypatch.setattr(agent_evidence_projection, "_build", error)
    with pytest.raises(RuntimeError, match="programming failure"):
        source.verify_bundle()


def test_f02_unknown_intent_recovery_never_resends(tmp_path_factory, monkeypatch):
    with coherent_case(tmp_path_factory) as d:
        source = build_verified_projection(d["controller"], d["request_id"])
        owner, raw, q = d["controller"], projection_request(source), quote()
        provider = FakeValidatorProvider()
        inputs = owner.verified_validation_inputs(
            d["request_id"], raw, (source,), provider=provider
        )
        permit = owner.journal.approve(
            d["request_id"], "AUDIT", binding(inputs), actor="fixture_operator"
        )

        def interrupted(point):
            if point == "AFTER_INTENT":
                raise KeyboardInterrupt("Synthetic interruption")

        monkeypatch.setattr(owner, "fault", interrupted)
        with pytest.raises(KeyboardInterrupt):
            owner.validate_verified_projection(
                d["request_id"], permit, raw, (source,), provider=provider, quote=q
            )
        old = owner.journal.operation(d["request_id"], "AUDIT")
        assert old["status"] == "INTENT" and provider.calls == 0
        budget = owner.budget.attributable(d["request_id"])
        path = Path(source.verdict().references["native:summary.json"].path)
        content = path.read_bytes()
        path.unlink()
        try:
            restarted = AgentCoordinator(
                SimulationWorkspace(d["work"].root), d["coherent_catalogue"]
            )
            result = restarted.validate_verified_projection(
                d["request_id"], permit, raw, (source,), provider=provider, quote=q
            )
            assert result["result"]["error_code"] == "ORIGINAL_SOURCE_UNAVAILABLE"
            assert result["persisted_operation_state"] == "INTENT"
            assert result["decision"]["decision"] == "RECONCILE"
            assert restarted.journal.operation(d["request_id"], "AUDIT") == old
            assert restarted.budget.attributable(d["request_id"]) == budget
            assert budget[0]["status"] == "UNKNOWN" and budget[0]["actual_cents"] is None
            assert provider.calls == 0
        finally:
            path.write_bytes(content)


@pytest.mark.parametrize("scenario", ["timeout", "interrupted"])
def test_f02_unknown_result_and_missing_original_are_not_resent(verified, scenario):
    d, source = verified
    provider, book = FakeValidatorProvider(scenario=scenario), ReceiptBook()
    agent = QuantValidator(
        ValidatorContext(d["coherent_catalogue"], fixture_root=d["work"].root), provider, book
    )
    raw = projection_request(source)
    if scenario == "interrupted":
        with pytest.raises(KeyboardInterrupt):
            agent.run_verified_projection(raw, sources=(source,))
        prior = agent.run_verified_projection(raw, sources=(source,))
    else:
        prior = agent.run_verified_projection(raw, sources=(source,))
    assert prior["status"] == "UNKNOWN" and provider.calls == 1
    before = book.export(validator_operation_id(d["request_id"]))
    path = Path(source.verdict().references["native:summary.json"].path)
    saved = path.read_bytes()
    path.unlink()
    try:
        blocked = agent.run_verified_projection(raw, sources=(source,))
        assert blocked["error_code"] == "ORIGINAL_SOURCE_UNAVAILABLE"
        assert blocked["receipt"]["recovery"]["prior_status"] == "UNKNOWN"
        assert blocked["receipt"]["simulated_invocations"] == 0 and provider.calls == 1
        assert book.export(validator_operation_id(d["request_id"]))["result"] == before["result"]
    finally:
        path.write_bytes(saved)
    assert agent.run_verified_projection(raw, sources=(source,)) == prior
    assert provider.calls == 1
