"""Persisted offline milestones with the same host, journal and canonical ledger."""

import sqlite3
from datetime import UTC, datetime, timedelta
from multiprocessing import get_context

import pytest

from trading_lab_agents.context import CatalogContext, ContextLimits
from trading_lab_agents.openai_researcher import response_schema
from trading_lab_agents.researcher import SYSTEM_INSTRUCTIONS
from trading_lab_catalog.verification import parse, sha
from trading_lab_orchestration.admission_copy import migrate_disposable_copy
from trading_lab_orchestration.agent_store import AgentJournal, SimulationWorkspace
from trading_lab_orchestration.audit_model import Budget
from trading_lab_orchestration.contracts import canonical
from trading_lab_orchestration.real_cost import calculate
from trading_lab_orchestration.real_permits import (
    CountOnlyPermit,
    CountProof,
    GenerateOncePermit,
    RealCostBound,
    ServiceBinding,
    SlotBinding,
    check_selected_segment,
)
from trading_lab_orchestration.research_budget_guard import copy_binding
from trading_lab_orchestration.research_openai import require_real_research_admission


def wire(value):
    return canonical(value).encode()


def ref(name, raw):
    return dict(
        record_id=name,
        sha256=sha(raw),
        bytes=len(raw),
        encoding="UTF-8",
        media_type="application/json",
    )


def clock(seconds=0):
    return (datetime.now(UTC) + timedelta(seconds=seconds)).strftime("%Y-%m-%dT%H:%M:%SZ")


def approve_doc(data, cls):
    digest = sha(wire(data))
    record = dict(
        mode="OFFLINE_ONLY",
        actor="operator",
        action=data["permit_id"],
        record="approval",
        approved_sha=digest,
    )
    return cls.model_validate(
        dict(
            data,
            operator_approval=dict(
                actor_id="operator",
                action_id=data["permit_id"],
                authorization_record_ref="approval",
                authorization_record_sha256=sha(wire(record)),
                approved_permit_sha256=digest,
                authorized_at_utc=clock(),
            ),
        )
    )


