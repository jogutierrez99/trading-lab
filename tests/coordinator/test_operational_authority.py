"""B4-B phase authority on disposable SQLite; dispatch remains absent."""

import sqlite3
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from multiprocessing import get_context
from threading import Barrier

import pytest

from tests.coordinator.test_real_admission import Fixture, approve_doc, wire
from trading_lab_catalog.verification import sha
from trading_lab_orchestration.agent_store import AgentJournal
from trading_lab_orchestration.audit_model import Budget
from trading_lab_orchestration.operational_workspace import OperationalWorkspace
from trading_lab_orchestration.real_cost import calculate
from trading_lab_orchestration.real_permits import CountProof, GenerateOncePermit, RealCostBound
from trading_lab_orchestration.store import Store


def _reserve_after_unknown(authorized_root, root, barrier, outcomes, ordinary):
    workspace = OperationalWorkspace(authorized_root, root)
    barrier.wait()
    try:
        ledger = Store(workspace.ledger.path) if ordinary else workspace.ledger
        Budget(ledger).reserve("OTHER", "new-after-unknown", 1)
        outcomes.put("RESERVED")
    except ValueError as error:
        outcomes.put(str(error).split(":", 1)[0])


@pytest.fixture
def prepared(setup, tmp_path):
    fixture = Fixture(setup, tmp_path)
    fixture.operational_body = fixture.records["body"]
    workspace = OperationalWorkspace.create(
        tmp_path,
        tmp_path / "operational",
        project_id="project",
        process_id="test-process",
        synthetic_test_only=True,
    )
    journal = AgentJournal(workspace)
    journal.admit(fixture.req, fixture.slot.origin_key, {"synthetic": True})
    raw = wire({"object": "response.input_tokens", "input_tokens": 4000})

    def host_verifier(document, phase):
        evidence = raw if phase == "COUNT_PROOF" else b"offline-host-review"
        if phase == "COST_BOUND":
            return {
                "source": "SYNTHETIC_TEST",
                "operator": fixture.count.operator_approval.actor_id,
                "permit_sha": document.digest(),
                "evidence_sha": document.economic_evidence["tariff_profile_ref"].sha256,
                "workspace_id": workspace.environment_id,
            }
        if phase == "COUNT_ZERO_COST":
            evidence_sha = document.zero_cost_evidence.sha256
        elif phase == "COUNT_PROOF":
            evidence_sha = sha(evidence)
        else:
            evidence_sha = document.operator_approval.authorization_record_sha256
        return {
            "source": "SYNTHETIC_TEST",
            "operator": fixture.count.operator_approval.actor_id,
            "permit_sha": document.digest(),
            "evidence_sha": evidence_sha,
            "workspace_id": workspace.environment_id,
        }

    authority = journal.operational_authority(host_verifier=host_verifier)
    return fixture, workspace, journal, authority, raw, host_verifier


def count_ready(prepared):
    fixture, workspace, _, authority, raw, _ = prepared
    assert authority.approve_count(fixture.count) == fixture.count.permit_id
    authority.count_intent(fixture.count.permit_id)
    gen, bound = fixture.prepare_generation()
    with fixture.work.queue.connection() as conn:
        _, payload = fixture.host.read_event(conn, fixture.slot, "COUNT_VALID")
    with workspace.queue.connection() as conn:
        intent = conn.execute(
            "SELECT event_id,payload_sha FROM operational_phase_events "
            "WHERE permit_id='count' AND kind='COUNT_INTENT'"
        ).fetchone()
    proof_data = payload["proof"]
    proof_data["count_intent_event_id"] = intent["event_id"]
    proof_data["count_intent_sha256"] = intent["payload_sha"]
    proof_data["validated_by_host_record_ref"] = f"intent_{intent['event_id']}"
    proof = CountProof.model_validate(proof_data)
    assert authority.record_count_proof("count", proof, raw) == proof.digest()
    with workspace.queue.connection() as conn:
        result = conn.execute(
            "SELECT event_id FROM operational_phase_events "
            "WHERE permit_id='count' AND kind='COUNT_PROOF'"
        ).fetchone()
    new_bound_data = bound.model_dump()
    new_bound_data["count_proof_sha256"] = proof.digest()
    new_bound = RealCostBound.model_validate(new_bound_data)
    data = gen.model_dump(exclude={"operator_approval"})
    data["count_parent"]["count_intent_event_id"] = intent["event_id"]
    data["count_parent"]["count_result_event_id"] = result["event_id"]
    data["count_parent"]["count_proof_ref"] = f"proof_{result['event_id']}"
    data["count_parent"]["count_proof_sha256"] = proof.digest()
    data["economic"]["exact_costbound_ref"] = new_bound.digest()
    data["economic"]["exact_costbound_sha256"] = new_bound.digest()
    new_gen = approve_doc(data, GenerateOncePermit)
    return new_gen, new_bound


