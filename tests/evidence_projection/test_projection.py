"""E01-E32: permanent, synthetic verified evidence boundary regressions."""

from concurrent.futures import ThreadPoolExecutor

import pytest

from tests.coordinator.synthetic_support import validation_catalogue
from trading_lab_agents.context import ContextLimits, ResearchError
from trading_lab_agents.receipts import ReceiptBook
from trading_lab_agents.validator import QuantValidator
from trading_lab_agents.validator_context import ValidatorContext
from trading_lab_agents.validator_provider import FakeValidatorProvider
from trading_lab_catalog.verification import parse, sha
from trading_lab_orchestration.agent_coordinator import AgentCoordinator
from trading_lab_orchestration.agent_evidence_projection import (
    build_verified_projection,
    projection_request,
)
from trading_lab_orchestration.agent_store import SimulationWorkspace
from trading_lab_orchestration.contracts import canonical


def components(d, provider=None, limits=None, book=None):
    provider = provider or FakeValidatorProvider()
    book = book or ReceiptBook()
    return (
        QuantValidator(
            ValidatorContext(d["coherent_catalogue"], fixture_root=d["work"].root, limits=limits),
            provider,
            book,
        ),
        provider,
        book,
    )


def test_e32_coherent_full_source_and_single_consultative_invocation(verified, record_property):
    d, source = verified
    provider = FakeValidatorProvider()
    agent = QuantValidator(
        ValidatorContext(d["coherent_catalogue"], fixture_root=d["work"].root),
        provider,
        ReceiptBook(),
    )
    result = agent.run_verified_projection(projection_request(source), sources=(source,))
    assert result["status"] == "COMPLETE", result
    assert provider.calls == 1
    assert result["assessment"]["model_review"]["verdict"] == "NO_DECISION"
    assert not result["assessment"]["model_review"]["demo_authorized"]
    assert result["assessment"]["status"] == "NEEDS_REVIEW"  # no source accreditation invented
    assert (
        source.verdict().observations["selection_history"]["holdout_status"]
        == "UNOBSERVED_DECLARED"
    )
    assert agent.run_verified_projection(projection_request(source), sources=(source,)) == result
    assert provider.calls == 1
    for k, v in source.metrics.items():
        record_property(k, v)
    record_property("provider_context_bytes", result["receipt"]["context_bytes"])
    record_property("provider_response_bytes", result["receipt"]["response_bytes"])


def test_e13_original_holdout_semantics_block_before_provider(coherent):
    d = dict(coherent)
    validation_catalogue(d, d["audit_request"], d["run_root"])
    provider = FakeValidatorProvider()
    with pytest.raises(ResearchError, match="AUDIT_HOLDOUT_MISMATCH") as exc:
        build_verified_projection(d["controller"], d["request_id"])
    diagnostic = exc.value.evidence_diagnostic
    assert diagnostic["source_holdout"] == "UNOBSERVED_DECLARED"
    assert diagnostic["catalogue_holdout"] == "CONSUMED"
    assert diagnostic["reference_count"] > 300
    assert diagnostic["verdict_bytes"] > 65536
    assert diagnostic["simulated_invocations"] == provider.calls == 0
    assert d["controller"].journal.operation(d["request_id"], "AUDIT") is None


@pytest.mark.parametrize(
    "scenario,expected",
    [
        ("drop_limitation", "LIMITATION_DROPPED_OR_INVENTED"),
        ("invented_reference", "INVENTED_OR_MISSING_REFERENCE"),
        ("invented_metric", "UNSUPPORTED_FINDING_OR_METRIC"),
        ("promote", "CONTRACT_INVALID"),
        ("malicious", "CONTRACT_INVALID"),
        ("truncated", "CONTRACT_INVALID"),
    ],
)
def test_e11_e16_e22_untrusted_proposals_cannot_omit_or_promote(verified, scenario, expected):
    d, source = verified
    agent, p, _ = components(d, FakeValidatorProvider(scenario=scenario))
    result = agent.run_verified_projection(projection_request(source), sources=(source,))
    assert result["status"] == "BLOCKED", result
    assert result["error_code"] == expected
    assert result["assessment"] is None
    assert result["receipt"]["simulated_invocations"] == p.calls == 1


