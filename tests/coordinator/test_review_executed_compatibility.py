"""D4-M02: real immutable attempt links, including a successful simulated repair."""

import os
import sqlite3
from contextlib import contextmanager
from pathlib import Path

import pytest

from tests.coordinator.synthetic_support import approve, execution, primary, validation_catalogue
from tests.evidence_projection.conftest import coherent_case
from tests.protocol_bridge.test_protocol_bridge import bridge, run
from trading_lab_agents.designer_models import StrategySpecification, strict_json
from trading_lab_agents.validator_provider import FakeValidatorProvider
from trading_lab_catalog.verification import parse, sha
from trading_lab_orchestration.agent_coordinator import AgentCoordinator, binding
from trading_lab_orchestration.agent_effects import SimulatedCodex, implement
from trading_lab_orchestration.agent_evidence_projection import (
    _executed_compatibility,
    projection_request,
)
from trading_lab_orchestration.agent_store import SimulationWorkspace
from trading_lab_orchestration.contracts import canonical
from trading_lab_orchestration.protocol_compatibility import issue, load, permission_binding


def counts(d):
    with d["work"].queue.connection() as c:
        result = {
            t: c.execute("SELECT count(*) FROM " + t).fetchone()[0]
            for t in (
                "attempts",
                "executions",
                "audits",
                "agent_operations",
                "agent_permissions",
                "agent_compatibility_attempts",
                "agent_events",
            )
        }
    result["api_calls"] = len(d["controller"].budget.budget.inspect()["calls"])
    return result


@pytest.fixture(scope="module")
def repaired(tmp_path_factory):
    patch = pytest.MonkeyPatch()
    gen = bridge.__wrapped__(tmp_path_factory.mktemp("repaired"), patch, lambda *args: None)
    try:
        d = next(gen)
        owner, req = d["controller"], d["request_id"]
        first_ref, first_permit = d["ref"], d["permit"]
        failed = SimulatedCodex(d["work"].root / "first-failure", scenario="fail")
        d["fake"] = failed
        first = run(d)
        assert first["result"]["implementation_status"] == "FAILED", first
        before = owner.journal.operation(req, "IMPLEMENTATION", 1)
        ref = issue(owner, req, d["plan"], d["repo"], d["cap"], d["raw"], revision=2)
        record, _ = load(d["work"].queue, ref)
        permit = owner.journal.approve(
            req, "IMPLEMENTATION", permission_binding(record), actor="fixture_operator"
        )
        assert permit != first_permit and ref != first_ref
        fake = SimulatedCodex(d["work"].root / "successful-repair")
        d.update(ref=ref, permit=permit, fake=fake)
        second = run(d, revision=2)
        assert second["result"]["implementation_status"] == "SUCCEEDED", second
        assert second["result"]["attempt_number"] == 2
        assert owner.journal.operation(req, "IMPLEMENTATION", 1) == before
        evidence, audit, root = execution(d, implementation_operation=2)
        permit_execution = approve(d, "BACKTEST", evidence)
        assert (
            owner.accept_execution(req, permit_execution, evidence)["result"]["status"]
            == "COMPLETE"
        )
        result = primary(d, audit)
        assert result["result"]["status"] == "COMPLETE", result
        validation_catalogue(d, audit, root, holdout="UNOBSERVED")
        owner = d["controller"]
        source = owner.verified_audit_projection(req)
        raw = projection_request(source)
        provider = FakeValidatorProvider()
        inputs = owner.verified_validation_inputs(req, raw, (source,), provider=provider)
        review = owner.journal.approve(req, "AUDIT", binding(inputs), actor="fixture_operator")
        assessed = owner.validate_verified_projection(
            req, review, raw, (source,), provider=provider
        )
        assert assessed["result"]["status"] == "COMPLETE", assessed
        d.update(
            source=source,
            source_snapshot=source.snapshot(),
            execution_evidence=evidence,
            execution_permission=permit_execution,
            audit_request=audit,
            run_root=root,
            primary_result=result,
            validation_bytes=raw,
            validation_permission=review,
            provider=provider,
            assessment=assessed,
            first_operation=before,
            first_reference=first_ref,
            first_permit=first_permit,
            failed_fake=failed,
            second_attempt=second["result"]["attempt_id"],
        )
        yield d
    finally:
        try:
            next(gen)
        except StopIteration:
            pass
        finally:
            patch.undo()


