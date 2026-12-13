"""MVP-01 ordinary synthetic admission cases. B4's closed transport is reused."""

from datetime import UTC, datetime, timedelta

import pytest

from tests.coordinator.test_operational_responses import circuit as b4_circuit
from tests.coordinator.test_operational_responses import generation_ready
from trading_lab_agents.openai_researcher import OfflineResponsesTransport
from trading_lab_catalog.verification import parse, sha
from trading_lab_orchestration import design_intake
from trading_lab_orchestration.agent_budget import SimulationBudget
from trading_lab_orchestration.agent_coordinator import AgentCoordinator
from trading_lab_orchestration.agent_store import AgentJournal, SimulationWorkspace
from trading_lab_orchestration.operational_responses import ClosedGenerateTransport
from trading_lab_orchestration.operational_workspace import OperationalWorkspace


@pytest.fixture
def circuit(setup, tmp_path, monkeypatch):
    return b4_circuit.__wrapped__(setup, tmp_path, monkeypatch)


@pytest.fixture
def prepared(circuit, setup):
    runner, _, work, body, bound, request, capture = generation_ready(circuit)
    _, response = OfflineResponsesTransport().post(body, timeout_seconds=30)
    result = runner.generate(
        "generate",
        body,
        ClosedGenerateTransport(response),
        bound=bound,
        request=request,
        capture=capture,
    )
    assert result["status"] == "SCIENTIFIC_PASS"
    args = (
        request.request_id,
        "generate",
        result["hypothesis"].candidates[0].hypothesis_id,
        # GENERATE reuses records for economic evidence; recover the admitted original bytes.
        bytes.fromhex(circuit[0].host.journal.request(request.request_id)["request_hex"]),
        parse(body)["input"].encode(),
        setup["cap"],
    )
    journal = AgentJournal(work)
    return AgentCoordinator.design_intake(journal), args, work, result


def review(intake, args, **changes):
    values = dict(
        actor="human_operator",
        authorization_ref="manual_design_review_001",
        authorization_sha=sha(b"Synthetic human admission record, no execution authority"),
        expires_at_utc=(datetime.now(UTC) + timedelta(minutes=10)).strftime("%Y-%m-%dT%H:%M:%SZ"),
    )
    values.update(changes)
    return intake.record_review(intake.binding(*args), **values)


def rows(store):
    with store.connection() as conn:
        tables = [
            r[0]
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")
        ]
        return {
            name: [tuple(r) for r in conn.execute(f'SELECT * FROM "{name}"')] for name in tables
        }


def events(work, kind):
    with work.queue.connection() as conn:
        return [
            parse(r[0])
            for r in conn.execute("SELECT payload FROM agent_events")
            if parse(r[0]).get("kind") == kind
        ]


def test_valid_admission_is_inert_and_preserves_original_authorities(prepared, setup):
    intake, args, work, result = prepared
    before_ledger = rows(work.ledger)
    before_queue = rows(work.queue)
    simulation_before = rows(setup["work"].queue), rows(setup["work"].ledger)
    ref = review(intake, args)
    handoff = intake.handoff(*args, decision_ref=ref)
    assert parse(handoff.hypothesis_bytes) == result["hypothesis"].model_dump(mode="json")
    assert handoff.request_bytes == args[3] and handoff.context_bytes == args[4]
    assert handoff.binding.response_sha == result["response_sha"]
    assert handoff.binding.capabilities_sha == setup["cap"].fingerprint
    assert handoff.binding.workspace_sha == work.identity
    saved = events(work, design_intake.REVIEW)
    assert len(saved) == 1 and saved[0]["decision"]["actor"] == "human_operator"
    assert saved[0]["decision"]["scope"] == "DESIGN_INPUT_ONLY_NO_DISPATCH"
    assert events(work, design_intake.HANDOFF)[0]["state"] == "INPUT_ADMITTED_NO_DISPATCH"
    assert rows(work.ledger) == before_ledger
    after_queue = rows(work.queue)
    assert {k: v for k, v in after_queue.items() if k != "agent_events"} == {
        k: v for k, v in before_queue.items() if k != "agent_events"
    }
    assert (rows(setup["work"].queue), rows(setup["work"].ledger)) == simulation_before
    assert not (work.root / "simulation.json").exists()


@pytest.mark.parametrize("ref", [None, "nonexistent_review", "generate"])
def test_absent_decision_keeps_default_barrier(prepared, ref):
    intake, args, work, _ = prepared
    before = rows(work.queue)
    with pytest.raises(ValueError, match="BIPHASIC_RESEARCH_REVIEW_ONLY"):
        intake.handoff(*args, decision_ref=ref)
    assert rows(work.queue) == before