def test_e23_context_limit_blocks_before_call(verified):
    d, source = verified
    limits = ContextLimits(max_bytes=4096)
    agent, p, _ = components(d, limits=limits)
    value = agent.run_verified_projection(projection_request(source), sources=(source,))
    assert value["status"] == "BLOCKED", value
    assert value["error_code"] == "CONTEXT_LIMIT_EXCEEDED"
    assert value["receipt"]["simulated_invocations"] == p.calls == 0


def test_e24_more_than_twenty_material_obligations_block():
    # Real common policy, no keyword filter, no reduced list or truncation.
    from trading_lab_agents.validator_policy import prepare_policy

    capture = {
        "references": [{"reference_id": "audit.x"}],
        "runs": [],
        "history_consistency": {"needs_review": False},
        "primary_audits": [
            {
                "reference_id": "audit.x",
                "sha256": "a" * 64,
                "verdict": "NO_DECISION",
                "status": "COMPLETED_WITH_LIMITATIONS",
                "gates": {},
                "manifest_identity": {},
                "scientific_history": {
                    "search_history": {},
                    "selection_history": {},
                    "period_conflicts": [],
                },
                "identity_pins": {"configuration": {"status": "VERIFIED"}},
                "limitations": ["material limitation " + str(i) for i in range(21)],
            }
        ],
        "comparison": {"comparison_status": "NOT_COMPARABLE"},
    }
    with pytest.raises(ResearchError, match="CONTEXT_LIMITATION_LIMIT"):
        prepare_policy(capture)


def test_e25_concurrent_identical_requests_share_one_in_memory_result(verified):
    d, source = verified
    agent, p, _ = components(d)

    def run(_):
        return agent.run_verified_projection(projection_request(source), sources=(source,))

    with ThreadPoolExecutor(max_workers=2) as pool:
        a, b = pool.map(run, range(2))
    assert a == b and a["status"] == "COMPLETE"
    assert p.calls == 1


def test_e26_checkpoint_change_is_not_a_new_invocation(verified):
    d, source = verified
    value = parse(projection_request(source))
    value["expected_checkpoint"] = "0" * 64
    agent, p, _ = components(d)
    result = agent.run_verified_projection(canonical(value).encode(), sources=(source,))
    assert result["error_code"] == "VERIFIED_PROJECTION_ANCHOR_MISMATCH"
    assert p.calls == result["receipt"]["simulated_invocations"] == 0


def test_e27_interruption_after_context_before_invocation_is_not_a_call(verified, monkeypatch):
    d, source = verified
    agent, p, _ = components(d)

    def stop(*args):
        raise RuntimeError("synthetic host boundary interruption")

    monkeypatch.setattr(agent, "_invoke", stop)
    result = agent.run_verified_projection(projection_request(source), sources=(source,))
    assert result["status"] == "UNKNOWN"
    assert result["receipt"]["invocation_observation"]["context_prepared"]
    assert result["receipt"]["simulated_invocations"] == p.calls == 0
    assert agent.run_verified_projection(projection_request(source), sources=(source,)) == result
    assert p.calls == 0


def test_e28_uncertain_intent_no_resend(verified):
    d, source = verified
    agent, p, book = components(d, FakeValidatorProvider(scenario="interrupted"))
    with pytest.raises(KeyboardInterrupt):
        agent.run_verified_projection(projection_request(source), sources=(source,))
    result = agent.run_verified_projection(projection_request(source), sources=(source,))
    assert result["status"] == "UNKNOWN"
    assert p.calls == 1
    assert result["receipt"]["simulated_invocations"] == 1
    assert (
        book.export(
            __import__(
                "trading_lab_agents.validator", fromlist=["validator_operation_id"]
            ).validator_operation_id(d["request_id"])
        )["result"]["status"]
        == "UNKNOWN"
    )