class Fixture:
    def __init__(self, setup, tmp, *, controller_factory=None):
        self.work = migrate_disposable_copy(setup["work"], tmp / "copy")
        self.host = AgentJournal(self.work).offline_admission()
        self.req = setup["request_id"]
        self.slot = SlotBinding(
            request_id=self.req,
            origin_key="operator_event_001",
            stage="RESEARCH",
            revision=1,
            slot_key=sha(wire(["TLAgents.coordination/1.1", self.req, "RESEARCH", 1])),
            agent_id="quant_researcher_v1",
        )
        self.records = {}
        request, raw, payload = setup["controller"]._request(self.req)
        catalogue = (
            CatalogContext(
                setup["catalog"][0].path,
                fixture_root=setup["work"].root,
                limits=ContextLimits(max_pages=1),
            )
            .capture(request)
            .payload()
        )
        sources = payload["source_projection"]
        context = dict(
            request=parse(raw),
            documents=sources,
            catalogue=catalogue,
            instructions=SYSTEM_INSTRUCTIONS,
            namespace="TLAgents",
            mode="SIMULATED",
            tools=[],
            agent_id="quant_researcher_v1",
            instructions_version="TLAgents.researcher/1.0",
        )

        def put(name, value):
            self.records[name] = wire(value)
            return ref(name, wire(value))

        science = dict(
            research_request_ref=ref("request", raw),
            source_set_ref=put("sources", sources),
            catalogue_capture_ref=put("catalogue", catalogue),
            context_ref=put("context", context),
            checkpoint_ref=put("checkpoint", catalogue["checkpoint"]),
            checkpoint_sha256=sha(wire(catalogue["checkpoint"])),
            instructions_ref=put("instructions", SYSTEM_INSTRUCTIONS),
            schema_ref=put("schema", response_schema()),
        )
        self.records["request"] = raw
        service = dict(
            organization_id="org",
            project_id="project",
            service_account_id="account",
            api_key_id="key-id",
        )
        self.service = ServiceBinding(
            **service,
            service_attestation_ref="service",
            service_attestation_sha256=put("service", dict(mode="OFFLINE_ONLY", **service))[
                "sha256"
            ],
        )
        model = "gpt-5.4-mini-2026-03-17"
        count = dict(
            model=model,
            instructions=SYSTEM_INSTRUCTIONS,
            input=canonical(context),
            text={
                "format": {
                    "type": "json_schema",
                    "name": "research_hypothesis",
                    "strict": True,
                    "schema": response_schema(),
                }
            },
            reasoning={"effort": "none"},
            tools=[],
        )
        body = dict(
            count,
            max_output_tokens=1200,
            store=False,
            stream=False,
            service_tier="default",
            truncation="disabled",
            background=False,
        )
        inf = dict(
            provider="openai",
            model_id=model,
            model_snapshot=model,
            model_profile_id="mini",
            model_profile_version="v1",
            model_profile_sha256=put(
                "mini",
                dict(
                    mode="OFFLINE_ONLY",
                    version="v1",
                    snapshot=model,
                    tier="default",
                    reasoning="none",
                ),
            )["sha256"],
            adapter_protocol="TLAgents.openai-real-research/1.0",
            response_contract="ResearchHypothesis/1.0",
            parser_profile_id="strict",
            parser_profile_version="v1",
            parser_profile_sha256=put(
                "strict",
                dict(
                    mode="OFFLINE_ONLY",
                    version="v1",
                    adapter="TLAgents.openai-researcher/1.1",
                    contract="ResearchHypothesis/1.0",
                ),
            )["sha256"],
            body_ref=put("body", body),
            count_request_ref=put("count", count),
            mapping_rule="TLAgents.CountProjection/1.0",
        )
        if controller_factory is not None:
            self.controller = controller_factory(self.work)
            self.slot, science, inf, records = self.controller.prepare_biphasic_research(
                self.req, max_output_tokens=1200
            )
            self.records.update(records)
        self.common = dict(
            namespace="TLAgents",
            schema_version="1.0",
            admission_policy="TLAgents.RealResearchAdmission/1.1",
            slot=self.slot.model_dump(),
            scientific=science,
            inference=inf,
            service=self.service.model_dump(),
            downstream_effects=[],
            real_dispatch_gate="B4_B5_SEPARATE_AUTHORIZATION_REQUIRED",
        )
        self.limits = dict(
            automatic_retries=0,
            timeout_seconds=30,
            host_deadline_seconds=60,
            response_bytes_max=65536,
        )
        self.consents = {}
        for phase, field in (("COUNT_ONLY", "count_request_ref"), ("GENERATE_ONCE", "body_ref")):
            record = inf[field]
            evidence = self.evidence(
                phase,
                dict(
                    mode="OFFLINE_ONLY",
                    purpose=phase,
                    body_sha=record["sha256"],
                    service_sha=self.service.digest(),
                ),
            )
            self.consents[phase] = dict(
                purpose=phase, transmitted_records=[record], consent_evidence_ref=evidence
            )
        path = "/v1/responses/input_tokens"
        zero = self.evidence(
            "COUNT_ZERO_COST_ATTESTATION",
            dict(
                mode="OFFLINE_ONLY",
                total_cents=0,
                endpoint=path,
                service_sha=self.service.digest(),
                snapshot=model,
            ),
        )
        self.count = approve_doc(
            dict(
                self.common,
                contract_kind="CountOnlyPermit",
                permit_id="count",
                limits=dict(self.limits, count_invocations=1, generate_invocations=0),
                validity=dict(issued_at_utc=clock(-10), expires_at_utc=clock(1100)),
                endpoint=dict(method="POST", origin="https://api.openai.com", path=path),
                consent=self.consents["COUNT_ONLY"],
                allowed_transport="HOST_ADMITTED_COUNT_TLS_V1",
                zero_cost_evidence=zero,
            ),
            CountOnlyPermit,
        )
        self.host.freeze(self.slot, self.records)

    def evidence(self, key, value):
        self.records[key] = wire(value)
        return dict(
            record_id=key,
            sha256=sha(wire(value)),
            evidence_kind=key,
            valid_from_utc=clock(-20),
            expires_at_utc=clock(1500),
        )

    def start_count(self):
        self.host.approve(self.count, actor="operator")
        return self.host.count_intent("count")

    def prepare_generation(self):
        intent = self.start_count()
        with self.work.queue.connection() as c:
            event, _ = self.host.read_event(c, self.slot, "COUNT_INTENT")
        p = self.count
        inf = p.inference
        raw = wire(dict(object="response.input_tokens", input_tokens=4000))
        proof = CountProof(
            slot_key=self.slot.slot_key,
            count_permit_ref="count",
            count_permit_sha256=p.digest(),
            count_intent_event_id=intent,
            count_intent_sha256=event["payload_sha"],
            generation_body_ref=inf.body_ref,
            generation_body_sha256=inf.body_ref.sha256,
            count_request_ref=inf.count_request_ref,
            count_request_sha256=inf.count_request_ref.sha256,
            mapping_rule=inf.mapping_rule,
            service_binding_sha=self.service.digest(),
            requested_snapshot=inf.model_id,
            model_basis="PINNED_REQUEST_NO_MODEL_ECHO",
            response_object="response.input_tokens",
            input_tokens=4000,
            safe_response_ref=ref("response", raw),
            safe_response_sha256=sha(raw),
            provider_request_id=None,
            received_at_utc=clock(),
            proof_expires_utc=clock(800),
            validation_profile="CountProof/1.0",
            zero_cost_evidence_sha=p.zero_cost_evidence.sha256,
            validated_by_host_record_ref=event["event_key"],
        )
        result = self.host.count_valid("count", proof, raw)
        with self.work.queue.connection() as c:
            event, _ = self.host.read_event(c, self.slot, "COUNT_VALID")
        return self.generation_for(proof, result, event["event_key"])

    def generation_for(self, proof, result, event_key):
        p = self.count
        inf = p.inference
        inputs = dict(
            N_in=4000,
            N_out=1200,
            P_in="1",
            P_out="5",
            U_extra="0",
            M_region="1",
            M_service="1",
            F_max="1",
            T_max="1",
            E_fee="0.04",
        )
        calc = calculate(inputs)
        self.billing_baseline = dict(
            contract="TLAgents.OfflineBillingBaseline/1.0",
            scope=dict(
                workspace_binding=copy_binding(self.work),
                organization_id=self.service.organization_id,
                project_id=self.service.project_id,
                service_account_id=self.service.service_account_id,
                model_snapshot=inf.model_snapshot,
                service_tier="default",
                exclusive_project=True,
            ),
            snapshot=dict(
                captured_at_utc=clock(-1),
                usage=dict(
                    requests=0,
                    input_tokens=0,
                    output_tokens=0,
                    cached_input_tokens=0,
                    cache_write_tokens=0,
                ),
                costs=[],
            ),
        )
        self.records = {}
        refs = {
            k: self.evidence(
                k,
                dict(
                    mode="OFFLINE_ONLY",
                    kind=k,
                    math_inputs_sha256=calc["math_inputs_sha256"],
                    workspace=self.work.identity,
                    **(
                        {"billing_baseline": self.billing_baseline}
                        if k == "billing_baseline_ref"
                        else {}
                    ),
                    **(
                        {
                            "segments": [
                                dict(
                                    segment_id="small",
                                    through_input_tokens=3999,
                                    P_in="0.1",
                                    P_out="1",
                                ),
                                dict(
                                    segment_id="standard",
                                    through_input_tokens=4000,
                                    P_in="1",
                                    P_out="5",
                                ),
                            ]
                        }
                        if k == "tariff_profile_ref"
                        else {}
                    ),
                ),
            )
            for k in (
                "tariff_profile_ref",
                "FX_evidence_ref",
                "tax_evidence_ref",
                "fee_evidence_ref",
                "ledger_binding_ref",
                "investigation_limit_ref",
                "global_policy_ref",
                "billing_baseline_ref",
            )
        }
        self.host.economic_records(self.slot, self.records)
        bound = RealCostBound(
            contract="RealCostBound/1.0",
            algorithm="TLAgents.ExactRealCostBound/1.0",
            math_domain="D1",
            inputs=inputs,
            units="USD_PER_MILLION_TOKENS;USD;EUR_PER_USD;EUR;EUR_CENTS",
            tariff_segment_id="standard",
            calculation=calc,
            economic_evidence=refs,
            body_sha256=inf.body_ref.sha256,
            count_proof_sha256=proof.digest(),
            service_binding_sha256=self.service.digest(),
        )
        gen = approve_doc(
            dict(
                self.common,
                contract_kind="GenerateOncePermit",
                permit_id="generate",
                count_parent=dict(
                    count_permit_ref="count",
                    count_permit_sha256=p.digest(),
                    count_intent_event_id=proof.count_intent_event_id,
                    count_proof_ref=event_key,
                    count_proof_sha256=proof.digest(),
                    count_result_event_id=result,
                    input_tokens=4000,
                    mapping_rule=inf.mapping_rule,
                ),
                limits=dict(
                    self.limits, count_invocations=0, generate_invocations=1, max_output_tokens=1200
                ),
                validity=dict(issued_at_utc=clock(-1), expires_at_utc=clock(500)),
                endpoint=dict(method="POST", origin="https://api.openai.com", path="/v1/responses"),
                consent=self.consents["GENERATE_ONCE"],
                allowed_transport="HOST_ADMITTED_GENERATE_TLS_V1",
                economic=dict(
                    exact_costbound_ref=bound.digest(),
                    exact_costbound_sha256=bound.digest(),
                    math_domain="D1",
                    algorithm=bound.algorithm,
                    required_reserved_cents=5,
                    operator_request_max_cents=5,
                    operator_execution_max_cents=5,
                    **refs,
                ),
            ),
            GenerateOncePermit,
        )
        self.generation_bound = bound
        self.generation_permit = gen
        return gen, bound

    def invoice(self, call_id, cents=3):
        """Independent, isolated Usage/Costs fixture for this one synthetic call."""
        if cents < 2:
            raise ValueError("FIXTURE_COST_RANGE")
        doc = dict(
            contract="TLAgents.OfflineBillingPair/1.0",
            kind="OFFLINE_BILLING_EVIDENCE",
            source="OFFLINE_FIXTURE_NOT_PROVIDER_BILLING",
            call_id=call_id,
            scope=self.billing_baseline["scope"],
            permit_sha=self.generation_permit.digest(),
            count_proof_sha=self.generation_bound.count_proof_sha256,
            bound_sha=self.generation_bound.digest(),
            baseline_sha=self.generation_permit.economic.billing_baseline_ref.sha256,
            posterior=dict(
                captured_at_utc=clock(),
                usage=dict(
                    requests=1,
                    input_tokens=100,
                    output_tokens=200,
                    cached_input_tokens=0,
                    cache_write_tokens=0,
                ),
                costs=[
                    dict(category="input_tokens", quantity=100, amount_usd="0.01", currency="USD"),
                    dict(
                        category="output_tokens",
                        quantity=200,
                        amount_usd=f"0.0{cents - 1}",
                        currency="USD",
                    ),
                ],
            ),
            fx_eur_per_usd="1",
            tax_multiplier="1",
            fee_eur="0",
        )
        return wire(doc)