@pytest.fixture(scope="module")
def unused_admission(tmp_path_factory):
    with coherent_case(tmp_path_factory) as d:
        owner = d["controller"]
        req = d["request_id"]
        source = owner.verified_audit_projection(req)
        previous = counts(d)
        admission = AgentCoordinator(SimulationWorkspace(d["work"].root), d["catalog"][0].path)
        extra = issue(admission, req, d["plan"], d["repo"], d["cap"], d["raw"], revision=2)
        d.update(source=source, previous_counts=previous, unused_reference=extra)
        yield d


def test_d4_m02_i09_unused_admission_does_not_replace_source(unused_admission):
    d = unused_admission
    host = d["controller"]
    before = d["source"].snapshot()
    raw = d["source"]._raw
    again = host.verified_audit_projection(d["request_id"])
    assert again.snapshot() == before and again._raw == raw
    assert counts(d) == d["previous_counts"]
    with d["work"].queue.connection() as c:
        assert c.execute("SELECT count(*) FROM agent_compatibility").fetchone()[0] == 2
        assert (
            c.execute("SELECT reference FROM agent_compatibility_attempts").fetchone()[0]
            == d["ref"]
        )
    assert host.journal.operation(d["request_id"], "AUDIT") is None


def test_d4_m02_repaired_execution_selects_exact_bridge_and_assesses(repaired, record_property):
    d = repaired
    host = d["controller"]
    req = d["request_id"]
    captured = counts(d)
    assert captured["attempts"] == 2 and captured["agent_compatibility_attempts"] == 2
    assert captured["executions"] == captured["audits"] == 1
    assert captured["api_calls"] == 0 and d["provider"].calls == 1
    with d["work"].queue.connection() as c:
        attempts = [dict(r) for r in c.execute("SELECT * FROM attempts ORDER BY number")]
        links = [
            dict(r)
            for r in c.execute("SELECT * FROM agent_compatibility_attempts ORDER BY attempt_id")
        ]
        assert [r["status"] for r in attempts] == ["FAILED", "SUCCEEDED"]
        link = next(r for r in links if r["attempt_id"] == d["second_attempt"])
        assert link["reference"] == d["ref"] and link["permission"] == d["permit"]
    assessed = d["assessment"]["result"]["assessment"]
    assert assessed["status"] == "NEEDS_REVIEW"
    assert assessed["model_review"]["verdict"] == "NO_DECISION"
    assert assessed["model_review"]["demo_authorized"] is False
    assert (
        host.specification(req).manifest.execution_assumptions.runner_protocol
        == "ohlcv_design_subset_v1"
    )
    assert host.journal.operation(req, "IMPLEMENTATION", 1) == d["first_operation"]
    for fake in (d["fake"], d["failed_fake"]):
        assert len(fake.script.with_suffix(".calls").read_text().splitlines()) == 1
    if target := os.environ.get("TL_COORDINATOR_ACCEPTANCE_DIR"):
        folder = Path(target)
        folder.mkdir(exist_ok=True, parents=True)
        (folder / "repaired-e2e.json").write_text(
            canonical(
                {
                    "attempts": attempts,
                    "links": links,
                    "counts": captured,
                    "source": d["source_snapshot"],
                    "source_metrics": d["source"].metrics,
                    "assessment": d["assessment"],
                    "scientific_fingerprint": d["spec"].manifest.fingerprint(),
                }
            ),
            encoding="utf-8",
        )
    record_property("repaired_attempt_number", 2)
    record_property("consultative_status", assessed["status"])


def test_d4_m02_repaired_replay_and_recapture_create_no_effect(repaired):
    d = repaired
    req = d["request_id"]
    before = counts(d)
    owner = AgentCoordinator(SimulationWorkspace(d["work"].root), d["validation_catalogue"])
    replay = implement(
        owner,
        req,
        d["permit"],
        d["plan"],
        d["repo"],
        d["artifacts"],
        d["fake"],
        revision=2,
        compatibility_reference=d["ref"],
    )
    assert replay["result"]["attempt_id"] == d["second_attempt"]
    assert (
        owner.accept_execution(req, d["execution_permission"], d["execution_evidence"])["result"][
            "status"
        ]
        == "COMPLETE"
    )
    source = owner.verified_audit_projection(req)
    assert source.snapshot() == d["source_snapshot"]
    fake = FakeValidatorProvider()
    replay = owner.validate_verified_projection(
        req, d["validation_permission"], d["validation_bytes"], (source,), provider=fake
    )
    assert replay["result"] == d["assessment"]["result"] and fake.calls == 0
    assert counts(d) == before and d["provider"].calls == 1


