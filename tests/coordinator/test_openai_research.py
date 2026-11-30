"""Configured wire adapter through the existing simulated coordinator and ledger."""

import socket
from concurrent.futures import ThreadPoolExecutor

import pytest

from trading_lab_agents.context import ContextLimits, ResearchError
from trading_lab_agents.openai_researcher import (
    OfflineResponsesTransport,
    OpenAIResearchConfig,
    OpenAIResearcherProvider,
)
from trading_lab_catalog.models import Bundle, Strategy
from trading_lab_catalog.read_api import QueryProfile
from trading_lab_catalog.verification import parse
from trading_lab_orchestration.agent_coordinator import AgentCoordinator
from trading_lab_orchestration.agent_store import SimulationWorkspace
from trading_lab_orchestration.audit_model import Budget
from trading_lab_orchestration.research_openai import require_real_research_admission

from .test_budget import proof, quote


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("NETWORK_FORBIDDEN_IN_OFFLINE_TEST")

    monkeypatch.setattr(socket.socket, "connect", forbidden)


def adapter(scenario="valid"):
    return OpenAIResearcherProvider(
        OpenAIResearchConfig(model="gpt-offline-fixture-2026-11-30", model_revision="offline-v1"),
        OfflineResponsesTransport(scenario=scenario),
    )


def run(data, provider, **kwargs):
    return data["controller"].research_openai_offline(
        data["request_id"], data["permission"], provider, **kwargs
    )


def rows(data):
    with data["work"].ledger.connection() as c:
        return [dict(r) for r in c.execute("SELECT * FROM api_calls ORDER BY call_id")]


def same_outcome(first, second):
    assert first["result"] == second["result"]
    # inspect emits a fresh observation timestamp/ID, not a new persisted operation.
    assert {
        k: v for k, v in first["decision"].items() if k not in {"created_at_utc", "decision_id"}
    } == {k: v for k, v in second["decision"].items() if k not in {"created_at_utc", "decision_id"}}


def extra_strategy(store):
    store.ingest(
        Bundle(
            strategies=[
                Strategy(
                    id="additional",
                    name="Additional",
                    source="synthetic",
                    description="Synthetic entry",
                )
            ]
        ),
        "synthetic_revision",
    )


def test_configured_research_reopen_and_pending_billing(setup):
    first = adapter()
    price = quote()
    result = run(setup, first, quote=price)
    assert result["result"]["status"] == "COMPLETE", result
    assert first.calls == 1
    charges = rows(setup)
    assert len(charges) == 1 and charges[0]["provider"] == "SIMULATED_ONLY"
    assert charges[0]["reserved_cents"] == 5 and charges[0]["actual_cents"] is None
    assert charges[0]["status"] == "UNKNOWN"
    restored = AgentCoordinator(SimulationWorkspace(setup["work"].root), setup["catalog"][0].path)
    second = adapter()
    replay = restored.research_openai_offline(
        setup["request_id"], setup["permission"], second, quote=price
    )
    same_outcome(replay, result)
    assert second.calls == 0 and rows(setup) == charges
    operation = restored.journal.operation(setup["request_id"], "RESEARCH")
    assert operation["status"] == "COMPLETE" and operation["context_sha"]
    assert result["result"]["receipt"]["context_sha256"] == operation["context_sha"]


def test_no_permission_no_reservation(setup):
    provider = adapter()
    with pytest.raises(ValueError, match="EXTERNAL_REVIEW_REQUIRED"):
        setup["controller"].research_openai_offline(
            setup["request_id"], "review_fabricated", provider, quote=quote()
        )
    assert provider.calls == 0 and rows(setup) == []
    assert setup["controller"].journal.operation(setup["request_id"], "RESEARCH") is None


def test_budget_exhausted_before_call(setup):
    budget = Budget(setup["work"].ledger)
    previous = budget.reserve("existing_fixture", "other_fixture_use", 2000)
    budget.settle(previous, 2000, "Independent synthetic billing")
    provider = adapter()
    result = run(setup, provider, quote=quote())
    assert result["result"]["status"] == "BLOCKED" and provider.calls == 0
    assert len(rows(setup)) == 1 and budget.available() == 0


@pytest.mark.parametrize("scenario", ["timeout", "error"])
def test_uncertain_consumption_no_resend(setup, scenario):
    price = quote()
    first = adapter(scenario)
    result = run(setup, first, quote=price)
    assert result["result"] is None or result["result"]["status"] in {"BLOCKED", "UNKNOWN"}
    before = rows(setup)
    assert len(before) == 1 and before[0]["status"] == "UNKNOWN"
    assert before[0]["actual_cents"] is None and first.calls == 1
    second = adapter(scenario)
    replay = run(setup, second, quote=price)
    same_outcome(replay, result)
    assert rows(setup) == before and second.calls == 0


@pytest.mark.parametrize("point", ["AFTER_RESERVATION", "AFTER_INTENT", "AFTER_RESPONSE"])
def test_interruptions_keep_same_operation(setup, monkeypatch, point):
    ctrl = setup["controller"]
    price = quote()

    def cut(actual):
        if actual == point:
            raise KeyboardInterrupt("OFFLINE_CONTROLLED_INTERRUPTION")

    monkeypatch.setattr(ctrl, "fault", cut)
    first = adapter()
    with pytest.raises(KeyboardInterrupt):
        run(setup, first, quote=price)
    state = ctrl.journal.operation(setup["request_id"], "RESEARCH")["status"]
    assert state in {"RESERVED", "INTENT"}
    monkeypatch.setattr(ctrl, "fault", lambda point: None)
    second = adapter()
    replay = run(setup, second, quote=price)
    assert replay["decision"]["decision"] == "RECONCILE"
    assert second.calls == 0
    assert len(rows(setup)) == (0 if point == "AFTER_RESERVATION" else 1)
    if rows(setup):
        assert rows(setup)[0]["status"] == "UNKNOWN"


