"""Deterministic acceptance C01-C17 around the existing coordinator mechanisms."""

import json
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from trading_lab_agents.context import ContextLimits, ResearchError
from trading_lab_agents.coordination_models import CoordinationDecision
from trading_lab_catalog.verification import parse, sha
from trading_lab_orchestration import agent_context
from trading_lab_orchestration.agent_coordinator import AgentCoordinator, binding
from trading_lab_orchestration.agent_store import SimulationWorkspace
from trading_lab_orchestration.audit_model import Budget
from trading_lab_orchestration.processes import safe_environment

from .conftest import research
from .test_budget import proof, quote, settle


def restart(d, **kwargs):
    return AgentCoordinator(SimulationWorkspace(d["work"].root), d["catalog"][0].path, **kwargs)


def test_c02_concurrent_admission_across_hosts_one_operation_and_receipt(setup):
    d = setup

    def admit(_):
        return restart(d).admit(
            d["handoff"]["request"], (d["doc"],), origin_key="operator_event_001"
        )

    with ThreadPoolExecutor(max_workers=4) as pool:
        assert len(set(pool.map(admit, range(4)))) == 1

    def invoke(_):
        try:
            return restart(d).research(d["request_id"], d["permission"])
        except ValueError as exc:
            assert "owns the OS lock" in str(exc)
            return None

    with ThreadPoolExecutor(max_workers=4) as pool:
        values = list(pool.map(invoke, range(4)))
    assert any(v is not None for v in values)
    final = research(d)
    assert final["result"]["status"] == "COMPLETE"
    with d["work"].queue.connection() as c:
        assert c.execute("SELECT count(*) FROM agent_requests").fetchone()[0] == 1
        assert c.execute("SELECT count(*) FROM agent_operations").fetchone()[0] == 1
    op = d["controller"].journal.operation(d["request_id"], "RESEARCH")
    assert parse(op["receipt_json"])["observed_fake_calls"] == 1


@pytest.mark.parametrize(
    "point,expected_calls,complete",
    [
        ("AFTER_RESERVATION", 0, False),
        ("BEFORE_CONTEXT", 0, False),
        ("CONTEXT_PREPARED", 0, False),
        ("AFTER_INTENT", 0, False),
        ("AFTER_RESPONSE", 1, False),
        ("BEFORE_RESULT_COMMIT", 1, False),
        ("AFTER_RESULT_COMMIT", 1, True),
    ],
)
def test_c03_boundaries_preserve_observed_calls_without_replay(
    setup, point, expected_calls, complete
):
    d = setup

    def fault(now):
        if now == point:
            raise KeyboardInterrupt()

    d["controller"].fault = fault
    with pytest.raises(KeyboardInterrupt):
        research(d)
    host = restart(d)
    recovered = host.research(d["request_id"], d["permission"])
    assert (recovered["result"] is not None) == complete
    with d["work"].queue.connection() as c:
        events = [parse(r[0]) for r in c.execute("SELECT payload FROM agent_events")]
    observed = [e["observed_fake_calls"] for e in events if "observed_fake_calls" in e]
    assert max(observed, default=0) == expected_calls
    assert host.research(d["request_id"], d["permission"])["result"] == recovered["result"]


@pytest.mark.parametrize("when,complete", [("during", False), ("after", True)])
def test_c04_real_process_exit_around_local_commit(setup, when, complete):
    d = setup
    code = r"""
import os,sys
from pathlib import Path
from trading_lab_orchestration.agent_store import SimulationWorkspace
from trading_lab_orchestration.agent_coordinator import AgentCoordinator
host=AgentCoordinator(SimulationWorkspace(Path(sys.argv[1])),Path(sys.argv[2]))
if sys.argv[5]=='during':
    event=host.journal.event
    def crash(c,r,p):
        event(c,r,p)
        if p.get('stage')=='RESEARCH' and p.get('state')=='COMPLETE':
            os._exit(77)
    host.journal.event=crash
else:
    def crash(point):
        if point=='AFTER_RESULT_COMMIT':
            os._exit(77)
    host.fault=crash
host.research(sys.argv[3],sys.argv[4])
"""
    root = Path(__file__).parents[2]
    child = subprocess.run(
        [
            sys.executable,
            "-B",
            "-c",
            code,
            str(d["work"].root),
            str(d["catalog"][0].path),
            d["request_id"],
            d["permission"],
            when,
        ],
        env=safe_environment(root),
        capture_output=True,
        timeout=30,
    )
    assert child.returncode == 77, child.stderr.decode(errors="replace")
    recovered = restart(d).research(d["request_id"], d["permission"])
    assert (recovered["result"] is not None) == complete
    row = d["controller"].journal.operation(d["request_id"], "RESEARCH")
    if complete:
        assert row["result_json"] and row["receipt_json"] and row["status"] == "COMPLETE"
    else:
        assert (
            row["status"] == "INTENT" and row["result_json"] is None and row["receipt_json"] is None
        )


