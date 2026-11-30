from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta

import pytest

from trading_lab_agents.coordination_models import SyntheticQuote
from trading_lab_orchestration.agent_budget import SimulationBudget
from trading_lab_orchestration.audit_model import Budget

from .conftest import research


def quote(cents=5, *, expired=False):
    return SyntheticQuote(
        maximum_cents=cents,
        expires_utc=(datetime.now(UTC) + timedelta(days=-1 if expired else 1))
        .isoformat()
        .replace("+00:00", "Z"),
    )


def proof(call_id, cents=3):
    return {
        "mode": "SIMULATED_INDEPENDENT_BILLING",
        "call_id": call_id,
        "actual_cents": cents,
        "source_sha256": "a" * 64,
    }


def settle(guard, call_id, cents=3):
    guard.pending(call_id)
    return guard.reconcile(call_id, cents, proof(call_id, cents))


def test_c05_unknown_spend_blocks_month_rollover(setup, monkeypatch):
    guard = setup["controller"].budget
    call = guard.reserve("request_01", "RESEARCH", "a" * 64, quote())
    guard.pending(call)
    monkeypatch.setattr(Budget, "month", staticmethod(lambda: "2031-01"))
    guard.budget.open_month(0, "Synthetic new UTC month")
    with pytest.raises(ValueError, match="UNKNOWN_API_SPEND"):
        guard.reserve("request_02", "RESEARCH", "b" * 64, quote())


def test_c05_unknown_opening_balance_blocks(setup, monkeypatch):
    guard = setup["controller"].budget
    monkeypatch.setattr(Budget, "month", staticmethod(lambda: "2032-01"))
    with pytest.raises(ValueError, match="ACCOUNTING_UNKNOWN"):
        guard.reserve("request_01", "RESEARCH", "a" * 64, quote())


@pytest.mark.parametrize("stage", ["SEND", "GRANT", "TRADE", "NOTICE", "openai-audit-v1:forged"])
def test_c06_purpose_cannot_be_supplied_by_model(setup, stage):
    with pytest.raises(ValueError, match="PURPOSE_FORBIDDEN"):
        setup["controller"].budget.reserve("request_01", stage, "a" * 64, quote())


def test_c06_alternative_ledger_rejected(setup, tmp_path):
    with pytest.raises(ValueError, match="ALTERNATIVE_LEDGER_FORBIDDEN"):
        SimulationBudget(setup["work"], ledger=tmp_path / "alternative.sqlite3")


def test_c07_three_calls_fifteen_cents_across_roles(setup):
    guard = setup["controller"].budget
    for i, stage in enumerate(("RESEARCH", "DESIGN", "AUDIT")):
        call = guard.reserve("request_01", stage, str(i) * 64, quote())
        settle(guard, call)
    with pytest.raises(ValueError, match="RESEARCH_BUDGET_EXHAUSTED"):
        guard.reserve("request_01", "RESEARCH", "c" * 64, quote(1))
    assert guard.budget.available() == 1991


def test_c07_preventive_1600_and_global_2000(setup):
    guard = setup["controller"].budget
    call = guard.budget.reserve("synthetic_other_project_use", "existing-purpose", 1598)
    guard.budget.settle(call, 1598, "Independent synthetic fixture invoice")
    with pytest.raises(ValueError, match="1600_CENTS"):
        guard.reserve("request_01", "RESEARCH", "a" * 64, quote())
    with pytest.raises(ValueError, match="GLOBAL_API_BUDGET_EXHAUSTED"):
        guard.budget.reserve("synthetic_other_project_use", "too-large", 403)


def test_c07_research_bound_counts_reserved_not_only_actual(setup):
    guard = setup["controller"].budget
    for i in range(3):
        call = guard.reserve("request_01", "RESEARCH", str(i) * 64, quote())
        settle(guard, call, 0)
    with pytest.raises(ValueError, match="RESEARCH_BUDGET_EXHAUSTED"):
        guard.reserve("request_01", "AUDIT", "f" * 64, quote(1))


def test_c02_duplicate_reservation_concurrent(setup):
    guard = setup["controller"].budget
    with ThreadPoolExecutor(max_workers=4) as pool:
        calls = list(
            pool.map(lambda _: guard.reserve("request_01", "RESEARCH", "a" * 64, quote()), range(4))
        )
    assert len(set(calls)) == 1
    assert len(guard.budget.inspect()["calls"]) == 1


def test_c13_reconciliation_once_and_conflicting_proof(setup):
    guard = setup["controller"].budget
    call = guard.reserve("request_01", "RESEARCH", "a" * 64, quote())
    guard.pending(call)
    assert guard.reconcile(call, 3, proof(call)) is True
    assert guard.reconcile(call, 3, proof(call)) is False
    with pytest.raises(ValueError, match="CONFLICT"):
        guard.reconcile(call, 2, proof(call, 2))


def test_c05_expired_quote_does_not_reserve(setup):
    with pytest.raises(ValueError, match="SYNTHETIC_PRICE_EXPIRED"):
        setup["controller"].budget.reserve("request_01", "RESEARCH", "a" * 64, quote(expired=True))
    assert setup["controller"].budget.budget.inspect()["calls"] == []


def test_c13_integrated_simulation_requires_billing_without_inventing_zero(setup):
    q = quote()
    value = research(setup, quote=q)
    assert value["result"]["status"] == "COMPLETE", value
    guard = setup["controller"].budget
    calls = guard.budget.inspect()["calls"]
    assert len(calls) == 1 and calls[0]["status"] == "UNKNOWN" and calls[0]["actual_cents"] is None
    assert research(setup, quote=q)["result"] == value["result"]
    assert len(guard.budget.inspect()["calls"]) == 1