@pytest.fixture
def case(setup, tmp_path):
    return Fixture(setup, tmp_path)


@pytest.mark.parametrize(
    ("field", "bad"),
    [
        ("schema_version", "1.1"),
        ("limits.count_invocations", True),
        ("limits.generate_invocations", 1),
        ("limits.automatic_retries", 1),
        ("endpoint.path", "/v1/responses"),
        ("service.project_id", "foreign"),
        ("scientific.schema_ref.sha256", "0" * 64),
        ("inference.model_id", "gpt-latest"),
        ("zero_cost_evidence.evidence_kind", "SYNTHETIC_QUOTE"),
        ("extra_flag", True),
        ("validity.expires_at_utc", "2000-01-01T00:00:00Z"),
    ],
)
def test_count_rejects_even_with_new_payload_digest(case, field, bad):
    payload = case.count.model_dump(exclude={"operator_approval"})
    target = payload
    names = field.split(".")
    for name in names[:-1]:
        target = target[name]
    target[names[-1]] = bad
    with pytest.raises(ValueError):
        permit = approve_doc(payload, CountOnlyPermit)
        case.host.approve(permit, actor="operator")
    with case.work.queue.connection() as c:
        assert (
            c.execute(
                "SELECT COUNT(*) FROM agent_permissions WHERE mode='OPENAI_REAL_ONCE'"
            ).fetchone()[0]
            == 0
        )