def test_c03_explicit_abandon_does_not_reuse_permission(setup):
    d = setup
    d["controller"].fault = lambda p: (
        (_ for _ in ()).throw(KeyboardInterrupt()) if p == "AFTER_INTENT" else None
    )
    with pytest.raises(KeyboardInterrupt):
        research(d)
    host = restart(d)
    expected = host.reconciliation_binding(d["request_id"], "RESEARCH", "ABANDON_WITHOUT_RETRY")
    with pytest.raises(ValueError, match="EXTERNAL_REVIEW_REQUIRED"):
        host.abandon(d["request_id"], "RESEARCH", d["permission"])
    permit = host.journal.approve(d["request_id"], "RECONCILE", expected, actor="fixture_operator")
    value = host.abandon(d["request_id"], "RESEARCH", permit)
    assert value["result"]["status"] == "BLOCKED"
    assert host.research(d["request_id"], d["permission"])["result"] == value["result"]


@pytest.mark.parametrize("decision", ["RUN", "SEND", "GRANT", "APPROVE", "TRADE"])
def test_c08_complete_forged_adviser_contract_rejected(setup, decision):
    value = setup["controller"].inspect(setup["request_id"], "RESEARCH")["decision"]
    value["decision"] = decision
    with pytest.raises(ValueError):
        CoordinationDecision.model_validate(value)
    with pytest.raises(ValueError):
        CoordinationDecision.model_validate({**value, "specification_reviewed": True})
    with setup["work"].queue.connection() as c:
        assert c.execute("SELECT count(*) FROM agent_operations").fetchone()[0] == 0


@pytest.mark.parametrize("status", ["RESERVED", "UNKNOWN"])
def test_c05_pending_any_month_blocks_new_quotes_without_provider(setup, monkeypatch, status):
    guard = setup["controller"].budget
    call = guard.reserve("request_01", "RESEARCH", "a" * 64, quote())
    if status == "UNKNOWN":
        guard.pending(call)
    monkeypatch.setattr(Budget, "month", staticmethod(lambda: "2034-01"))
    guard.budget.open_month(0, "Synthetic reconciled opening")
    with pytest.raises(ValueError, match="UNKNOWN_API_SPEND"):
        guard.reserve("other", "DESIGN", "b" * 64, quote())
    assert len(guard.budget.inspect()["calls"]) == 1


def test_c06_modified_canonical_ledger_reference_is_rejected(setup):
    guard = setup["controller"].budget
    original = guard.budget.store.path
    guard.budget.store.path = original.with_name("alternative.sqlite3")
    with pytest.raises(ValueError, match="ALTERNATIVE_LEDGER_FORBIDDEN"):
        guard.reserve("request_01", "RESEARCH", "a" * 64, quote())
    assert not guard.budget.store.path.exists()


def test_c07_limits_survive_restart_and_role_month_changes(setup, monkeypatch):
    d = setup
    for i, stage in enumerate(("RESEARCH", "DESIGN", "AUDIT")):
        host = restart(d)
        call = host.budget.reserve(d["request_id"], stage, str(i) * 64, quote())
        settle(host.budget, call, 0)
    monkeypatch.setattr(Budget, "month", staticmethod(lambda: "2034-02"))
    host = restart(d)
    host.budget.budget.open_month(0, "Synthetic reconciled opening")
    with pytest.raises(ValueError, match="RESEARCH_BUDGET_EXHAUSTED"):
        host.budget.reserve(d["request_id"], "RESEARCH", "e" * 64, quote(1))
    assert len(host.budget.attributable(d["request_id"])) == 3