def test_count_consumption_and_reopen(prepared):
    fixture, workspace, _, authority, _, host_verifier = prepared
    authority.approve_count(fixture.count)
    authority.count_intent("count")
    with pytest.raises(ValueError, match="COUNT_ALREADY_ATTEMPTED_NO_RETRY"):
        authority.count_intent("count")
    reopened = OperationalWorkspace(workspace.authorized_root, workspace.root)
    with pytest.raises(ValueError, match="COUNT_ALREADY_ATTEMPTED_NO_RETRY"):
        AgentJournal(reopened).operational_authority(host_verifier=host_verifier).count_intent(
            "count"
        )


def test_uncertain_count_reopens_without_new_proof_or_attempt(prepared):
    fixture, workspace, _, authority, _, host_verifier = prepared
    authority.approve_count(fixture.count)
    authority.count_intent("count")
    authority.mark_count_unknown("count")
    authority.mark_count_unknown("count")
    reopened = OperationalWorkspace(workspace.authorized_root, workspace.root)
    recovered = AgentJournal(reopened).operational_authority(host_verifier=host_verifier)
    with pytest.raises(ValueError, match="COUNT_ALREADY_ATTEMPTED_NO_RETRY"):
        recovered.count_intent("count")
    with reopened.queue.connection() as conn:
        assert (
            conn.execute(
                "SELECT COUNT(*) FROM operational_phase_events "
                "WHERE permit_id='count' AND kind='COUNT_UNKNOWN'"
            ).fetchone()[0]
            == 1
        )
        assert (
            conn.execute(
                "SELECT COUNT(*) FROM operational_phase_events "
                "WHERE permit_id='count' AND kind='COUNT_PROOF'"
            ).fetchone()[0]
            == 0
        )


def test_generation_reservation_unknown_and_replay(prepared):
    _, workspace, _, authority, _, host_verifier = prepared
    gen, bound = count_ready(prepared)
    assert authority.approve_generate(gen, bound) == "generate"
    Budget(workspace.ledger).open_month(0, "synthetic opening fixture")
    call_id = authority.reserve_generate(
        "generate", bound, body=prepared[0].operational_body, fault=None
    )
    assert (
        authority.reserve_generate("generate", bound, body=prepared[0].operational_body) == call_id
    )
    authority.generate_intent("generate")
    with pytest.raises(ValueError, match="LEDGER_BINDING_REQUIRED_OR_CONSUMED"):
        authority.generate_intent("generate")
    authority.mark_unknown("generate")
    reopened = OperationalWorkspace(workspace.authorized_root, workspace.root)
    with reopened.ledger.connection() as conn:
        row = conn.execute("SELECT * FROM api_calls WHERE call_id=?", (call_id,)).fetchone()
        assert (row["status"], row["reserved_cents"], row["actual_cents"]) == ("UNKNOWN", 5, None)
        assert conn.execute("SELECT COUNT(*) FROM api_calls").fetchone()[0] == 1
    with pytest.raises(ValueError, match="LEDGER_BINDING_REQUIRED_OR_CONSUMED"):
        AgentJournal(reopened).operational_authority(host_verifier=host_verifier).generate_intent(
            "generate"
        )