@pytest.mark.parametrize(
    "field,value",
    [
        ("attempt_id", "missing_attempt"),
        ("task_id", "other_task"),
        ("candidate_id", "different_candidate"),
        ("base_commit", "0" * 40),
        ("manifest_sha256", "0" * 64),
        ("implementation_operation", 1),
    ],
)
def test_d4_m02_incompatible_execution_identity_blocks(repaired, field, value):
    d = repaired
    host = d["controller"]
    req = d["request_id"]
    actual = parse(host.journal.operation(req, "BACKTEST")["result_json"])
    with pytest.raises(ValueError):
        _executed_compatibility(host, req, {**actual, field: value}, d["spec"])
    assert d["provider"].calls == 1


def test_d4_m02_actual_scientific_change_blocks(repaired):
    d = repaired
    host = d["controller"]
    req = d["request_id"]
    spec = d["spec"].model_dump(mode="json")
    spec["manifest"]["market_hypothesis"] += " A different scientific claim."
    other = strict_json(canonical(spec).encode(), StrategySpecification)
    actual = parse(host.journal.operation(req, "BACKTEST")["result_json"])
    assert other.manifest.fingerprint() != d["spec"].manifest.fingerprint()
    with pytest.raises(ValueError, match="IDENTITY_MISMATCH"):
        _executed_compatibility(host, req, actual, other)


@contextmanager
def corrupted_link(d, *, reference=None, permission=None, absent=False):
    """Negative-only corruption of disposable SQLite, never an authorized transition.

    Restore both the actual row and its immutability trigger; no verifier is mocked.
    """
    queue = d["work"].queue
    operation = "DELETE" if absent else "UPDATE"
    name = "agent_compatibility_attempts_" + operation
    with queue.transaction() as c:
        original = dict(
            c.execute(
                "SELECT * FROM agent_compatibility_attempts WHERE attempt_id=?",
                (d["second_attempt"],),
            ).fetchone()
        )
        trigger = c.execute("SELECT sql FROM sqlite_master WHERE name=?", (name,)).fetchone()[0]
        c.execute("DROP TRIGGER " + name)
        if absent:
            c.execute(
                "DELETE FROM agent_compatibility_attempts WHERE attempt_id=?",
                (d["second_attempt"],),
            )
        else:
            c.execute(
                "UPDATE agent_compatibility_attempts SET reference=?,permission=? "
                "WHERE attempt_id=?",
                (
                    reference or original["reference"],
                    permission or original["permission"],
                    d["second_attempt"],
                ),
            )
    try:
        yield
    finally:
        with queue.transaction() as c:
            if absent:
                c.execute(
                    "INSERT INTO agent_compatibility_attempts VALUES(?,?,?)",
                    (original["attempt_id"], original["reference"], original["permission"]),
                )
            else:
                c.execute(
                    "UPDATE agent_compatibility_attempts SET reference=?,permission=? "
                    "WHERE attempt_id=?",
                    (original["reference"], original["permission"], d["second_attempt"]),
                )
            c.execute(trigger)


@pytest.mark.parametrize("condition", ["missing", "other_revision", "other_permission"])
def test_d4_m02_corrupt_association_fails_closed(repaired, condition):
    d = repaired
    host = d["controller"]
    before = counts(d)
    permission = None
    if condition == "other_permission":
        record, _ = load(d["work"].queue, d["ref"])
        permission = host.journal.approve(
            d["request_id"], "IMPLEMENTATION", permission_binding(record), actor="fixture_operator"
        )
        before = counts(d)
    with corrupted_link(
        d,
        absent=condition == "missing",
        reference=d["first_reference"] if condition == "other_revision" else None,
        permission=permission,
    ):
        with pytest.raises(ValueError):
            host.verified_audit_projection(d["request_id"])
        assert d["provider"].calls == 1
    assert host.verified_audit_projection(d["request_id"]).snapshot() == d["source_snapshot"]
    assert counts(d) == before


def test_d4_m02_two_conflicting_links_are_rejected_by_actual_schema(repaired):
    d = repaired
    before = counts(d)
    with pytest.raises(sqlite3.IntegrityError):
        with d["work"].queue.transaction() as c:
            c.execute(
                "INSERT INTO agent_compatibility_attempts VALUES(?,?,?)",
                (d["second_attempt"], d["first_reference"], d["first_permit"]),
            )
    assert counts(d) == before
    assert (
        d["controller"].verified_audit_projection(d["request_id"]).snapshot()
        == d["source_snapshot"]
    )


