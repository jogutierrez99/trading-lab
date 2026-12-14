"""MVP-02B functional fixtures: admitted B4 input, fake Designer, original Journal."""

from concurrent.futures import ThreadPoolExecutor
from copy import copy, deepcopy
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from threading import Barrier
from types import SimpleNamespace

import pytest

from tests.coordinator.test_design_intake import circuit as admitted_circuit
from tests.coordinator.test_design_intake import prepared as admitted_prepared
from tests.coordinator.test_design_intake import review, rows
from tests.designer.conftest import specification
from trading_lab_agents.designer_context import DesignerContext
from trading_lab_agents.designer_host import DesignReviewHost
from trading_lab_agents.designer_provider import FakeDesignerProvider
from trading_lab_catalog.verification import parse, sha
from trading_lab_orchestration import design_execution, design_intake
from trading_lab_orchestration.agent_coordinator import AgentCoordinator
from trading_lab_orchestration.agent_store import AgentJournal
from trading_lab_orchestration.contracts import canonical
from trading_lab_orchestration.operational_workspace import OperationalWorkspace


@pytest.fixture
def circuit(setup, tmp_path, monkeypatch):
    return admitted_circuit.__wrapped__(setup, tmp_path, monkeypatch)


@pytest.fixture
def design_data(circuit, setup):
    intake, args, work, _ = admitted_prepared.__wrapped__(circuit, setup)
    entry = intake.handoff(*args, decision_ref=review(intake, args))
    owner = AgentCoordinator.design_execution(intake.journal, setup["catalog"][0].path)
    handoff = {**setup["handoff"], "candidate": parse(entry.hypothesis_bytes)["candidates"][0]}
    proposal = specification(handoff, setup["cap"])
    provider = FakeDesignerProvider(canonical(proposal).encode())
    return SimpleNamespace(
        owner=owner,
        entry=entry,
        cap=setup["cap"],
        provider=provider,
        work=work,
        proposal=proposal,
        catalogue=setup["catalog"][0].path,
    )


def authorize(data, *, binding=None, reference="human_design_001"):
    binding = binding or data.owner.prepare(data.entry, data.cap, data.provider)
    return data.owner.authorize(
        binding,
        actor="operator",
        authorization_ref=reference,
        authorization_sha=sha(b"Independent synthetic human design execution authorization"),
        expires_at_utc=(datetime.now(UTC) + timedelta(minutes=20)).strftime("%Y-%m-%dT%H:%M:%SZ"),
    )


def execute(data, ref):
    return data.owner.execute(data.entry, ref, data.cap, data.provider)


def reopened(data):
    work = OperationalWorkspace(data.work.authorized_root, data.work.root)
    return AgentCoordinator.design_execution(AgentJournal(work), data.catalogue)


def test_valid_prepared_design_persisted_without_economic_or_b4_changes(design_data):
    d = design_data
    before_queue, before_ledger = rows(d.work.queue), rows(d.work.ledger)
    ledger_sha = sha(d.work.ledger.path.read_bytes())
    ref = authorize(d)
    result = execute(d, ref)
    assert result["state"] == "SPECIFICATION_PREPARED", result
    assert result["result"]["specification"]["status"] == "SPECIFICATION_PREPARED"
    spec = result["result"]["specification"]
    assert result["specification_sha"] == sha(canonical(spec).encode())
    assert result["manifest_sha"] is not None
    assert d.provider.calls == 1
    assert reopened(d).inspect(result["execution_id"]) == result
    after_queue = rows(d.work.queue)
    assert {k: v for k, v in before_queue.items() if k != "agent_events"} == {
        k: v for k, v in after_queue.items() if k != "agent_events"
    }
    assert rows(d.work.ledger) == before_ledger
    assert sha(d.work.ledger.path.read_bytes()) == ledger_sha
    with d.work.queue.connection() as conn:
        events = [parse(row[0]) for row in conn.execute("SELECT payload FROM agent_events")]
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
    attempt = next(e for e in events if e.get("kind") == "DESIGN_EXECUTION_ATTEMPT")
    intent = next(e for e in events if e.get("kind") == "DESIGN_EXECUTION_INTENT")
    saved = next(e for e in events if e.get("kind") == "DESIGN_EXECUTION_RESULT")
    assert bytes.fromhex(attempt["scientific_context_hex"]) == d.entry.context_bytes
    packet = parse(bytes.fromhex(intent["context_hex"]))
    assert packet["host_review"]["scientific_response_sha"] == d.entry.binding.response_sha
    assert packet["host_review"]["mode"] == "ADMITTED_B4_FAKE_DESIGN_REVIEW_ONLY"
    assert saved["book"]["result"] == result["result"]
    assert saved["book"]["result"]["receipt"]["agent_id"] == "quant_strategy_designer_v1"
    assert saved["observed_fake_calls"] == 1
    assert not (d.work.root / "simulation.json").exists()