@pytest.mark.parametrize(
    "field", ["input_tokens", "count_proof_sha256", "count_result_event_id", "count_permit_ref"]
)
def test_generation_rejects_substituted_count(case, field):
    gen, _ = case.prepare_generation()
    payload = gen.model_dump(exclude={"operator_approval"})
    payload["count_parent"][field] = {
        "input_tokens": 3999,
        "count_proof_sha256": "a" * 64,
        "count_result_event_id": 1,
        "count_permit_ref": "foreign",
    }[field]
    with pytest.raises(ValueError):
        case.host.approve(approve_doc(payload, GenerateOncePermit), actor="operator")
    with case.work.ledger.connection() as c:
        assert c.execute("SELECT count(*) FROM api_calls").fetchone()[0] == 0


def test_wrong_actor_legacy_and_phase_methods(case):
    with pytest.raises(ValueError, match="WRONG_APPROVING_ACTOR"):
        case.host.approve(case.count, actor="other")
    with pytest.raises(ValueError):
        case.host.count_intent("not_issued")
    case.start_count()
    with pytest.raises(sqlite3.IntegrityError, match="TYPED_PHASE_REQUIRED"):
        case.host.journal.intent(case.req, "RESEARCH", b"premature")
    with pytest.raises(sqlite3.IntegrityError, match="TYPED_PHASE_REQUIRED"):
        case.host.journal.finish(case.req, "RESEARCH", {"status": "COMPLETE"}, {})