def test_expired_decision_cannot_deliver_even_after_prior_handoff(prepared, monkeypatch):
    intake, args, work, _ = prepared
    ref = review(intake, args)
    intake.handoff(*args, decision_ref=ref)

    class Later(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime.now(UTC) + timedelta(hours=1)

    monkeypatch.setattr(design_intake, "datetime", Later)
    with pytest.raises(ValueError, match="DESIGN_ADMISSION_NOT_CURRENT"):
        intake.handoff(*args, decision_ref=ref)
    assert len(events(work, design_intake.HANDOFF)) == 1


@pytest.mark.parametrize("field", ["candidate_id", "response_sha", "context_sha", "permit_sha"])
def test_incompatible_human_decision_never_transitions(prepared, field):
    intake, args, work, _ = prepared
    binding = intake.binding(*args)
    wrong = binding.model_copy(
        update={field: "other_candidate" if field == "candidate_id" else "0" * 64}
    )
    ref = intake.record_review(
        wrong,
        actor="human_operator",
        authorization_ref="wrong_review",
        authorization_sha=sha(b"Synthetic incompatible human decision"),
        expires_at_utc=(datetime.now(UTC) + timedelta(minutes=10)).strftime("%Y-%m-%dT%H:%M:%SZ"),
    )
    with pytest.raises(ValueError, match="DESIGN_ADMISSION_BINDING_MISMATCH"):
        intake.handoff(*args, decision_ref=ref)
    assert events(work, design_intake.HANDOFF) == []


@pytest.mark.parametrize("index", [3, 4])
def test_different_request_or_context_bytes_rejected(prepared, index):
    intake, args, work, _ = prepared
    ref = review(intake, args)
    changed = list(args)
    changed[index] += b" "
    with pytest.raises(ValueError, match="DESIGN_AUTHORIZED_CONTEXT_MISMATCH"):
        intake.handoff(*changed, decision_ref=ref)
    assert events(work, design_intake.HANDOFF) == []


def test_repetition_and_reopen_recover_exactly_one_transition(prepared):
    intake, args, work, _ = prepared
    expires = (datetime.now(UTC) + timedelta(minutes=10)).strftime("%Y-%m-%dT%H:%M:%SZ")
    ref = review(intake, args, expires_at_utc=expires)
    original = intake.handoff(*args, decision_ref=ref)
    reopened = AgentCoordinator.design_intake(
        AgentJournal(OperationalWorkspace(work.authorized_root, work.root))
    )
    assert review(reopened, args, expires_at_utc=expires) == ref
    assert reopened.handoff(*args, decision_ref=ref) == original
    assert len(events(work, design_intake.HANDOFF)) == 1
    assert len(events(work, design_intake.REVIEW)) == 1
    other_ref = review(reopened, args, authorization_ref="another_review")
    with pytest.raises(ValueError, match="DESIGN_HANDOFF_ALREADY_BOUND"):
        reopened.handoff(*args, decision_ref=other_ref)


def test_review_does_not_authorize_simulation_or_operational_dispatch(prepared, setup):
    intake, args, work, _ = prepared
    ref = review(intake, args)
    intake.handoff(*args, decision_ref=ref)
    with pytest.raises(TypeError, match="SIMULATION_WORKSPACE_REQUIRED"):
        SimulationBudget(work)
    with pytest.raises(ValueError, match="OPERATIONAL_DISPATCH_AND_PERMITS_CLOSED"):
        intake.journal.approve(args[0], "DESIGN", "0" * 64, actor="human_operator")
    with pytest.raises(TypeError, match="DESIGN_INTAKE_OPERATIONAL_JOURNAL_REQUIRED"):
        AgentCoordinator.design_intake(setup["controller"].journal)
    with setup["work"].queue.connection() as conn:
        with pytest.raises(ValueError, match="EXTERNAL_REVIEW_REQUIRED"):
            setup["controller"].journal.permission(conn, ref, args[0], "DESIGN", "0" * 64)
    with pytest.raises(FileNotFoundError):
        SimulationWorkspace(work.root)


def test_review_authorization_conflict_does_not_replace_first_decision(prepared):
    intake, args, work, _ = prepared
    review(intake, args)
    with pytest.raises(ValueError, match="DESIGN_ADMISSION_DECISION_CONFLICT"):
        review(intake, args, authorization_sha="1" * 64)
    assert len(events(work, design_intake.REVIEW)) == 1