def test_unknown_operational_charge_cannot_be_deleted(prepared):
    _, workspace, _, authority, _, _ = prepared
    gen, bound = count_ready(prepared)
    authority.approve_generate(gen, bound)
    Budget(workspace.ledger).open_month(0, "synthetic opening fixture")
    authority.reserve_generate("generate", bound, body=prepared[0].operational_body)
    authority.generate_intent("generate")
    authority.mark_unknown("generate")
    with pytest.raises(sqlite3.DatabaseError, match="IMMUTABLE_OPERATIONAL_OBLIGATION"):
        with workspace.ledger.transaction() as conn:
            conn.execute("DELETE FROM api_calls WHERE status='UNKNOWN'")
    reopened = OperationalWorkspace(workspace.authorized_root, workspace.root)
    with reopened.ledger.connection() as conn:
        assert conn.execute("SELECT status FROM api_calls").fetchone()[0] == "UNKNOWN"
    with pytest.raises(ValueError, match="UNKNOWN_API_SPEND"):
        Budget(reopened.ledger).reserve("OTHER", "another-call", 1)


@pytest.mark.parametrize(
    "attack",
    [
        "DELETE",
        "UPDATE",
        "UPDATE_OR_REPLACE",
        "INSERT_OR_REPLACE",
        "UPSERT",
        "LEGACY_TO_OPERATIONAL",
    ],
)
def test_ordinary_store_conflicts_cannot_replace_unknown(prepared, attack):
    fixture, workspace, _, authority, _, _ = prepared
    gen, bound = count_ready(prepared)
    authority.approve_generate(gen, bound)
    budget = Budget(workspace.ledger)
    budget.open_month(0, "synthetic opening fixture")
    legacy_id = budget.reserve("OTHER", "legacy-before-operational", 1)
    budget.settle(legacy_id, 0, "synthetic independent fixture invoice")
    operational_id = authority.reserve_generate("generate", bound, body=fixture.operational_body)
    authority.generate_intent("generate")
    authority.mark_unknown("generate")
    statement, args = {
        "DELETE": ("DELETE FROM api_calls WHERE call_id=?", (operational_id,)),
        "UPDATE": (
            "UPDATE api_calls SET operational_quote=NULL WHERE call_id=?",
            (operational_id,),
        ),
        "UPDATE_OR_REPLACE": (
            "UPDATE OR REPLACE api_calls SET call_id=? WHERE call_id=?",
            (operational_id, legacy_id),
        ),
        "INSERT_OR_REPLACE": (
            "INSERT OR REPLACE INTO api_calls SELECT * FROM api_calls WHERE call_id=?",
            (operational_id,),
        ),
        "UPSERT": (
            "INSERT INTO api_calls SELECT * FROM api_calls WHERE call_id=? "
            "ON CONFLICT(call_id) DO UPDATE SET status='SETTLED'",
            (operational_id,),
        ),
        "LEGACY_TO_OPERATIONAL": (
            "UPDATE OR REPLACE api_calls SET call_id=?,operational_quote="
            "(SELECT operational_quote FROM api_calls WHERE call_id=?) WHERE call_id=?",
            (operational_id, operational_id, legacy_id),
        ),
    }[attack]
    ordinary = Store(workspace.ledger.path)
    with pytest.raises(sqlite3.DatabaseError, match="IMMUTABLE_OPERATIONAL|OPERATIONAL_"):
        with ordinary.transaction() as conn:
            conn.execute(statement, args)
    reopened = OperationalWorkspace(workspace.authorized_root, workspace.root)
    with reopened.ledger.connection() as conn:
        row = conn.execute(
            "SELECT status,actual_cents FROM api_calls WHERE call_id=?", (operational_id,)
        ).fetchone()
        assert tuple(row) == ("UNKNOWN", None)
        assert conn.execute("SELECT COUNT(*) FROM operational_obligations").fetchone()[0] == 1
    with pytest.raises(ValueError, match="UNKNOWN_API_SPEND"):
        Budget(ordinary).reserve("OTHER", "after-failed-replace", 1)