@pytest.mark.parametrize("reference", [None, "generate", "missing"])
def test_missing_or_research_authority_never_invokes(design_data, reference):
    with pytest.raises(ValueError, match="DESIGN_EXECUTION_AUTHORIZATION_REQUIRED"):
        execute(design_data, reference)
    assert design_data.provider.calls == 0


@pytest.mark.parametrize("field", ["candidate_id", "input_binding_sha", "designer_catalogue_sha"])
def test_incompatible_authority_never_invokes(design_data, field):
    d = design_data
    binding = d.owner.prepare(d.entry, d.cap, d.provider)
    bad = binding.model_copy(update={field: "other" if field == "candidate_id" else "0" * 64})
    ref = authorize(d, binding=bad)
    with pytest.raises(ValueError, match="DESIGN_EXECUTION_AUTHORIZATION_MISMATCH"):
        execute(d, ref)
    assert d.provider.calls == 0


def test_foreign_request_authority_never_invokes(design_data):
    d = design_data
    d.owner.journal.admit("other_request", "other_origin", {"synthetic": True})
    binding = d.owner.prepare(d.entry, d.cap, d.provider).model_copy(
        update={"request_id": "other_request"}
    )
    ref = authorize(d, binding=binding)
    with pytest.raises(ValueError, match="DESIGN_EXECUTION_AUTHORIZATION_MISMATCH"):
        execute(d, ref)
    assert d.provider.calls == 0


def test_wrong_stage_or_real_provider_rejected(design_data):
    d = design_data
    binding = d.owner.prepare(d.entry, d.cap, d.provider).model_copy(update={"stage": "BACKTEST"})
    with pytest.raises(ValueError, match="INVALID_ADMISSION_DOCUMENT"):
        authorize(d, binding=binding)
    with pytest.raises(TypeError, match="EXACT_FAKE_DESIGNER_REQUIRED"):
        d.owner.prepare(d.entry, d.cap, object())
    with pytest.raises(TypeError, match="HOST_DESIGN_EXECUTION_WITNESS_REQUIRED"):
        DesignReviewHost().review_admitted(object(), capabilities=d.cap)
    assert d.provider.calls == 0


