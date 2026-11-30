"""D4-M01: settle the truth, then block new spend from canonical persisted facts."""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest

from tests.coordinator.conftest import setup as setup
from tests.coordinator.test_budget import proof, quote
from tests.designer.conftest import specification
from trading_lab_catalog.verification import parse, sha
from trading_lab_orchestration.agent_budget import BudgetQuoteOverrun, SimulationBudget
from trading_lab_orchestration.agent_coordinator import AgentCoordinator, binding
from trading_lab_orchestration.agent_store import SimulationWorkspace
from trading_lab_orchestration.audit_model import Budget
from trading_lab_orchestration.contracts import canonical


def invoice(call, cents):
    raw = canonical(
        {
            "kind": "SYNTHETIC_INDEPENDENT_INVOICE",
            "call_id": call,
            "actual_cents": cents,
            "not_real_billing": True,
        }
    ).encode()
    return raw, {**proof(call, cents), "source_sha256": sha(raw)}


def pending(d, *, maximum=5, key="a" * 64):
    guard = d["controller"].budget
    call = guard.reserve(d["request_id"], "RESEARCH", key, quote(maximum))
    guard.pending(call)
    return guard, call


def overrun(d):
    guard, call = pending(d)
    raw, evidence = invoice(call, 6)
    with pytest.raises(BudgetQuoteOverrun) as caught:
        guard.reconcile(call, 6, evidence, invoice_bytes=raw)
    assert caught.value.diagnostic["charges"][0]["actual_cents"] == 6
    assert caught.value.diagnostic["charges"][0]["guaranteed_maximum_cents"] == 5
    return guard, call, raw, evidence


@pytest.mark.parametrize("cents", [4, 5])
def test_d4_m01_normal_invoice_settles_once(setup, cents):
    guard, call = pending(setup)
    raw, evidence = invoice(call, cents)
    assert guard.reconcile(call, cents, evidence, invoice_bytes=raw) is True
    assert guard.reconcile(call, cents, evidence, invoice_bytes=raw) is False
    row = guard.attributable(setup["request_id"])[0]
    assert (row["status"], row["actual_cents"], row["reserved_cents"]) == ("SETTLED", cents, 5)
    assert guard.clear() == 2000 - cents


def test_d4_m01_overrun_is_settled_and_repeat_is_still_blocked(setup):
    guard, call, raw, evidence = overrun(setup)
    before = guard.attributable(setup["request_id"])
    assert len(before) == 1 and before[0]["status"] == "SETTLED"
    assert before[0]["actual_cents"] == 6 and before[0]["reserved_cents"] == 5
    assert parse(before[0]["provenance"]) == evidence
    with pytest.raises(BudgetQuoteOverrun):
        guard.reconcile(call, 6, evidence, invoice_bytes=raw)
    assert guard.attributable(setup["request_id"]) == before
    with pytest.raises(BudgetQuoteOverrun):
        guard.clear()


@pytest.mark.parametrize("stage", ["RESEARCH", "DESIGN", "AUDIT"])
@pytest.mark.parametrize("reopen", [False, True])
def test_d4_m01_every_role_and_new_request_block_after_restart(setup, stage, reopen):
    guard, *_ = overrun(setup)
    if reopen:
        guard = SimulationBudget(SimulationWorkspace(setup["work"].root))
    with pytest.raises(BudgetQuoteOverrun):
        guard.reserve("another_request", stage, "b" * 64, quote())
    assert len(guard.budget.inspect()["calls"]) == 1


def test_d4_m01_month_rollover_and_new_quote_do_not_resolve_excess(setup, monkeypatch):
    guard, *_ = overrun(setup)
    monkeypatch.setattr(Budget, "month", staticmethod(lambda: "2038-01"))
    guard.budget.open_month(0, "Synthetic new month, not an excess resolution")
    guard = SimulationBudget(SimulationWorkspace(setup["work"].root))
    with pytest.raises(BudgetQuoteOverrun):
        guard.reserve("other_request", "DESIGN", "b" * 64, quote(1))
    assert len(guard.budget.inspect()["calls"]) == 1


def test_d4_m01_two_concurrent_reservations_cannot_follow_overrun(setup):
    guard, *_ = overrun(setup)

    def reserve(i):
        with pytest.raises(BudgetQuoteOverrun):
            guard.reserve("independent_" + str(i), "AUDIT", str(i) * 64, quote())

    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(reserve, [1, 2]))
    assert len(guard.budget.inspect()["calls"]) == 1


def test_d4_m01_settlement_race_never_admits_new_spend(setup):
    guard, call = pending(setup)
    raw, evidence = invoice(call, 6)
    barrier = Barrier(2)

    def settle():
        barrier.wait()
        with pytest.raises(BudgetQuoteOverrun):
            guard.reconcile(call, 6, evidence, invoice_bytes=raw)

    def reserve():
        barrier.wait()
        with pytest.raises(ValueError, match="UNKNOWN_API_SPEND|GUARANTEED_QUOTE_EXCEEDED"):
            guard.reserve("another_request", "DESIGN", "b" * 64, quote())

    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(lambda fn: fn(), [settle, reserve]))
    assert len(guard.budget.inspect()["calls"]) == 1
    assert guard.budget.inspect()["calls"][0]["actual_cents"] == 6


