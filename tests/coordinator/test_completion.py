"""Full C01-C17 circuit fixtures: real host gates, artificial sealed calculations only."""

import os
from contextlib import ExitStack
from pathlib import Path

import pytest

from tests.coordinator import conftest as coordination
from tests.coordinator.test_budget import quote
from tests.designer.conftest import specification
from tests.evidence_projection.conftest import coherent_case
from trading_lab_agents.validator_provider import FakeValidatorProvider
from trading_lab_catalog.verification import parse, sha
from trading_lab_orchestration.agent_coordinator import AgentCoordinator, binding
from trading_lab_orchestration.agent_effects import checked_draft, implement, notice
from trading_lab_orchestration.agent_evidence_projection import projection_request
from trading_lab_orchestration.agent_store import SimulationWorkspace
from trading_lab_orchestration.contracts import canonical


def independent_proof(d, row):
    """An explicitly supplied synthetic invoice, never derived from model usage."""
    folder = d["work"].root / "fixture-invoices"
    folder.mkdir(exist_ok=True)
    raw = canonical(
        {
            "kind": "SYNTHETIC_INDEPENDENT_INVOICE",
            "call_id": row["call_id"],
            "actual_cents": 3,
            "not_real_billing": True,
        }
    ).encode()
    path = folder / (row["call_id"] + ".json")
    if path.exists():
        assert path.read_bytes() == raw
    else:
        path.write_bytes(raw)
    return {
        "mode": "SIMULATED_INDEPENDENT_BILLING",
        "call_id": row["call_id"],
        "actual_cents": 3,
        "source_sha256": sha(raw),
    }


def budgeted_design(d):
    host, req, cap = d["controller"], d["request_id"], d["cap"]
    q_research, q_design = quote(), quote()
    research = host.research(req, d["permission"], quote=q_research)
    assert research["result"]["status"] == "COMPLETE", research
    first = host.budget.attributable(req)
    assert len(first) == 1 and first[0]["status"] == "UNKNOWN"
    first_proof = independent_proof(d, first[0])
    host.budget.reconcile(first[0]["call_id"], 3, first_proof)
    candidate = research["result"]["hypothesis"]["candidates"][0]["hypothesis_id"]
    review = host.journal.approve(
        req, "DESIGN", host.design_binding(req, candidate, cap), actor="fixture_operator"
    )
    proposal = canonical(specification(d["handoff"], cap)).encode()
    design = host.design(req, candidate, review, cap, proposal, quote=q_design)
    assert design["result"]["status"] == "COMPLETE", design
    second = next(r for r in host.budget.attributable(req) if r["status"] == "UNKNOWN")
    host.budget.reconcile(second["call_id"], 3, independent_proof(d, second))
    d["research_result"], d["research_quote"] = research, q_research
    d["design_quote"], d["design_review"], d["design_candidate"], d["design_proposal"] = (
        q_design,
        review,
        candidate,
        proposal,
    )
    return design, review, proposal, candidate