@pytest.mark.parametrize("which", ["execution", "scientific"])
def test_expired_authority_never_invokes(design_data, monkeypatch, which):
    d = design_data
    ref = authorize(d)

    class Later(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime.now(UTC) + timedelta(hours=1)

    monkeypatch.setattr(
        design_execution if which == "execution" else design_intake, "datetime", Later
    )
    with pytest.raises(ValueError, match="NOT_CURRENT"):
        execute(d, ref)
    assert d.provider.calls == 0


@pytest.mark.parametrize("field", ["request_bytes", "hypothesis_bytes", "context_bytes", "binding"])
def test_changed_scientific_input_never_invokes(design_data, field):
    d = design_data
    ref = authorize(d)
    value = (
        d.entry.binding.model_copy(update={"response_sha": "0" * 64})
        if field == "binding"
        else getattr(d.entry, field) + b" "
    )
    changed = replace(d.entry, **{field: value})
    with pytest.raises(ValueError):
        d.owner.execute(changed, ref, d.cap, d.provider)
    assert d.provider.calls == 0


def test_changed_capabilities_checkpoint_or_provider_never_invokes(design_data, monkeypatch):
    d = design_data
    ref = authorize(d)
    changed = copy(d.cap)
    changed.fingerprint = "0" * 64
    with pytest.raises(ValueError, match="CAPABILITIES_CHANGED"):
        d.owner.execute(d.entry, ref, changed, d.provider)
    altered_provider = FakeDesignerProvider(scenario="incomplete")
    with pytest.raises(ValueError, match="AUTHORIZATION_MISMATCH"):
        d.owner.execute(d.entry, ref, d.cap, altered_provider)
    capture = d.owner._context().capture(
        design_execution.decode(d.entry.request_bytes, design_execution.ResearchRequest, 65536)
    )
    capture["checkpoint"] = "0" * 64
    monkeypatch.setattr(DesignerContext, "capture", lambda *_args, **_kwargs: capture)
    with pytest.raises(ValueError, match="HANDOFF_CHECKPOINT_CHANGED"):
        execute(d, ref)
    assert d.provider.calls == altered_provider.calls == 0


@pytest.mark.parametrize(
    "scenario,state",
    [("incomplete", "NEEDS_REVIEW"), ("malicious", "BLOCKED"), ("timeout", "UNKNOWN")],
)
def test_nonprepared_results_never_promoted(design_data, scenario, state):
    d = design_data
    d.provider = FakeDesignerProvider(scenario=scenario)
    ref = authorize(d)
    result = execute(d, ref)
    assert result["state"] == state
    assert d.provider.calls == 1
    assert reopened(d).execute(d.entry, ref, d.cap, d.provider) == result
    assert d.provider.calls == 1


def test_contradictory_manifest_is_needs_review(design_data):
    d = design_data
    bad = deepcopy(d.proposal)
    bad["manifest"]["market_hypothesis"] += " altered"
    d.provider = FakeDesignerProvider(canonical(bad).encode())
    result = execute(d, authorize(d))
    assert result["state"] == "NEEDS_REVIEW"
    assert result["result"]["specification"]["status"] == "NEEDS_REVIEW"
    assert result["result"]["receipt"]["mapping"] is None


def test_repeated_authority_and_reopen_no_second_dispatch(design_data):
    d = design_data
    ref = authorize(d)
    result = execute(d, ref)
    again = reopened(d)
    assert again.execute(d.entry, ref, d.cap, d.provider) == result
    assert d.provider.calls == 1
    other_ref = authorize(d, reference="human_design_002")
    with pytest.raises(ValueError, match="DESIGN_EXECUTION_ALREADY_BOUND"):
        execute(d, other_ref)
    assert d.provider.calls == 1


def test_authorization_registration_is_idempotent_and_not_an_operational_permit(design_data):
    d = design_data
    binding = d.owner.prepare(d.entry, d.cap, d.provider)
    values = dict(
        actor="operator",
        authorization_ref="stable_human_review",
        authorization_sha=sha(b"Independent synthetic review"),
        expires_at_utc=(datetime.now(UTC) + timedelta(minutes=20)).strftime("%Y-%m-%dT%H:%M:%SZ"),
    )
    first = d.owner.authorize(binding, **values)
    assert reopened(d).authorize(binding, **values) == first
    with d.work.queue.connection() as conn:
        assert (
            conn.execute("SELECT 1 FROM agent_permissions WHERE reference=?", (first,)).fetchone()
            is None
        )
        events = [parse(row[0]) for row in conn.execute("SELECT payload FROM agent_events")]
    assert len([e for e in events if e.get("reference") == first]) == 1
    with pytest.raises(ValueError, match="OPERATIONAL_DISPATCH_AND_PERMITS_CLOSED"):
        d.owner.journal.approve(binding.request_id, "BACKTEST", binding.digest(), actor="operator")
    assert d.provider.calls == 0


def test_two_independent_consumers_admit_one_dispatch(design_data):
    d = design_data
    ref = authorize(d)
    consumers = [reopened(d), reopened(d)]
    providers = [FakeDesignerProvider(canonical(d.proposal).encode()) for _ in consumers]
    start = Barrier(2)

    def consume(index):
        start.wait(timeout=10)
        return consumers[index].execute(d.entry, ref, d.cap, providers[index])

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(consume, range(2)))
    assert sum(p.calls for p in providers) == 1
    assert any(o["state"] == "SPECIFICATION_PREPARED" for o in outcomes)
    assert all(o["state"] in {"UNKNOWN", "SPECIFICATION_PREPARED"} for o in outcomes)
    assert reopened(d).inspect(outcomes[0]["execution_id"])["state"] == "SPECIFICATION_PREPARED"


@pytest.mark.parametrize(
    "point,calls,prepared",
    [
        ("AFTER_ATTEMPT", 0, False),
        ("AFTER_INTENT", 0, False),
        ("AFTER_RESPONSE", 1, False),
        ("BEFORE_RESULT_COMMIT", 1, False),
        ("AFTER_RESULT_COMMIT", 1, True),
    ],
)
def test_interrupted_attempt_never_redispatched(design_data, monkeypatch, point, calls, prepared):
    d = design_data
    ref = authorize(d)

    def interrupt(where):
        if where == point:
            raise KeyboardInterrupt("synthetic interruption")

    monkeypatch.setattr(d.owner, "fault", interrupt)
    with pytest.raises(KeyboardInterrupt):
        execute(d, ref)
    assert d.provider.calls == calls
    recovered = reopened(d).execute(d.entry, ref, d.cap, d.provider)
    assert recovered["state"] == ("SPECIFICATION_PREPARED" if prepared else "UNKNOWN")
    assert d.provider.calls == calls
    if not prepared:
        assert recovered["result"] is None and recovered["reconciliation_required"] is True