def test_typed_intents_and_durable_overrun(case, monkeypatch):
    gen, bound = case.prepare_generation()
    with pytest.raises(ValueError):
        case.host.reserve("generate", bound)
    with pytest.raises(ValueError, match="EXACT_BOUND_REQUIRED"):
        case.host.approve(gen, actor="operator")
    case.host.approve(gen, actor="operator", bound=bound)
    call = case.host.reserve("generate", bound)
    reopened = AgentJournal(
        SimulationWorkspace(case.work.root, admission_copy=True)
    ).offline_admission()
    with pytest.raises((ValueError, sqlite3.IntegrityError)):
        reopened.reserve("generate", bound)
    reopened.mark_financial_unknown(case.slot)
    budget = Budget(case.work.ledger)
    with pytest.raises(ValueError, match="UNKNOWN_API_SPEND"):
        budget.reserve("another", "other", 1)
    raw = case.invoice(call, cents=6)
    for _ in range(2):
        assert reopened.settle_fixture(case.slot, raw, sha(raw)) == "REAL_COST_BOUND_EXCEEDED"
    with pytest.raises(sqlite3.IntegrityError, match="REAL_COST_BOUND_EXCEEDED"):
        budget.reserve("legacy", "other", 1)
    monkeypatch.setattr(Budget, "month", staticmethod(lambda: "2099-12"))
    budget.open_month(0, "disposable future month")
    with pytest.raises(sqlite3.IntegrityError, match="REAL_COST_BOUND_EXCEEDED"):
        budget.reserve("different-agent", "new-month", 1)
    with case.work.ledger.connection() as c:
        row = c.execute("SELECT * FROM api_calls").fetchone()
        assert (row["status"], row["actual_cents"], row["reserved_cents"]) == ("SETTLED", 6, 5)
        assert parse(row["provenance"])["original_hex"] == raw.hex()
    with case.work.queue.connection() as c:
        assert c.execute("SELECT count(*) FROM agent_operations").fetchone()[0] == 1
        assert c.execute("PRAGMA foreign_key_check").fetchall() == []
    with pytest.raises(ValueError, match="REAL_RESEARCH_BLOCKED"):
        require_real_research_admission()