def test_two_callers_one_ledger_row_and_one_response(setup):
    providers = [adapter(), adapter()]
    price = quote()
    with ThreadPoolExecutor(max_workers=2) as pool:
        values = list(pool.map(lambda p: run(setup, p, quote=price), providers))
    same_outcome(values[0], values[1])
    assert sum(p.calls for p in providers) == 1 and len(rows(setup)) == 1


def test_same_research_slot_cannot_change_representation(setup):
    run(setup, adapter())
    with pytest.raises(ValueError, match="OPERATION_IDENTITY_CONFLICT"):
        setup["controller"].research(setup["request_id"], setup["permission"])


def test_changed_checkpoint_does_not_create_new_call(setup):
    provider = adapter()
    before = run(setup, provider)
    store, _ = setup["catalog"]
    extra_strategy(store)
    second = adapter()
    same_outcome(run(setup, second), before)
    assert second.calls == 0


def test_single_page_limit_never_follows_cursor(setup, monkeypatch):
    ctrl = setup["controller"]
    ctrl.limits = ContextLimits(page_size=1)
    # Fresh admission must preserve the exact policy of its original request.
    # A separate controlled controller/payload is created by the same public API.
    from trading_lab_agents.context import SourceDocument
    from trading_lab_orchestration.agent_coordinator import binding
    from trading_lab_orchestration.contracts import canonical

    payload = ctrl.journal.request(setup["request_id"])
    request = parse(bytes.fromhex(payload["request_hex"]))
    request["request_id"] = "single_page_request"
    ctrl.admit(
        canonical(request).encode(),
        (
            SourceDocument(
                reference_id=setup["doc"].reference_id,
                kind=setup["doc"].kind,
                content=setup["doc"].content,
            ),
        ),
        origin_key="single_page_event",
    )
    permit = ctrl.journal.approve(
        "single_page_request",
        "RESEARCH",
        binding(ctrl.journal.request("single_page_request")),
        actor="fixture_operator",
    )
    store, _ = setup["catalog"]
    extra_strategy(store)
    cursors = []
    original = QueryProfile.query

    def observed(self, operation, **kwargs):
        cursors.append(kwargs.get("cursor"))
        return original(self, operation, **kwargs)

    monkeypatch.setattr(QueryProfile, "query", observed)
    provider = adapter()
    with pytest.raises(ResearchError, match="CONTEXT_PAGE_LIMIT"):
        ctrl.research_openai_offline("single_page_request", permit, provider, quote=quote())
    assert all(cursor is None for cursor in cursors) and provider.calls == 0
    assert ctrl.journal.operation("single_page_request", "RESEARCH") is None and rows(setup) == []


def test_no_real_gate_issued_by_simulation_quote_or_permission(setup):
    with pytest.raises(ValueError, match="REAL_RESEARCH_BLOCKED"):
        require_real_research_admission()
    assert rows(setup) == []


def test_checkpoint_changes_between_capture_and_invocation_block(setup, monkeypatch):
    ctrl = setup["controller"]

    def change(point):
        if point == "BEFORE_CONTEXT":
            extra_strategy(setup["catalog"][0])

    monkeypatch.setattr(ctrl, "fault", change)
    provider = adapter()
    result = run(setup, provider, quote=quote())
    assert result["result"]["status"] == "BLOCKED"
    assert result["result"]["error_code"] == "FROZEN_RESEARCH_CONTEXT_CHANGED"
    assert provider.calls == 0 and len(rows(setup)) == 1
    assert rows(setup)[0]["status"] == "UNKNOWN" and rows(setup)[0]["actual_cents"] is None


def test_fresh_permission_does_not_create_second_research_slot(setup):
    from trading_lab_orchestration.agent_coordinator import binding

    run(setup, adapter())
    ctrl = setup["controller"]
    ref = ctrl.journal.approve(
        setup["request_id"],
        "RESEARCH",
        binding(ctrl.journal.request(setup["request_id"])),
        actor="fixture_operator",
    )
    second = adapter()
    with pytest.raises(ValueError, match="OPERATION_IDENTITY_CONFLICT"):
        ctrl.research_openai_offline(setup["request_id"], ref, second)
    assert second.calls == 0


def test_synthetic_settlement_repeated_no_new_charge(setup):
    price = quote()
    result = run(setup, adapter(), quote=price)
    call = rows(setup)[0]
    ctrl = setup["controller"]
    assert ctrl.budget.reconcile(call["call_id"], 3, proof(call["call_id"], 3)) is True
    assert ctrl.budget.reconcile(call["call_id"], 3, proof(call["call_id"], 3)) is False
    replay = run(setup, adapter(), quote=price)
    same_outcome(replay, result)
    assert len(rows(setup)) == 1
    assert rows(setup)[0]["actual_cents"] == 3 and ctrl.budget.budget.available() == 1997