@pytest.fixture(scope="module")
def completed_validation(tmp_path_factory):
    with pytest.MonkeyPatch.context() as observation, ExitStack() as cases:
        from trading_lab_catalog.read_api import QueryProfile
        from trading_lab_orchestration import process_identity
        from trading_lab_orchestration.audit_notifications import Outbox, TelegramTransport

        native, reads = [], []
        original_probe, original_query = process_identity._probe, QueryProfile.query

        def observed_probe(pid, handle=None):
            try:
                value = original_probe(pid, handle)
            except OSError as exc:
                native.append(
                    {
                        "pid": pid,
                        "state": "UNKNOWN",
                        "error_type": type(exc).__name__,
                        "winerror": getattr(exc, "winerror", None),
                    }
                )
                raise
            native.append(
                {
                    "pid": pid,
                    "state": "ABSENT" if value is None else "RUNNING" if value[1] else "EXITED",
                }
            )
            return value

        def observed_query(profile, operation, **arguments):
            value = original_query(profile, operation, **arguments)
            reads.append(
                {
                    "profile": profile._profile,
                    "operation": operation,
                    "page_size": arguments.get("page_size"),
                    "status": value["status"],
                    "cursor_request": bool(arguments.get("cursor")),
                    "cursor_response": bool(value.get("next_cursor")),
                    "redacted_cursor": value.get("next_cursor") == "[REDACTED]",
                }
            )
            return value

        def forbidden(*args, **kwargs):
            raise AssertionError("A real notification effect is forbidden in this fixture")

        observation.setattr(process_identity, "_probe", observed_probe)
        observation.setattr(QueryProfile, "query", observed_query)
        observation.setattr(Outbox, "send", forbidden)
        observation.setattr(TelegramTransport, "__init__", forbidden)
        observation.delenv("TELEGRAM_CHAT_ID", raising=False)
        observation.delenv("TRADING_LAB_TELEGRAM_VERIFIED_PRIVATE_CHAT_ID", raising=False)
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(coordination, "design", budgeted_design)
            d = cases.enter_context(coherent_case(tmp_path_factory))
        d["native_observations"], d["read_observations"] = native, reads
        owner, req = d["controller"], d["request_id"]
        source = owner.verified_audit_projection(req)
        raw = projection_request(source)
        provider = FakeValidatorProvider()
        inputs = owner.verified_validation_inputs(req, raw, (source,), provider=provider)
        permit = owner.journal.approve(req, "AUDIT", binding(inputs), actor="fixture_operator")
        q = quote()
        result = owner.validate_verified_projection(
            req, permit, raw, (source,), provider=provider, quote=q
        )
        assert result["result"]["status"] == "COMPLETE" and provider.calls == 1, result
        d.update(
            verified_source=source,
            validation_bytes=raw,
            validation_provider=provider,
            validation_permission=permit,
            validation_quote=q,
            assessment=result,
            validation_catalogue=d["coherent_catalogue"],
        )
        rows = owner.budget.attributable(req)
        assert len(rows) == 3 and sum(r["reserved_cents"] for r in rows) == 15
        proofs = [independent_proof(d, r) for r in rows]
        payload = {"proofs": proofs}
        billing_permit = owner.journal.approve(
            req, "BILLING", binding(payload), actor="fixture_operator"
        )
        billing = owner.reconcile_billing(req, billing_permit, proofs)
        assert billing["result"]["status"] == "COMPLETE", billing
        d.update(billing_proofs=proofs, billing_permission=billing_permit, billing_result=billing)
        yield d


def prepare_notice(d):
    host, req = d["controller"], d["request_id"]
    audit = d["primary_result"]["result"]["audit_id"]
    row = host.journal.operation(req, "AUDIT")
    permit = host.journal.approve(
        req,
        "NOTICE",
        binding({"assessment_sha": row["result_sha"], "audit_id": audit}),
        actor="fixture_operator",
    )
    return notice(host, req, permit, audit), permit, audit


@pytest.fixture(scope="module")
def finished(completed_validation):
    d = completed_validation
    result, permit, audit = prepare_notice(d)
    assert result["result"]["outbox_status"] == "DRAFT" and result["result"]["sent"] is False
    closed = d["controller"].close(d["request_id"])
    assert closed["decision"] == "CLOSE"
    d.update(notice_result=result, notice_permission=permit, audit_id=audit, closed=closed)
    return d


def snapshot(d):
    with d["work"].queue.connection() as c:
        return {
            table: [dict(row) for row in c.execute("SELECT * FROM " + table)]
            for table in (
                "agent_requests",
                "agent_operations",
                "agent_events",
                "attempts",
                "executions",
                "audits",
                "audit_outbox",
            )
        }