def test_overrun_keeps_prior_obligations_reconcilable(case):
    permit, bound = case.prepare_generation()
    case.host.approve(permit, actor="operator", bound=bound)
    call = case.host.reserve("generate", bound)
    case.host.mark_financial_unknown(case.slot)
    # Import an outstanding legacy obligation into this disposable test only.
    # Normal reservation correctly refuses to create it with another charge pending.
    with case.work.ledger.transaction() as conn:
        conn.execute(
            """INSERT INTO api_calls(call_id,month,provider,purpose,reserved_cents,
            status,created_at_utc,provenance) VALUES('prior',?,'legacy','old obligation',2,
            'UNKNOWN',?,'prior evidence')""",
            (Budget.month(), clock(-30)),
        )
    raw = case.invoice(call, cents=6)
    assert case.host.settle_fixture(case.slot, raw, sha(raw)) == "REAL_COST_BOUND_EXCEEDED"
    budget = Budget(case.work.ledger)
    assert budget.settle("prior", 1, "verified offline invoice", expected_unknown="prior evidence")
    with pytest.raises(sqlite3.IntegrityError, match="REAL_COST_BOUND_EXCEEDED"):
        budget.reserve("legacy", "new", 1)


def test_interrupted_ledger_binding_cannot_resume_generation(case, monkeypatch):
    permit, bound = case.prepare_generation()
    case.host.approve(permit, actor="operator", bound=bound)

    def interrupt(ref):
        raise KeyboardInterrupt

    monkeypatch.setattr(case.host, "_record_generate_intent", interrupt)
    with pytest.raises(KeyboardInterrupt):
        case.host.reserve("generate", bound)
    reopened = AgentJournal(
        SimulationWorkspace(case.work.root, admission_copy=True)
    ).offline_admission()
    with pytest.raises(sqlite3.IntegrityError):
        reopened.reserve("generate", bound)
    with case.work.ledger.connection() as conn:
        assert [
            tuple(row) for row in conn.execute("SELECT status,actual_cents FROM api_calls")
        ] == [("RESERVED", None)]
    with case.work.queue.connection() as conn:
        assert conn.execute("SELECT status FROM agent_operations").fetchone()[0] == "RESERVED"
        assert (
            conn.execute(
                "SELECT count(*) FROM agent_events WHERE event_kind='GENERATE_INTENT'"
            ).fetchone()[0]
            == 0
        )


def test_count_uncertain_no_reissue(case):
    case.start_count()
    case.host.count_uncertain(case.slot)
    with pytest.raises(sqlite3.IntegrityError):
        case.host.count_intent("count")
    with case.work.ledger.connection() as c:
        assert c.execute("SELECT count(*) FROM api_calls").fetchone()[0] == 0


def test_wrong_actor_and_wire_contract(case):
    with pytest.raises(ValueError):
        case.host.approve(case.count, actor="other")
    with pytest.raises(ValueError):
        case.host.approve(case.count.model_dump(), actor="operator")
    for patch in (
        {"extra": False},
        {"limits": dict(case.count.limits.model_dump(), count_invocations=True)},
        {"contract_kind": "GenerateOncePermit"},
    ):
        with pytest.raises(ValueError):
            CountOnlyPermit.decode(wire(case.count.model_dump() | patch))