@pytest.mark.parametrize("ordinary", [False, True])
def test_two_processes_cannot_reserve_after_unknown(prepared, ordinary):
    _, workspace, _, authority, _, _ = prepared
    gen, bound = count_ready(prepared)
    authority.approve_generate(gen, bound)
    Budget(workspace.ledger).open_month(0, "synthetic opening fixture")
    authority.reserve_generate("generate", bound, body=prepared[0].operational_body)
    authority.generate_intent("generate")
    authority.mark_unknown("generate")
    context = get_context("spawn")
    barrier = context.Barrier(2)
    outcomes = context.Queue()
    children = [
        context.Process(
            target=_reserve_after_unknown,
            args=(workspace.authorized_root, workspace.root, barrier, outcomes, ordinary),
        )
        for _ in range(2)
    ]
    for child in children:
        child.start()
    for child in children:
        child.join(20)
        assert child.exitcode == 0
    assert [outcomes.get(timeout=2) for _ in children] == ["UNKNOWN_API_SPEND"] * 2
    with workspace.ledger.connection() as conn:
        assert conn.execute("SELECT COUNT(*) FROM api_calls").fetchone()[0] == 1


@pytest.mark.parametrize("tamper", ["delete", "replace_call_id"])
def test_missing_operational_obligation_blocks_reopen_and_legacy_writer(prepared, tamper):
    _, workspace, _, authority, _, _ = prepared
    gen, bound = count_ready(prepared)
    authority.approve_generate(gen, bound)
    Budget(workspace.ledger).open_month(0, "synthetic opening fixture")
    authority.reserve_generate("generate", bound, body=prepared[0].operational_body)
    # Deliberate direct SQLite tampering is confined to this disposable fixture.
    with sqlite3.connect(workspace.ledger.path) as conn:
        trigger = (
            "operational_obligation_no_delete"
            if tamper == "delete"
            else "operational_quote_immutable"
        )
        ddl = conn.execute("SELECT sql FROM sqlite_master WHERE name=?", (trigger,)).fetchone()[0]
        conn.execute(f"DROP TRIGGER {trigger}")
        if tamper == "delete":
            conn.execute("DELETE FROM api_calls")
        else:
            conn.execute("UPDATE api_calls SET call_id='call_substituted'")
        conn.execute(ddl)
    with pytest.raises(
        ValueError, match="OPERATIONAL_LEDGER_JOURNAL_DIVERGENCE|INVALID_SIMULATION_RELATIONS"
    ):
        OperationalWorkspace(workspace.authorized_root, workspace.root)
    with pytest.raises(ValueError, match="OPERATIONAL_LEDGER_JOURNAL_DIVERGENCE"):
        Budget(workspace.ledger).reserve("OTHER", "after-missing-obligation", 1)
    with pytest.raises(ValueError, match="invalid foreign keys"):
        Budget(Store(workspace.ledger.path)).reserve("OTHER", "ordinary-after-missing", 1)
    with sqlite3.connect(workspace.ledger.path) as conn:
        with pytest.raises(
            sqlite3.DatabaseError,
            match="OPERATIONAL_OBLIGATION_DIVERGENCE|OPERATIONAL_BUDGET_GUARD",
        ):
            conn.execute(
                "INSERT INTO api_calls(call_id,month,provider,purpose,reserved_cents,"
                "status,created_at_utc) VALUES(?,?,?,?,?,'RESERVED',?)",
                ("call_after_missing", Budget.month(), "OTHER", "after-missing", 1, "fixture"),
            )