def test_e29_reopen_full_bundle_reverifies_original_identity(verified):
    d, source = verified
    restarted = AgentCoordinator(SimulationWorkspace(d["work"].root), d["coherent_catalogue"])
    reopened = restarted.verified_audit_projection(d["request_id"])
    assert reopened.snapshot() == source.snapshot()
    assert reopened._bundle == source._bundle


@pytest.mark.parametrize("mutation", ["missing", "changed"])
def test_e30_missing_or_changed_bundle_blocks_even_cached_success(verified, mutation):
    d, source = verified
    path = source._path
    saved = path.read_bytes()
    agent, p, _ = components(d)
    initial = agent.run_verified_projection(projection_request(source), sources=(source,))
    assert initial["status"] == "COMPLETE", initial
    assert p.calls == 1
    if mutation == "missing":
        path.unlink()
    else:
        path.write_bytes(saved + b" ")
    try:
        result = agent.run_verified_projection(projection_request(source), sources=(source,))
        assert result["status"] in {"BLOCKED", "UNKNOWN"}
        assert result["assessment"] is None
        assert p.calls == 1
    finally:
        path.write_bytes(saved)


def test_e31_different_representation_same_request_conflicts_in_same_book(verified):
    d, source = verified
    agent, p, _ = components(d)
    first = agent.run_verified_projection(projection_request(source), sources=(source,))
    assert first["status"] == "COMPLETE"
    changed = projection_request(source) + b" "
    second = agent.run_verified_projection(changed, sources=(source,))
    assert second["status"] == "CONFLICT"
    assert p.calls == 1


def test_json_projection_is_data_not_host_capability(verified):
    d, source = verified
    agent, p, _ = components(d)
    for forged in (
        source.projection(),
        source.projection().model_dump(mode="json"),
        source.snapshot(),
    ):
        result = agent.run_verified_projection(projection_request(source), sources=(forged,))
        assert result["error_code"] == "HOST_VERIFIED_PROJECTION_REQUIRED"
    assert p.calls == 0


def test_legacy_route_does_not_accept_verified_capability(verified):
    d, source = verified
    agent, p, _ = components(d)
    result = agent.run(projection_request(source), sources=(source,))
    assert result["error_code"] == "AUDIT_SOURCE_INVALID"
    assert p.calls == 0


@pytest.mark.parametrize(
    "scenario,code", [("timeout", "PROVIDER_TIMEOUT"), ("error", "PROVIDER_OR_CONTEXT_ERROR")]
)
def test_e28_timeout_or_failure_is_not_retried(verified, scenario, code):
    d, source = verified
    agent, p, _ = components(d, FakeValidatorProvider(scenario=scenario))
    result = agent.run_verified_projection(projection_request(source), sources=(source,))
    assert result["status"] == "UNKNOWN" and result["error_code"] == code
    assert agent.run_verified_projection(projection_request(source), sources=(source,)) == result
    assert result["receipt"]["simulated_invocations"] == p.calls == 1


def test_e26_actual_catalogue_change_requires_a_new_review_not_a_call(verified):
    from trading_lab_catalog.models import Bundle, Strategy
    from trading_lab_catalog.store import Store

    d, source = verified
    path = d["coherent_catalogue"]
    saved = path.read_bytes()
    before = {p.name for p in path.parent.iterdir()}
    Store(path).ingest(
        Bundle(
            strategies=[
                Strategy(
                    id="e2_changed_source",
                    name="SYNTHETIC",
                    description="Unrelated fixture mutation",
                    source="fixture",
                )
            ]
        ),
        source="E2 checkpoint test",
    )
    try:
        agent, p, _ = components(d)
        value = agent.run_verified_projection(projection_request(source), sources=(source,))
        assert value["status"] == "BLOCKED" and value["error_code"] == "CHECKPOINT_CHANGED", value
        assert p.calls == 0
        with pytest.raises(ResearchError, match="VERIFIED_REPRESENTATION_CONFLICT"):
            build_verified_projection(d["controller"], d["request_id"])
        assert p.calls == 0
    finally:
        path.write_bytes(saved)
    assert {p.name for p in path.parent.iterdir()} == before
    assert sha(path.read_bytes()) == sha(saved)