def test_c01_c02_c11_c13_c16_full_circuit_reopen_without_effects(finished, record_property):
    d = finished
    owner, req = d["controller"], d["request_id"]
    before, budget = snapshot(d), owner.budget.attributable(req)
    assert len(budget) == 3 and {r["status"] for r in budget} == {"SETTLED"}
    assert sum(r["actual_cents"] for r in budget) == 9
    assert sum(r["reserved_cents"] for r in budget) == 15
    assert owner.budget.budget.available() == 1991
    for table in ("agent_requests", "attempts", "executions", "audits", "audit_outbox"):
        assert len(before[table]) == 1
    operations = {r["stage"]: r for r in before["agent_operations"]}
    assert set(operations) == {
        "RESEARCH",
        "DESIGN",
        "IMPLEMENTATION",
        "BACKTEST",
        "AUDIT_PRIMARY",
        "AUDIT",
        "BILLING",
        "NOTICE",
    }
    assert {r["status"] for r in operations.values()} == {"COMPLETE"}
    source = d["verified_source"]
    assert parse(operations["AUDIT_PRIMARY"]["result_json"])["verdict_sha256"] == sha(source._raw)
    assessment = parse(operations["AUDIT"]["result_json"])
    assert assessment["assessment"]["status"] == "NEEDS_REVIEW"
    assert assessment["assessment"]["model_review"]["verdict"] == "NO_DECISION"
    assert assessment["assessment"]["model_review"]["demo_authorized"] is False
    assert source.projection().body.evidence_reference_count > 300
    assert source.projection().body.verifier_version == "TLAgents.audit-verifier/1.1"
    assert source.projection().body.transformation_version == "TLAgents.audit-projection/1.1"
    restarted = AgentCoordinator(SimulationWorkspace(d["work"].root), d["coherent_catalogue"])
    assert (
        restarted.admit(d["handoff"]["request"], (d["doc"],), origin_key="operator_event_001")
        == before["agent_requests"][0]["admission_sha"]
    )
    assert restarted.research(req, d["permission"], quote=d["research_quote"])["result"] == parse(
        operations["RESEARCH"]["result_json"]
    )
    assert restarted.design(
        req,
        d["design_candidate"],
        d["design_review"],
        d["cap"],
        d["design_proposal"],
        quote=d["design_quote"],
    )["result"] == parse(operations["DESIGN"]["result_json"])
    assert implement(
        restarted,
        req,
        d["permit"],
        d["plan"],
        d["repo"],
        d["artifacts"],
        d["fake"],
        compatibility_reference=d["ref"],
    )["result"] == parse(operations["IMPLEMENTATION"]["result_json"])
    assert restarted.accept_execution(req, d["execution_permission"], d["execution_evidence"])[
        "result"
    ] == parse(operations["BACKTEST"]["result_json"])
    again = FakeValidatorProvider()
    reopened = restarted.verified_audit_projection(req)
    assert reopened.snapshot() == source.snapshot()
    replay = restarted.validate_verified_projection(
        req,
        d["validation_permission"],
        d["validation_bytes"],
        (reopened,),
        provider=again,
        quote=d["validation_quote"],
    )
    assert replay["result"] == assessment and again.calls == 0
    assert (
        restarted.reconcile_billing(req, d["billing_permission"], d["billing_proofs"])["result"]
        == d["billing_result"]["result"]
    )
    assert (
        notice(restarted, req, d["notice_permission"], d["audit_id"])["result"]
        == d["notice_result"]["result"]
    )
    assert checked_draft(restarted, req)["attempts"] == 0
    assert restarted.close(req) == d["closed"]
    assert snapshot(d) == before and restarted.budget.attributable(req) == budget
    assert len(d["fake"].script.with_suffix(".calls").read_text().splitlines()) == 1
    assert d["validation_provider"].calls == 1
    if output := os.environ.get("TL_COORDINATOR_ACCEPTANCE_DIR"):
        (Path(output) / "read-observations.json").write_text(
            canonical(d["read_observations"]), encoding="utf-8"
        )
    assert not any(r["cursor_request"] for r in d["read_observations"])
    assert {r["status"] for r in d["read_observations"]} == {"OK"}
    # Bridge checkpoint probes intentionally read one page; its opaque cursor
    # is never followed. This does not certify continued paginated intake.
    assert all(
        r["profile"] == "designer" and r["operation"] == "list_strategies" and r["page_size"] == 1
        for r in d["read_observations"]
        if r["cursor_response"]
    )
    for stage in ("RESEARCH", "DESIGN", "AUDIT"):
        assert parse(operations[stage]["receipt_json"])["observed_fake_calls"] == 1
    evidence = {
        "journal": before,
        "ledger": budget,
        "native_observations": d["native_observations"],
        "read_observations": d["read_observations"],
        "source_metrics": source.metrics,
        "projection": source.snapshot(),
        "terminal": d["closed"],
    }
    if output := os.environ.get("TL_COORDINATOR_ACCEPTANCE_DIR"):
        Path(output).mkdir(parents=True, exist_ok=True)
        (Path(output) / "positive-e2e.json").write_text(canonical(evidence), encoding="utf-8")
    record_property("terminal_state", "CLOSED_WITH_DRAFT_ONLY")
    record_property("api_rows", len(budget))
    record_property("actual_synthetic_cents", 9)
    record_property("simulated_codex_invocations", 1)
    record_property("native_observations", canonical(d["native_observations"]))