def test_future_count_approval_and_consumption_are_rejected(prepared, monkeypatch):
    fixture, workspace, _, authority, _, _ = prepared
    data = fixture.count.model_dump(exclude={"operator_approval"})
    now = datetime.now(UTC)
    future = (now + timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
    data["validity"]["issued_at_utc"] = future
    data["validity"]["expires_at_utc"] = (now + timedelta(minutes=15)).strftime(
        "%Y-%m-%dT%H:%M:%SZ"
    )
    data["consent"]["consent_evidence_ref"]["expires_at_utc"] = (
        now + timedelta(minutes=20)
    ).strftime("%Y-%m-%dT%H:%M:%SZ")
    data["zero_cost_evidence"]["expires_at_utc"] = (now + timedelta(minutes=20)).strftime(
        "%Y-%m-%dT%H:%M:%SZ"
    )
    approval = fixture.count.operator_approval.model_dump()
    approval["authorized_at_utc"] = future
    approval["approved_permit_sha256"] = sha(wire(data))
    future_permit = type(fixture.count).model_validate(dict(data, operator_approval=approval))
    with pytest.raises(ValueError, match="OPERATIONAL_PERMIT_NOT_CURRENT"):
        authority.approve_count(future_permit)
    approval_only = fixture.count.operator_approval.model_dump()
    approval_only["authorized_at_utc"] = future
    approval_only["approved_permit_sha256"] = sha(
        wire(fixture.count.model_dump(exclude={"operator_approval"}))
    )
    future_approval = type(fixture.count).model_validate(
        dict(
            fixture.count.model_dump(exclude={"operator_approval"}), operator_approval=approval_only
        )
    )
    with pytest.raises(ValueError, match="OPERATIONAL_PERMIT_NOT_CURRENT"):
        authority.approve_count(future_approval)
    with workspace.queue.connection() as conn:
        assert conn.execute("SELECT COUNT(*) FROM agent_permissions").fetchone()[0] == 0

    authority.approve_count(fixture.count)
    import trading_lab_orchestration.operational_authority as authority_module

    class EarlierClock:
        fromisoformat = staticmethod(datetime.fromisoformat)
        current = None

        @staticmethod
        def now(_zone):
            return EarlierClock.current

    monkeypatch.setattr(authority_module, "datetime", EarlierClock)
    for simulated in (
        now - timedelta(minutes=5),
        datetime.fromisoformat(fixture.count.validity.expires_at_utc.replace("Z", "+00:00")),
    ):
        EarlierClock.current = simulated
        with pytest.raises(ValueError, match="OPERATIONAL_PERMIT_NOT_CURRENT"):
            authority.count_intent("count")
    with workspace.queue.connection() as conn:
        assert (
            conn.execute(
                "SELECT COUNT(*) FROM operational_phase_events WHERE kind='COUNT_INTENT'"
            ).fetchone()[0]
            == 0
        )


def test_generate_limit_and_frozen_body_match_before_reservation(prepared):
    _, workspace, _, authority, _, _ = prepared
    gen, bound = count_ready(prepared)
    data = gen.model_dump(exclude={"operator_approval"})
    data["limits"]["max_output_tokens"] = 128
    narrowed = approve_doc(data, type(gen))
    with pytest.raises(ValueError, match="GENERATE_CHAIN_MISMATCH"):
        authority.approve_generate(narrowed, bound)
    authority.approve_generate(gen, bound)
    Budget(workspace.ledger).open_month(0, "synthetic opening fixture")
    changed = prepared[0].operational_body + b" "
    with pytest.raises(ValueError, match="FROZEN_GENERATE_BODY_CHANGED"):
        authority.reserve_generate("generate", bound, body=changed)
    with workspace.ledger.connection() as conn:
        assert conn.execute("SELECT COUNT(*) FROM api_calls").fetchone()[0] == 0


def test_body_limit_mismatch_blocks_even_with_matching_permit_and_bound(prepared):
    _, workspace, _, authority, _, _ = prepared
    gen, bound = count_ready(prepared)
    bound_data = bound.model_dump()
    bound_data["inputs"]["N_out"] = 128
    bound_data["calculation"] = calculate(bound_data["inputs"])
    narrowed_bound = RealCostBound.model_validate(bound_data)
    data = gen.model_dump(exclude={"operator_approval"})
    data["limits"]["max_output_tokens"] = 128
    data["economic"]["exact_costbound_ref"] = narrowed_bound.digest()
    data["economic"]["exact_costbound_sha256"] = narrowed_bound.digest()
    data["economic"]["required_reserved_cents"] = narrowed_bound.calculation["R_cents"]
    narrowed = approve_doc(data, type(gen))
    authority.approve_generate(narrowed, narrowed_bound)
    Budget(workspace.ledger).open_month(0, "synthetic opening fixture")
    with pytest.raises(ValueError, match="FROZEN_GENERATE_LIMIT_MISMATCH"):
        authority.reserve_generate("generate", narrowed_bound, body=prepared[0].operational_body)
    with workspace.ledger.connection() as conn:
        assert conn.execute("SELECT COUNT(*) FROM api_calls").fetchone()[0] == 0


def test_count_rejects_untrusted_host(prepared):
    fixture, _, journal, _, _, _ = prepared
    untrusted = journal.operational_authority(host_verifier=lambda *_: None)
    with pytest.raises(ValueError, match="HOST_APPROVAL_REQUIRED"):
        untrusted.approve_count(fixture.count)


def test_count_requires_separate_zero_cost_attestation(prepared):
    fixture, workspace, journal, _, _, verifier = prepared

    def missing_zero_cost(document, phase):
        return None if phase == "COUNT_ZERO_COST" else verifier(document, phase)

    with pytest.raises(ValueError, match="HOST_COUNT_ZERO_COST_ATTESTATION_REQUIRED"):
        journal.operational_authority(host_verifier=missing_zero_cost).approve_count(fixture.count)
    with workspace.queue.connection() as conn:
        assert conn.execute("SELECT COUNT(*) FROM agent_permissions").fetchone()[0] == 0


def test_synthetic_fixture_cannot_authorize_normal_workspace(prepared, tmp_path):
    fixture, _, _, _, _, verifier = prepared
    normal = OperationalWorkspace.create(
        tmp_path, tmp_path / "normal", project_id="project", process_id="normal-process"
    )
    journal = AgentJournal(normal)
    journal.admit(fixture.req, fixture.slot.origin_key, {"synthetic": True})
    with pytest.raises(ValueError, match="HOST_APPROVAL_REQUIRED"):
        journal.operational_authority(host_verifier=verifier).approve_count(fixture.count)

    def local_fixture_verifier(document, phase):
        return dict(verifier(document, phase), workspace_id=normal.environment_id)

    with pytest.raises(ValueError, match="OPERATIONAL_EVIDENCE_MODE_MISMATCH"):
        journal.operational_authority(host_verifier=local_fixture_verifier).approve_count(
            fixture.count
        )


def test_count_rejects_other_project_and_duplicate(prepared):
    fixture, _, _, authority, _, _ = prepared
    data = fixture.count.model_dump(exclude={"operator_approval"})
    data["service"]["project_id"] = "other-project"
    changed = approve_doc(data, type(fixture.count))
    with pytest.raises(ValueError, match="OPERATIONAL_PROJECT_MISMATCH"):
        authority.approve_count(changed)
    authority.approve_count(fixture.count)
    with pytest.raises(sqlite3.IntegrityError):
        authority.approve_count(fixture.count)


def test_count_intent_concurrent_consumption_once(prepared):
    fixture, workspace, _, authority, _, _ = prepared
    authority.approve_count(fixture.count)
    barrier = Barrier(2)

    def attempt(_):
        barrier.wait()
        try:
            authority.count_intent("count")
            return "INTENT"
        except ValueError as error:
            return str(error)

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(attempt, range(2))) == ["COUNT_ALREADY_ATTEMPTED_NO_RETRY", "INTENT"]
    with workspace.queue.connection() as conn:
        assert (
            conn.execute(
                "SELECT COUNT(*) FROM operational_phase_events WHERE kind='COUNT_INTENT'"
            ).fetchone()[0]
            == 1
        )