@pytest.mark.parametrize("quoted", [False, True])
def test_d4_m01_i08_design_blocked_without_call_or_budget_reservation(setup, quoted):
    d = setup
    owner = d["controller"]
    req = d["request_id"]
    research = owner.research(req, d["permission"], quote=quote())
    assert research["result"]["status"] == "COMPLETE"
    call = owner.budget.attributable(req)[0]["call_id"]
    raw, evidence = invoice(call, 6)
    with pytest.raises(BudgetQuoteOverrun):
        owner.budget.reconcile(call, 6, evidence, invoice_bytes=raw)
    candidate = research["result"]["hypothesis"]["candidates"][0]["hypothesis_id"]
    permit = owner.journal.approve(
        req, "DESIGN", owner.design_binding(req, candidate, d["cap"]), actor="fixture_operator"
    )
    frozen_quote = quote() if quoted else None
    result = owner.design(
        req,
        candidate,
        permit,
        d["cap"],
        canonical(specification(d["handoff"], d["cap"])).encode(),
        quote=frozen_quote,
    )
    assert result["result"]["status"] == "BLOCKED"
    assert result["result"]["error_code"] == "GUARANTEED_QUOTE_EXCEEDED"
    assert result["result"]["budget_diagnostic"]["charges"][0]["actual_cents"] == 6
    row = owner.journal.operation(req, "DESIGN")
    assert row["context_hex"] is None and parse(row["receipt_json"])["observed_fake_calls"] == 0
    assert len(owner.budget.attributable(req)) == 1
    again = owner.design(
        req,
        candidate,
        permit,
        d["cap"],
        canonical(specification(d["handoff"], d["cap"])).encode(),
        quote=frozen_quote,
    )
    assert again["result"] == result["result"]


@pytest.mark.parametrize(
    "condition", ["wrong_sha", "wrong_call", "wrong_cents", "extra", "duplicate", "nan"]
)
def test_d4_m01_invalid_invoice_does_not_fabricate_settlement(setup, condition):
    guard, call = pending(setup)
    raw, evidence = invoice(call, 6)
    if condition == "wrong_sha":
        evidence["source_sha256"] = "0" * 64
    else:
        data = parse(raw)
        if condition == "wrong_call":
            data["call_id"] = "invented_call"
        if condition == "wrong_cents":
            data["actual_cents"] = 5
        if condition == "extra":
            data["authorization"] = True
        raw = canonical(data).encode()
        if condition == "duplicate":
            raw = raw[:-1] + b',"actual_cents":6}'
        if condition == "nan":
            raw = raw.replace(b'"actual_cents":6', b'"actual_cents":NaN')
        evidence["source_sha256"] = sha(raw)
    with pytest.raises(ValueError):
        guard.reconcile(call, 6, evidence, invoice_bytes=raw)
    row = guard.attributable(setup["request_id"])[0]
    assert row["status"] == "UNKNOWN" and row["actual_cents"] is None


def test_d4_m01_original_quote_not_hard_cap_or_later_quote(setup):
    guard, call = pending(setup, maximum=3)
    raw, evidence = invoice(call, 4)
    with pytest.raises(BudgetQuoteOverrun) as caught:
        guard.reconcile(call, 4, evidence, invoice_bytes=raw)
    assert caught.value.diagnostic["charges"][0]["guaranteed_maximum_cents"] == 3
    with pytest.raises(BudgetQuoteOverrun):
        guard.reserve(setup["request_id"], "RESEARCH", "a" * 64, quote(5))


def test_d4_m01_billing_records_truth_and_persists_structured_block(setup):
    d = setup
    host = d["controller"]
    req = d["request_id"]
    assert host.research(req, d["permission"], quote=quote())["result"]["status"] == "COMPLETE"
    row = host.budget.attributable(req)[0]
    _, evidence = invoice(row["call_id"], 6)
    proofs = [evidence]
    permit = host.journal.approve(
        req, "BILLING", binding({"proofs": proofs}), actor="fixture_operator"
    )
    result = host.reconcile_billing(req, permit, proofs)
    assert result["result"]["status"] == "BLOCKED"
    assert result["result"]["budget_diagnostic"]["charges"][0]["actual_cents"] == 6
    assert host.budget.attributable(req)[0]["status"] == "SETTLED"
    reopened = AgentCoordinator(SimulationWorkspace(d["work"].root), d["catalog"][0].path)
    assert reopened.reconcile_billing(req, permit, proofs)["result"] == result["result"]
    with pytest.raises(BudgetQuoteOverrun):
        reopened.close(req)


def test_d4_m01_frozen_quote_detects_changed_reservation(setup):
    d = setup
    host = d["controller"]
    req = d["request_id"]
    assert host.research(req, d["permission"], quote=quote(3))["result"]["status"] == "COMPLETE"
    call = host.budget.attributable(req)[0]["call_id"]
    # Corruption injection in disposable ledger, not a permitted billing update.
    with d["work"].ledger.transaction() as c:
        c.execute("UPDATE api_calls SET reserved_cents=5 WHERE call_id=?", (call,))
    raw, evidence = invoice(call, 4)
    with pytest.raises(ValueError, match="GUARANTEED_BOUND_CHANGED"):
        host.budget.reconcile(call, 4, evidence, invoice_bytes=raw)
    assert host.budget.attributable(req)[0]["actual_cents"] is None