@pytest.mark.parametrize(
    "condition",
    [
        "source_missing",
        "source_changed",
        "bundle_missing",
        "bundle_changed",
        "checkpoint",
        "execution_unknown",
    ],
)
def test_c10_c14_c15_c16_changed_sources_block_downstream_without_effects(finished, condition):
    from trading_lab_catalog.models import Bundle, Strategy
    from trading_lab_catalog.store import Store

    d = finished
    host, req, source = d["controller"], d["request_id"], d["verified_source"]
    before, rows = snapshot(d), host.budget.attributable(req)
    path = (
        source._path
        if condition.startswith("bundle")
        else Path(source.verdict().references["native:summary.json"].path)
    )
    if condition == "checkpoint":
        path = d["coherent_catalogue"]
    saved = path.read_bytes()
    try:
        if condition.endswith("missing"):
            path.unlink()
        elif condition in {"source_changed", "bundle_changed"}:
            path.write_bytes(saved + b" ")
        elif condition == "checkpoint":
            Store(path).ingest(
                Bundle(
                    strategies=[
                        Strategy(
                            id="later_source",
                            name="SYNTHETIC",
                            description="Independent later fixture change",
                            source="fixture",
                        )
                    ]
                ),
                source="Controlled checkpoint change",
            )
        else:
            with d["work"].queue.transaction() as c:
                c.execute(
                    "UPDATE executions SET status='UNKNOWN' WHERE execution_id=?",
                    (d["execution_evidence"]["execution_id"],),
                )
        with pytest.raises(ValueError):
            notice(host, req, d["notice_permission"], d["audit_id"])
        with pytest.raises(ValueError):
            host.close(req)
        assert (
            host.journal.operation(req, "AUDIT")["result_json"]
            == next(r for r in before["agent_operations"] if r["stage"] == "AUDIT")["result_json"]
        )
        assert host.budget.attributable(req) == rows and d["validation_provider"].calls == 1
        with d["work"].queue.connection() as c:
            assert c.execute("SELECT count(*) FROM audit_outbox").fetchone()[0] == 1
    finally:
        if condition == "execution_unknown":
            with d["work"].queue.transaction() as c:
                c.execute(
                    "UPDATE executions SET status='SUCCEEDED' WHERE execution_id=?",
                    (d["execution_evidence"]["execution_id"],),
                )
        else:
            path.write_bytes(saved)
    assert snapshot(d) == before and host.budget.attributable(req) == rows


def test_c01_c08_c15_untrusted_projection_cannot_become_source_or_permission(finished):
    d = finished
    before, rows = snapshot(d), d["controller"].budget.attributable(d["request_id"])
    fake = FakeValidatorProvider()
    with pytest.raises(ValueError, match="INVALID_VERIFIED_VALIDATION_HANDOFF"):
        d["controller"].validate_verified_projection(
            d["request_id"],
            d["validation_permission"],
            d["validation_bytes"],
            (d["verified_source"].projection().model_dump(mode="json"),),
            provider=fake,
        )
    with pytest.raises(ValueError):
        notice(d["controller"], d["request_id"], "LLM_SELF_APPROVED", d["audit_id"])
    assert fake.calls == 0 and snapshot(d) == before
    assert d["controller"].budget.attributable(d["request_id"]) == rows


def test_c02_c13_repeated_review_cannot_create_fourth_call_or_new_notice(finished):
    d = finished
    before, rows = snapshot(d), d["controller"].budget.attributable(d["request_id"])
    with pytest.raises(ValueError, match="RESEARCH_BUDGET_EXHAUSTED"):
        d["controller"].budget.reserve(d["request_id"], "RESEARCH", "d" * 64, quote(1))
    with pytest.raises(ValueError, match="OPERATION_IDENTITY_CONFLICT"):
        d["controller"].research(
            d["request_id"], d["permission"], scenario="none", quote=d["research_quote"]
        )
    assert snapshot(d) == before and d["controller"].budget.attributable(d["request_id"]) == rows