def test_reservation_recovery_after_ledger_commit(prepared):
    _, workspace, _, authority, _, _ = prepared
    gen, bound = count_ready(prepared)
    authority.approve_generate(gen, bound)
    Budget(workspace.ledger).open_month(0, "synthetic opening fixture")
    with pytest.raises(RuntimeError, match="INJECTED_AFTER_LEDGER"):
        authority.reserve_generate(
            "generate", bound, body=prepared[0].operational_body, fault="after_ledger"
        )
    with workspace.ledger.connection() as conn:
        assert conn.execute("SELECT COUNT(*) FROM api_calls").fetchone()[0] == 1
    call_id = authority.reserve_generate("generate", bound, body=prepared[0].operational_body)
    with workspace.ledger.connection() as conn:
        assert conn.execute("SELECT COUNT(*) FROM api_calls").fetchone()[0] == 1
        assert conn.execute("SELECT call_id FROM api_calls").fetchone()[0] == call_id


def test_generation_requires_count(prepared):
    fixture, _, _, authority, _, _ = prepared
    gen, bound = fixture.prepare_generation()
    with pytest.raises(ValueError, match="OPERATIONAL_PERMISSION_REQUIRED"):
        authority.approve_generate(gen, bound)


def test_generation_requires_separate_host_approval(prepared):
    _, workspace, journal, authority, _, _ = prepared
    gen, bound = count_ready(prepared)
    untrusted = journal.operational_authority(host_verifier=lambda *_: None)
    with pytest.raises(ValueError, match="HOST_ECONOMIC_ATTESTATION_REQUIRED"):
        untrusted.approve_generate(gen, bound)
    with workspace.queue.connection() as conn:
        assert (
            conn.execute(
                "SELECT COUNT(*) FROM agent_permissions WHERE permit_kind='GENERATE_ONCE'"
            ).fetchone()[0]
            == 0
        )