def test_c13_concurrent_settlement_is_attributable_once(setup):
    guard = setup["controller"].budget
    call = guard.reserve("request_01", "RESEARCH", "a" * 64, quote())
    guard.pending(call)
    with ThreadPoolExecutor(max_workers=4) as pool:
        values = list(pool.map(lambda _: guard.reconcile(call, 3, proof(call)), range(4)))
    assert values.count(True) == 1 and values.count(False) == 3
    assert guard.budget.available() == 1997
    with pytest.raises(ValueError):
        guard.reconcile(call, 1, {**proof(call, 1), "actual_cents": True})


QUERIES = [
    {"operation": "list_strategies", "arguments": {"page_size": 20}},
    {"operation": "search_experiments", "arguments": {"page_size": 20}},
]


@pytest.mark.parametrize("unstable", [False, True])
def test_c17_compound_snapshots_bounded_recapture_no_effect(setup, monkeypatch, unstable):
    original = agent_context.CatalogReader
    observed = []

    class Reader:
        def __init__(self, path):
            self.reader = original(path)

        def for_profile(self, name):
            assert name == "coordinator"
            profile = self.reader.for_profile(name)

            class Profile:
                def query(self, *args, **kwargs):
                    response = profile.query(*args, **kwargs)
                    observed.append(response["checkpoint"])
                    if len(observed) % 2 == 0 and (unstable or len(observed) == 2):
                        response = {**response, "checkpoint": "f" * 64}
                    return response

            return Profile()

    monkeypatch.setattr(agent_context, "CatalogReader", Reader)
    if unstable:
        with pytest.raises(ResearchError, match="CURSOR_INVALIDATED"):
            setup["controller"].read_context(setup["request_id"], QUERIES)
        assert len(observed) == 6
    else:
        result = setup["controller"].read_context(setup["request_id"], QUERIES)
        assert result["context"]["metrics"]["captures"] == 2 and len(observed) == 4
    with setup["work"].queue.connection() as c:
        assert c.execute("SELECT count(*) FROM agent_operations").fetchone()[0] == 0


def test_c14_expected_checkpoint_never_silently_recaptured(setup):
    with pytest.raises(ResearchError, match="REVIEW_CHECKPOINT_CHANGED"):
        setup["controller"].read_context(setup["request_id"], QUERIES, expected_checkpoint="e" * 64)


def test_c15_profile_privacy_and_fixture_invariance(setup):
    root = setup["catalog"][0].path.parent
    before = {str(p): sha(p.read_bytes()) for p in root.iterdir() if p.is_file()}
    result = setup["controller"].read_context(setup["request_id"], QUERIES)
    raw = json.dumps(result)
    assert "C:/Users/private" not in raw and "never-return" not in raw
    assert before == {str(p): sha(p.read_bytes()) for p in root.iterdir() if p.is_file()}
    with pytest.raises(ResearchError, match="QUERY_REJECTED"):
        setup["controller"].read_context(
            setup["request_id"], [{"operation": "execute_sql", "arguments": {}}]
        )


@pytest.mark.parametrize(
    "limits,code",
    [
        (ContextLimits(max_bytes=1024), "CONTEXT_LIMIT_EXCEEDED"),
        (ContextLimits(max_queries=1), "CONTEXT_QUERY_LIMIT"),
        (ContextLimits(page_size=1, max_pages=1), "CONTEXT_PAGE_LIMIT"),
    ],
)
def test_c15_c17_limits_no_truncation_or_provider(setup, limits, code):
    # Keep frozen policy coherent: the compound gateway uses the host's limits.
    setup["controller"].limits = limits
    query = (
        [{"operation": "list_strategies", "arguments": {"page_size": 1}}]
        if code == "CONTEXT_PAGE_LIMIT"
        else QUERIES
    )
    from trading_lab_orchestration.agent_context import capture

    with pytest.raises(ResearchError, match=code):
        capture(setup["controller"], query)


def test_c16_closed_research_does_not_admit_new_operations(setup):
    d = setup
    research(d, scenario="none")
    d["controller"].close(d["request_id"])
    permit = d["controller"].journal.approve(
        d["request_id"], "BILLING", binding({"proofs": []}), actor="fixture_operator"
    )
    with pytest.raises(ValueError, match="EXPEDIENT_CLOSED"):
        d["controller"].reconcile_billing(d["request_id"], permit, [])