def test_migration_rollback_and_legacy_receipt(tmp_path):
    old = SimulationWorkspace.create(tmp_path / "source")
    journal = AgentJournal(old)
    digest = journal.admit("request", "origin", {"source": "fixture"})
    perm = journal.approve("request", "RESEARCH", digest, actor="operator")
    journal.reserve("request", "RESEARCH", {}, perm, digest)
    journal.finish("request", "RESEARCH", {"status": "COMPLETE"}, {"evidence": "old"})
    before = journal.operation("request", "RESEARCH")

    def interrupt():
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        migrate_disposable_copy(old, tmp_path / "rollback", fault=interrupt)
    recovered = SimulationWorkspace(tmp_path / "rollback")
    assert AgentJournal(recovered).operation("request", "RESEARCH") == before
    new = migrate_disposable_copy(old, tmp_path / "new")
    with pytest.raises(ValueError, match="EXTENSION_UNKNOWN"):
        SimulationWorkspace(new.root)
    assert AgentJournal(new).operation("request", "RESEARCH") == before
    with new.queue.connection() as c:
        assert c.execute("PRAGMA user_version").fetchone()[0] == 7
        assert c.execute("PRAGMA foreign_key_check").fetchall() == []
        journal.permission(c, perm, "request", "RESEARCH", digest)


def test_interrupted_second_database_migration_is_closed(tmp_path, monkeypatch):
    from trading_lab_orchestration import research_budget_guard

    source = SimulationWorkspace.create(tmp_path / "source")
    destination = tmp_path / "interrupted"

    def interrupt(conn, binding):
        conn.execute("ALTER TABLE api_calls ADD COLUMN never_committed TEXT")
        raise KeyboardInterrupt

    monkeypatch.setattr(research_budget_guard, "install_guards", interrupt)
    with pytest.raises(KeyboardInterrupt):
        migrate_disposable_copy(source, destination)
    with pytest.raises(ValueError, match="EXTENSION_UNKNOWN"):
        SimulationWorkspace(destination)
    with pytest.raises(ValueError, match="ADMISSION_COPY_INCOMPLETE"):
        SimulationWorkspace(destination, admission_copy=True)
    with source.ledger.connection() as conn:
        assert "never_committed" not in {r[1] for r in conn.execute("PRAGMA table_info(api_calls)")}
    assert SimulationWorkspace(source.root).identity == source.identity


def test_tariff_segments_use_exact_inclusive_threshold(case):
    _, original = case.prepare_generation()
    segments = [
        dict(segment_id="small", through_input_tokens=3999, P_in="0.1", P_out="0.1"),
        dict(segment_id="standard", through_input_tokens=4000, P_in="1", P_out="5"),
    ]
    for tokens, index, expected in ((3999, 0, 1), (4000, 1, 2)):
        segment = segments[index]
        inputs = dict(
            original.inputs,
            N_in=tokens,
            P_in=segment["P_in"],
            P_out=segment["P_out"],
            E_fee="0.005",
        )
        bound = RealCostBound.model_validate(
            dict(
                original.model_dump(),
                inputs=inputs,
                calculation=calculate(inputs),
                tariff_segment_id=segment["segment_id"],
            )
        )
        assert bound.calculation["R_cents"] == expected
        check_selected_segment(segments, bound)
        with pytest.raises(ValueError, match="AMBIGUOUS_TARIFF_SEGMENT"):
            check_selected_segment(segments[::-1], bound)
    with pytest.raises(ValueError, match="TARIFF_SEGMENT_MISMATCH"):
        check_selected_segment(segments[:1], bound)


def test_other_migrated_ledger_cannot_supply_balance(case, tmp_path):
    source = SimulationWorkspace.create(tmp_path / "other-source")
    other = migrate_disposable_copy(source, tmp_path / "other")
    permit, bound = case.prepare_generation()
    case.host.approve(permit, actor="operator", bound=bound)
    with other.ledger.connection() as old, case.work.ledger.connection() as dest:
        old.backup(dest)
    with pytest.raises(ValueError, match="ADMISSION_COPY_IDENTITY_MISMATCH"):
        case.host.reserve("generate", bound)
    with case.work.ledger.connection() as conn:
        assert conn.execute("SELECT COUNT(*) FROM api_calls").fetchone()[0] == 0