def test_insufficient_budget_blocks_before_reservation(prepared):
    _, workspace, _, authority, _, _ = prepared
    gen, bound = count_ready(prepared)
    authority.approve_generate(gen, bound)
    Budget(workspace.ledger).open_month(1596, "synthetic opening fixture")
    with pytest.raises(ValueError, match="INSUFFICIENT_ORDINARY_BUDGET"):
        authority.reserve_generate("generate", bound, body=prepared[0].operational_body)
    with workspace.ledger.connection() as conn:
        assert conn.execute("SELECT COUNT(*) FROM api_calls").fetchone()[0] == 0


def test_unknown_recovery_after_journal_cut(prepared):
    _, workspace, _, authority, _, _ = prepared
    gen, bound = count_ready(prepared)
    authority.approve_generate(gen, bound)
    Budget(workspace.ledger).open_month(0, "synthetic opening fixture")
    call_id = authority.reserve_generate("generate", bound, body=prepared[0].operational_body)
    authority.generate_intent("generate")
    with pytest.raises(RuntimeError, match="INJECTED_AFTER_UNKNOWN_EVENT"):
        authority.mark_unknown("generate", fault="after_journal")
    authority.mark_unknown("generate")
    with workspace.ledger.connection() as conn:
        row = conn.execute(
            "SELECT status,actual_cents FROM api_calls WHERE call_id=?", (call_id,)
        ).fetchone()
        assert tuple(row) == ("UNKNOWN", None)
    with pytest.raises(ValueError, match="LEDGER_BINDING_REQUIRED_OR_CONSUMED"):
        authority.generate_intent("generate")


def test_result_reference_recovers_without_settlement_or_dispatch(prepared):
    _, workspace, _, authority, _, host_verifier = prepared
    gen, bound = count_ready(prepared)
    authority.approve_generate(gen, bound)
    Budget(workspace.ledger).open_month(0, "synthetic opening fixture")
    call_id = authority.reserve_generate("generate", bound, body=prepared[0].operational_body)
    authority.generate_intent("generate")
    response_sha = sha(b"safe offline response fixture")
    with pytest.raises(RuntimeError, match="INJECTED_AFTER_RESULT_EVENT"):
        authority.record_result_reference("generate", response_sha, fault="after_journal")
    reopened = OperationalWorkspace(workspace.authorized_root, workspace.root)
    recovered = AgentJournal(reopened).operational_authority(host_verifier=host_verifier)
    with pytest.raises(RuntimeError, match="INJECTED_AFTER_FINANCIAL_UNKNOWN"):
        recovered.record_result_reference("generate", response_sha, fault="after_ledger")
    recovered.record_result_reference("generate", response_sha)
    recovered.record_result_reference("generate", response_sha)
    with pytest.raises(ValueError, match="GENERATE_RESULT_IDENTITY_CONFLICT"):
        recovered.record_result_reference("generate", sha(b"different response"))
    with pytest.raises(ValueError, match="GENERATE_RESULT_ALREADY_RECORDED"):
        recovered.mark_unknown("generate")
    with reopened.queue.connection() as conn:
        rows = conn.execute(
            "SELECT kind,COUNT(*) FROM operational_phase_events "
            "WHERE permit_id='generate' GROUP BY kind HAVING kind IN "
            "('GENERATE_RESULT','WAITING_BILLING') ORDER BY kind"
        ).fetchall()
        assert [tuple(row) for row in rows] == [
            ("GENERATE_RESULT", 1),
            ("WAITING_BILLING", 1),
        ]
    with reopened.ledger.connection() as conn:
        row = conn.execute(
            "SELECT status,reserved_cents,actual_cents FROM api_calls WHERE call_id=?",
            (call_id,),
        ).fetchone()
        assert tuple(row) == ("UNKNOWN", 5, None)
        assert conn.execute("SELECT COUNT(*) FROM api_calls").fetchone()[0] == 1