def test_d4_m02_foreign_dossier_cannot_use_execution_link(repaired):
    d = repaired
    host = d["controller"]
    actual = parse(host.journal.operation(d["request_id"], "BACKTEST")["result_json"])
    with pytest.raises(ValueError):
        _executed_compatibility(host, "another_dossier", actual, d["spec"])


def test_d4_m02_changed_sealed_source_blocks_without_new_call(repaired):
    d = repaired
    path = Path(d["audit_request"].execution_receipt)
    original = path.read_bytes()
    before = counts(d)
    try:
        path.write_bytes(original + b" ")
        with pytest.raises(ValueError):
            d["controller"].verified_audit_projection(d["request_id"])
        assert counts(d) == before and d["provider"].calls == 1
    finally:
        path.write_bytes(original)
    assert sha(path.read_bytes()) == d["execution_evidence"]["execution_receipt_sha256"]


def test_d4_m02_unknown_attempt_blocks_instead_of_relaunch(repaired):
    d = repaired
    queue = d["work"].queue
    try:
        with queue.transaction() as c:
            c.execute(
                "UPDATE attempts SET status='UNKNOWN' WHERE attempt_id=?", (d["second_attempt"],)
            )
        with pytest.raises(ValueError):
            d["controller"].verified_audit_projection(d["request_id"])
        assert d["provider"].calls == 1
    finally:
        with queue.transaction() as c:
            c.execute(
                "UPDATE attempts SET status='SUCCEEDED' WHERE attempt_id=?", (d["second_attempt"],)
            )


def test_d4_m02_technical_revision_two_can_be_first_actual_attempt(tmp_path_factory):
    patch = pytest.MonkeyPatch()
    gen = bridge.__wrapped__(
        tmp_path_factory.mktemp("admission-revision"), patch, lambda *args: None
    )
    try:
        d = next(gen)
        host = d["controller"]
        req = d["request_id"]
        ref = issue(host, req, d["plan"], d["repo"], d["cap"], d["raw"], revision=2)
        record, _ = load(d["work"].queue, ref)
        permit = host.journal.approve(
            req, "IMPLEMENTATION", permission_binding(record), actor="fixture_operator"
        )
        d.update(ref=ref, permit=permit)
        result = run(d, revision=2)
        assert result["result"]["implementation_status"] == "SUCCEEDED", result
        assert result["result"]["attempt_number"] == 1
        evidence, audit, root = execution(d, implementation_operation=2)
        permit_execution = approve(d, "BACKTEST", evidence)
        assert (
            host.accept_execution(req, permit_execution, evidence)["result"]["status"] == "COMPLETE"
        )
        assert primary(d, audit)["result"]["status"] == "COMPLETE"
        validation_catalogue(d, audit, root, holdout="UNOBSERVED")
        source = d["controller"].verified_audit_projection(req)
        assert (
            source.projection().body.original_verdict_sha256 == source.snapshot()["expected_sha256"]
        )
        with d["work"].queue.connection() as c:
            assert c.execute("SELECT count(*) FROM attempts").fetchone()[0] == 1
            assert c.execute("SELECT count(*) FROM agent_compatibility").fetchone()[0] == 2
    finally:
        try:
            next(gen)
        except StopIteration:
            pass
        finally:
            patch.undo()


def test_d4_m02_registry_row_from_foreign_dossier_blocks(repaired):
    d = repaired
    host = d["controller"]
    data = parse(d["handoff"]["request"])
    data["request_id"] = "unrelated_dossier"
    host.admit(canonical(data).encode(), (d["doc"],), origin_key="unrelated_event")
    before = counts(d)
    with d["work"].queue.transaction() as c:
        original = c.execute(
            "SELECT sql FROM sqlite_master WHERE name='agent_compatibility_UPDATE'"
        ).fetchone()[0]
        c.execute("DROP TRIGGER agent_compatibility_UPDATE")
        c.execute(
            "UPDATE agent_compatibility SET request_id=? WHERE reference=?",
            (data["request_id"], d["ref"]),
        )
    try:
        with pytest.raises(ValueError, match="DOSSIER_MISMATCH"):
            host.verified_audit_projection(d["request_id"])
        assert d["provider"].calls == 1
    finally:
        with d["work"].queue.transaction() as c:
            c.execute(
                "UPDATE agent_compatibility SET request_id=? WHERE reference=?",
                (d["request_id"], d["ref"]),
            )
            c.execute(original)
    assert counts(d) == before
    assert host.verified_audit_projection(d["request_id"]).snapshot() == d["source_snapshot"]