def test_bound_cannot_spend_preventive_margin(case):
    permit, bound = case.prepare_generation()
    case.host.approve(permit, actor="operator", bound=bound)
    budget = Budget(case.work.ledger)
    prior = budget.reserve("legacy", "prior-disposable-expense", 1600)
    budget.settle(prior, 1600, "offline evidence")
    with pytest.raises(ValueError, match="INSUFFICIENT_ORDINARY_BUDGET"):
        case.host.reserve("generate", bound)


@pytest.mark.parametrize("inner_context", [False, True])
def test_decoded_private_record_never_reaches_journal(case, inner_context):
    from pydantic import SecretStr

    marker = "fixture-secret"
    host = case.host.journal.offline_admission(known_credentials=(SecretStr(marker),))
    payload = rb'{"value":"\u0066ixture-secret"}'
    assert marker.encode() not in payload and parse(payload)["value"] == marker
    if inner_context:
        payload = wire({"model": "offline", "input": payload.decode()})

    def events():
        with case.work.queue.connection() as conn:
            return [
                tuple(row)
                for row in conn.execute(
                    "SELECT event_id,payload,payload_sha FROM agent_events ORDER BY event_id"
                )
            ]

    original = events()
    with pytest.raises(ValueError, match="PRIVATE_ADMISSION_VALUE") as error:
        host.freeze(case.slot, {"untrusted": payload})
    assert marker not in str(error.value)
    saved = events()
    assert saved == original
    assert all(marker not in raw and "untrusted" not in parse(raw) for _, raw, _ in saved)


def reserve_worker(root, barrier, pipe, document):
    workspace = SimulationWorkspace(root, admission_copy=True)
    barrier.wait(timeout=20)
    try:
        if document is None:
            Budget(workspace.ledger).reserve("legacy", "concurrent", 1)
        else:
            admission = AgentJournal(workspace).offline_admission()
            admission.reserve("generate", RealCostBound.decode(document))
    except (ValueError, sqlite3.IntegrityError) as exc:
        pipe.send(str(exc))
    else:
        pipe.send("RESERVED")


def race(workspace, document=None):
    ctx = get_context("spawn")
    barrier = ctx.Barrier(2)
    receivers = []
    workers = []
    for _ in range(2):
        receiver, sender = ctx.Pipe(duplex=False)
        proc = ctx.Process(target=reserve_worker, args=(workspace.root, barrier, sender, document))
        proc.start()
        workers.append(proc)
        receivers.append(receiver)
    for proc in workers:
        proc.join(30)
        assert proc.exitcode == 0
    return [r.recv() for r in receivers]


def test_two_processes_one_global_reservation(tmp_path):
    old = SimulationWorkspace.create(tmp_path / "source")
    Budget(old.ledger).open_month(0, "Offline baseline")
    new = migrate_disposable_copy(old, tmp_path / "copy")
    values = race(new)
    assert values.count("RESERVED") == 1 and any("UNKNOWN_API_SPEND" in s for s in values)


def test_two_processes_consume_one_generation_permit(case):
    permit, bound = case.prepare_generation()
    case.host.approve(permit, actor="operator", bound=bound)
    values = race(case.work, bound.wire())
    assert values.count("RESERVED") == 1
    assert any("OS lock" in s or "UNIQUE constraint" in s for s in values)
    with case.work.ledger.connection() as conn:
        assert [
            tuple(r)
            for r in conn.execute("SELECT status,reserved_cents,actual_cents FROM api_calls")
        ] == [("RESERVED", 5, None)]
    with case.work.queue.connection() as conn:
        assert conn.execute("SELECT COUNT(*) FROM agent_operations").fetchone()[0] == 1
        assert (
            conn.execute(
                "SELECT COUNT(*) FROM agent_events WHERE event_kind='GENERATE_INTENT'"
            ).fetchone()[0]
            == 1
        )