def test_direct_legacy_writer_cannot_bypass_margin(prepared):
    _, workspace, _, _, _, _ = prepared
    Budget(workspace.ledger).open_month(0, "synthetic opening fixture")
    with pytest.raises(sqlite3.IntegrityError, match="OPERATIONAL_BUDGET_GUARD"):
        with workspace.ledger.transaction() as conn:
            conn.execute(
                "INSERT INTO api_calls(call_id,month,provider,purpose,reserved_cents,"
                "status,created_at_utc) VALUES(?,?,?,?,?,'RESERVED',?)",
                ("call_direct", Budget.month(), "OTHER", "direct", 1601, "2026-12-08T00:00:00Z"),
            )


def test_real_preparation_rejects_unfrozen_body_reference(prepared, tmp_path):
    fixture, _, _, _, _, _ = prepared
    normal = OperationalWorkspace.create(
        tmp_path, tmp_path / "normal", project_id="project", process_id="normal-process"
    )
    journal = AgentJournal(normal)
    journal.admit_operational_request(
        fixture.req,
        fixture.slot.origin_key,
        body_sha="0" * 64,
        context_sha=fixture.count.scientific.context_ref.sha256,
    )

    def verified_host(document, phase):
        return {
            "source": "HOST_REVIEWED_REAL",
            "operator": fixture.count.operator_approval.actor_id,
            "permit_sha": document.digest(),
            "evidence_sha": (
                document.zero_cost_evidence.sha256
                if phase == "COUNT_ZERO_COST"
                else document.operator_approval.authorization_record_sha256
            ),
            "workspace_id": normal.environment_id,
        }

    with pytest.raises(ValueError, match="FROZEN_RESEARCH_REFERENCE_MISMATCH"):
        journal.operational_authority(host_verifier=verified_host).approve_count(fixture.count)


def test_reservations_concurrent_same_call_id(prepared):
    _, workspace, _, authority, _, _ = prepared
    gen, bound = count_ready(prepared)
    authority.approve_generate(gen, bound)
    Budget(workspace.ledger).open_month(0, "synthetic opening fixture")
    barrier = Barrier(2)

    def reserve(_):
        barrier.wait()
        return authority.reserve_generate("generate", bound, body=prepared[0].operational_body)

    with ThreadPoolExecutor(max_workers=2) as pool:
        ids = list(pool.map(reserve, range(2)))
    assert ids[0] == ids[1]
    with workspace.ledger.connection() as conn:
        assert conn.execute("SELECT COUNT(*) FROM api_calls").fetchone()[0] == 1


def test_legacy_overrun_blocks_new_reservations(prepared):
    _, workspace, _, _, _, _ = prepared
    budget = Budget(workspace.ledger)
    budget.open_month(0, "synthetic opening fixture")
    call_id = budget.reserve("OTHER", "legacy-fixture", 5)
    assert budget.settle(call_id, 6, "independent fixture invoice")
    with pytest.raises(sqlite3.IntegrityError, match="REAL_COST_BOUND_EXCEEDED"):
        budget.reserve("OTHER", "later-fixture", 1)


def test_generate_rejects_substituted_count_proof(prepared):
    _, _, _, authority, _, _ = prepared
    gen, bound = count_ready(prepared)
    data = gen.model_dump(exclude={"operator_approval"})
    data["count_parent"]["count_proof_sha256"] = "0" * 64
    altered = approve_doc(data, GenerateOncePermit)
    with pytest.raises(ValueError, match="GENERATE_CHAIN_MISMATCH"):
        authority.approve_generate(altered, bound)
