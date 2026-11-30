from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta

import pytest

from trading_lab_agents.coordination_models import CoordinationDecision, SyntheticQuote
from trading_lab_orchestration.agent_coordinator import AgentCoordinator
from trading_lab_orchestration.agent_store import SimulationWorkspace

from .conftest import design, research


def test_c01_durable_research_design_transfer(setup):
    result, _, _, _ = design(setup)
    assert result["result"]["status"] == "COMPLETE", result
    assert result["result"]["specification"]["status"] == "SPECIFICATION_PREPARED"
    restarted = AgentCoordinator(SimulationWorkspace(setup["work"].root), setup["catalog"][0].path)
    assert restarted.specification(setup["request_id"]).manifest.fingerprint()
    assert (
        restarted.research(setup["request_id"], setup["permission"])["result"]
        == research(setup)["result"]
    )


def test_c02_same_request_concurrent_once(setup):
    with ThreadPoolExecutor(max_workers=4) as pool:
        values = list(pool.map(lambda _: research(setup), range(4)))
    assert all(v["result"] == values[0]["result"] for v in values)
    with setup["work"].queue.connection() as c:
        assert c.execute("SELECT COUNT(*) FROM agent_operations").fetchone()[0] == 1
    row = setup["controller"].journal.operation(setup["request_id"], "RESEARCH")
    from trading_lab_catalog.verification import parse

    assert parse(row["receipt_json"])["observed_fake_calls"] == 1


@pytest.mark.parametrize(
    "point",
    [
        "AFTER_RESERVATION",
        "CONTEXT_PREPARED",
        "AFTER_INTENT",
        "AFTER_RESPONSE",
        "BEFORE_RESULT_COMMIT",
    ],
)
def test_c03_interruption_requires_reconciliation_no_replay(setup, monkeypatch, point):
    controller = setup["controller"]

    def fail(now):
        if now == point:
            raise KeyboardInterrupt("Disposable host interruption")

    monkeypatch.setattr(controller, "fault", fail)
    with pytest.raises(KeyboardInterrupt):
        research(setup)
    fresh = AgentCoordinator(SimulationWorkspace(setup["work"].root), setup["catalog"][0].path)
    resumed = fresh.research(setup["request_id"], setup["permission"])
    assert resumed["decision"]["decision"] == "RECONCILE" and resumed["result"] is None


def test_c04_commit_survives_interruption_after_commit(setup, monkeypatch):
    def fail(now):
        if now == "AFTER_RESULT_COMMIT":
            raise KeyboardInterrupt()

    monkeypatch.setattr(setup["controller"], "fault", fail)
    with pytest.raises(KeyboardInterrupt):
        research(setup)
    fresh = AgentCoordinator(SimulationWorkspace(setup["work"].root), setup["catalog"][0].path)
    value = fresh.research(setup["request_id"], setup["permission"])
    assert value["result"]["status"] == "COMPLETE"


@pytest.mark.parametrize("scenario", ["none", "incomplete"])
def test_c01_no_hypothesis_and_review_do_not_authorize_design(setup, scenario):
    result = research(setup, scenario=scenario)
    assert result["result"]["status"] == "COMPLETE"
    with pytest.raises(ValueError, match="HYPOTHESIS_NOT_REVIEWABLE"):
        setup["controller"].design_binding(setup["request_id"], "unknown", setup["cap"])


def test_c08_model_cannot_grant_permissions(setup):
    with pytest.raises(ValueError, match="EXTERNAL_REVIEW_REQUIRED"):
        setup["controller"].research(setup["request_id"], "specification_reviewed_true")
    with pytest.raises(ValueError):
        CoordinationDecision.model_validate({"decision": "RUN", "actor": "llm"})


def test_c14_context_change_requires_new_review(setup):
    first = research(setup)
    assert first["result"]["status"] == "COMPLETE"
    from trading_lab_catalog.models import Bundle, Strategy

    setup["catalog"][0].ingest(
        Bundle(
            strategies=[
                Strategy(
                    id="later",
                    name="Later synthetic",
                    source="fixture",
                    description="Synthetic fixture",
                )
            ]
        ),
        "fixture change",
    )
    # The research receipt must be recovered instead of recaptured.
    assert research(setup)["result"] == first["result"]
    result, *_ = design(setup)
    assert result["result"]["error_code"] == "HANDOFF_CHECKPOINT_CHANGED"


def test_c15_admission_conflict_and_limits(setup):
    ctrl = setup["controller"]
    with pytest.raises(ValueError, match="ADMISSION_IDENTITY_CONFLICT"):
        ctrl.admit(
            setup["handoff"]["request"] + b" ", (setup["doc"],), origin_key="operator_event_001"
        )
    with pytest.raises(ValueError):
        ctrl.admit(setup["handoff"]["request"], (setup["doc"],), origin_key="../private")


def test_c16_cannot_close_pending_or_design_only(setup):
    with pytest.raises(ValueError, match="NOT_CLOSABLE"):
        setup["controller"].close(setup["request_id"])
    design(setup)
    with pytest.raises(ValueError, match="NOT_CLOSABLE"):
        setup["controller"].close(setup["request_id"])


def test_c16_no_hypothesis_can_close_idempotently(setup):
    research(setup, scenario="none")
    first = setup["controller"].close(setup["request_id"])
    assert first == setup["controller"].close(setup["request_id"])
    assert first["decision"] == "CLOSE"


def test_c03_timeout_no_resend(setup):
    first = research(setup, scenario="timeout")
    assert first["decision"]["decision"] == "RECONCILE"
    assert research(setup, scenario="timeout")["result"] is None


def quote():
    return SyntheticQuote(
        maximum_cents=5,
        expires_utc=(datetime.now(UTC) + timedelta(days=1)).isoformat().replace("+00:00", "Z"),
    )
