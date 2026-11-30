"""Invalid/uncertain proposals stop the integrated audit before notice or closure."""

import pytest

from tests.coordinator.test_budget import quote
from tests.evidence_projection.conftest import coherent_case
from trading_lab_agents.validator_provider import FakeValidatorProvider
from trading_lab_catalog.verification import parse
from trading_lab_orchestration.agent_coordinator import AgentCoordinator, binding
from trading_lab_orchestration.agent_effects import notice
from trading_lab_orchestration.agent_evidence_projection import projection_request
from trading_lab_orchestration.agent_store import SimulationWorkspace


@pytest.mark.parametrize(
    "scenario,code", [("drop_limitation", "LIMITATION_DROPPED_OR_INVENTED"), ("interrupted", None)]
)
def test_c01_c03_c08_invalid_or_uncertain_audit_never_advances(tmp_path_factory, scenario, code):
    with coherent_case(tmp_path_factory) as d:
        owner, req = d["controller"], d["request_id"]
        source = owner.verified_audit_projection(req)
        raw = projection_request(source)
        fake = FakeValidatorProvider(scenario=scenario)
        q = quote()
        inputs = owner.verified_validation_inputs(req, raw, (source,), provider=fake)
        permit = owner.journal.approve(req, "AUDIT", binding(inputs), actor="fixture_operator")
        if scenario == "interrupted":
            with pytest.raises(KeyboardInterrupt):
                owner.validate_verified_projection(
                    req, permit, raw, (source,), provider=fake, quote=q
                )
        else:
            first = owner.validate_verified_projection(
                req, permit, raw, (source,), provider=fake, quote=q
            )
            assert first["result"]["error_code"] == code and first["result"]["assessment"] is None
        before = owner.journal.operation(req, "AUDIT")
        rows = owner.budget.attributable(req)
        assert len(rows) == 1 and rows[0]["status"] == "UNKNOWN" and rows[0]["actual_cents"] is None
        restarted = AgentCoordinator(SimulationWorkspace(d["work"].root), d["coherent_catalogue"])
        again = FakeValidatorProvider(scenario=scenario)
        replay = restarted.validate_verified_projection(
            req, permit, raw, (source,), provider=again, quote=q
        )
        assert again.calls == 0 and fake.calls == 1
        assert restarted.journal.operation(req, "AUDIT") == before
        if scenario == "interrupted":
            assert replay["result"] is None and replay["decision"]["decision"] == "RECONCILE"
        else:
            assert replay["result"]["error_code"] == code
        with pytest.raises(ValueError):
            notice(restarted, req, "LLM_SEND", d["primary_result"]["result"]["audit_id"])
        with pytest.raises(ValueError):
            restarted.close(req)
        assert restarted.budget.attributable(req) == rows
        with d["work"].queue.connection() as c:
            assert c.execute("SELECT count(*) FROM audit_outbox").fetchone()[0] == 0
            assert (
                c.execute(
                    "SELECT count(*) FROM agent_operations WHERE stage IN ('NOTICE','BILLING')"
                ).fetchone()[0]
                == 0
            )
        if before["result_json"]:
            assert parse(before["result_json"])["assessment"] is None


@pytest.mark.parametrize("scenario", ["valid", "none"])
def test_c01_c08_flow2_intake_and_research_without_downloader(setup, scenario):
    from trading_lab_agents.context import SourceDocument
    from trading_lab_catalog.verification import sha
    from trading_lab_orchestration.contracts import canonical

    d = setup
    req = "flow2_contract_fixture"
    stats = {
        "calculation_version": "synthetic_statistics/1.0",
        "period_start_utc": "2023-09-01T00:00:00Z",
        "period_end_utc": "2023-10-01T00:00:00Z",
        "sample_size": 720,
        "searches_count": 12,
        "exclusions": [],
        "limitations": ["Exploratory synthetic observations, not independent OOS"],
    }
    doc = SourceDocument(
        reference_id="statistics_01", kind="SYNTHETIC_STATISTICS", content=canonical(stats).encode()
    )
    value = parse(d["handoff"]["request"])
    value.update(
        request_id=req,
        flow="FLOW2",
        source_refs=[
            {
                "reference_id": doc.reference_id,
                "kind": doc.kind,
                "sha256": sha(doc.content),
                "verification": "HASH_VERIFIED",
                "limitations": ["Synthetic discovery only"],
            }
        ],
        discovery={
            "statistics_reference_id": doc.reference_id,
            "searches_count": 12,
            "period_start_utc": stats["period_start_utc"],
            "period_end_utc": stats["period_end_utc"],
        },
    )
    host = d["controller"]
    raw = canonical(value).encode()
    admission = host.admit(raw, (doc,), origin_key="operator_flow2_fixture")
    assert admission == binding(host.journal.request(req))
    assert host.admit(raw, (doc,), origin_key="operator_flow2_fixture") == admission
    permit = host.journal.approve(
        req, "RESEARCH", binding(host.journal.request(req)), actor="fixture_operator"
    )
    result = host.research(req, permit, scenario=scenario)
    assert result["result"]["status"] == "COMPLETE", result
    assert host.journal.request(req)["flow"] == "FLOW2"
    assert host.research(req, permit, scenario=scenario)["result"] == result["result"]
    op = host.journal.operation(req, "RESEARCH")
    assert parse(op["receipt_json"])["observed_fake_calls"] == 1
    assert host.budget.attributable(req) == []
    with d["work"].queue.connection() as c:
        assert (
            c.execute("SELECT count(*) FROM agent_requests WHERE request_id=?", (req,)).fetchone()[
                0
            ]
            == 1
        )
        assert c.execute("SELECT count(*) FROM attempts").fetchone()[0] == 0
        assert c.execute("SELECT count(*) FROM audit_outbox").fetchone()[0] == 0
    if scenario == "none":
        assert result["result"]["hypothesis"]["status"] == "NO_HYPOTHESIS"
        assert host.close(req)["decision"] == "CLOSE"
    else:
        assert result["result"]["hypothesis"]["status"] == "HYPOTHESIS_PROPOSED"
        with pytest.raises(ValueError, match="EXPEDIENT_NOT_CLOSABLE"):
            host.close(req)
