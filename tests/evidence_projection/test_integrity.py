"""Full byte/reference commitment and bounded strict data tests (no providers)."""

from copy import deepcopy

import pytest

from trading_lab_agents.context import ResearchError
from trading_lab_agents.designer_models import strict_json
from trading_lab_agents.validator_evidence import (
    PreparedAudit,
    ScientificHistoryConflict,
    reconcile_scientific_histories,
)
from trading_lab_agents.verified_audit_models import (
    AuditEvidenceIndex,
    VerificationLimits,
    VerifiedAuditProjection,
)
from trading_lab_agents.verified_audit_transform import transform
from trading_lab_catalog.verification import parse, sha
from trading_lab_orchestration.agent_evidence_projection import (
    HostVerifiedAuditProjection,
    bounded_value,
    document_index,
)
from trading_lab_orchestration.contracts import canonical


def source_data(source):
    bundle = parse(source._bundle)
    return (
        source.verdict(),
        bytes.fromhex(bundle["verdict_hex"]),
        {k: bytes.fromhex(v) for k, v in bundle["documents"].items()},
    )


def test_e01_original_verdict_bytes_are_not_reserialized(verified):
    _, source = verified
    v, raw, docs = source_data(source)
    index, total = document_index(v, raw, docs, VerificationLimits())
    assert sha(raw) == source.projection().body.original_verdict_sha256
    assert index.audit_verdict_sha256 == sha(raw)
    assert total == sum(len(b) for b in docs.values())
    assert len(raw) > 65536


def test_e02_all_logical_references_committed(verified):
    _, source = verified
    v, raw, docs = source_data(source)
    index, _ = document_index(v, raw, docs, VerificationLimits())
    assert {i.reference_key for i in index.entries} == set(v.references)
    assert len(index.entries) == source.projection().body.evidence_reference_count
    assert len(index.entries) > 300
    assert (
        sha(canonical(index.model_dump(mode="json")).encode())
        == source.projection().body.evidence_index_sha256
    )


@pytest.mark.parametrize(
    "mutation,code",
    [
        ("missing", "PRIVATE_DOCUMENT_SET_MISMATCH"),
        ("extra", "PRIVATE_DOCUMENT_SET_MISMATCH"),
        ("altered", "PRIVATE_DOCUMENT_HASH_MISMATCH"),
    ],
)
def test_e03_e04_e05_exact_document_set_and_bytes(verified, mutation, code):
    _, source = verified
    v, raw, docs = source_data(source)
    if mutation == "missing":
        docs.pop(next(iter(docs)))
    elif mutation == "extra":
        docs["undeclared"] = b"extra"
    else:
        docs[next(iter(docs))] += b"altered"
    with pytest.raises(ResearchError, match=code):
        document_index(v, raw, docs, VerificationLimits())


def test_e06_aliases_retain_distinct_logical_entries(verified):
    _, source = verified
    v, raw, docs = source_data(source)
    index, _ = document_index(v, raw, docs, VerificationLimits())
    assert len({e.document_sha256 for e in index.entries}) < len(index.entries)
    entry = index.entries[0].model_dump()
    with pytest.raises(ValueError):
        AuditEvidenceIndex.model_validate(
            {"domain": index.domain, "audit_verdict_sha256": sha(raw), "entries": [entry, entry]}
        )


@pytest.mark.parametrize(
    "kind,expected",
    [
        ("anchor", "AUDIT_RUN_ANCHOR_MISMATCH"),
        ("metric", "METRIC_CONTRADICTION"),
        ("configuration", "AUDIT_CONFIGURATION_PIN_MISMATCH"),
    ],
)
def test_e07_e08_e12_shared_primary_gates(verified, kind, expected):
    _, source = verified
    v, raw, docs = source_data(source)
    # The actual frozen graph is recovered through the same read-only profile.
    owner = source._owner
    from trading_lab_catalog.read_api import CatalogReader

    graph = (
        CatalogReader(owner.catalogue)
        .for_profile("auditor")
        .query("get_run_details", run_id=v.run_id)["items"][0]
    )
    if kind == "anchor":
        graph["run"]["evidence_sha256"] = "0" * 64
    elif kind == "metric":
        graph["case_results"][0]["trades"] += 1
    else:
        graph["experiment"]["configuration_sha256"] = "0" * 64
    saved = {
        "expected_sha256": sha(raw),
        "run_evidence_key": "execution_receipt",
        "case_bindings": {
            r["backtest_id"]: r["backtest_id"] for r in v.observations["native_results"]
        },
        "manifest_identity_verified": True,
        "history_scope": "HypothesisManifest.novelty/1.0",
    }
    with pytest.raises(ResearchError) as exc:
        PreparedAudit.validate_captured(saved, v, graph, documents=docs)
    assert exc.value.code == expected


def test_e09_projection_identity_cannot_be_replaced(verified):
    _, source = verified
    value = source.projection().model_dump(mode="json")
    value["body"]["primary"]["manifest_identity"]["hypothesis_manifest_sha256"] = "0" * 64
    with pytest.raises(ValueError, match="identity mismatch"):
        strict_json(canonical(value).encode(), VerifiedAuditProjection)


def test_e10_multisource_same_manifest_counters_conflict(verified):
    _, source = verified
    a = deepcopy(source.projection().body.primary)
    b = deepcopy(a)
    b["reference_id"] = "audit." + "0" * 64
    for f in ("known_searches", "known_variants"):
        a["scientific_history"]["search_history"][f] = 12
        b["scientific_history"]["search_history"][f] = 0
        for member in (a, b):
            if f not in member["scientific_history"]["search_history"]["fields_present"]:
                member["scientific_history"]["search_history"]["fields_present"].append(f)
    with pytest.raises(ScientificHistoryConflict):
        reconcile_scientific_histories([a, b], source.projection().body.checkpoint)


def test_e11_e19_history_and_transform_provenance(verified):
    _, source = verified
    body = source.projection().body
    private = parse(source._bundle)
    origins = private["coverage"]
    assert sha(canonical(origins).encode()) == body.coverage_sha256
    original = source.verdict().observations["selection_history"]["robustness_plan"]
    normalized = body.primary["scientific_history"]["selection_history"]["robustness_plan"]
    assert normalized["original_value_sha256"] == sha(original.encode())
    assert any(
        o["segments"] == ["observations", "selection_history"] and o["rule"] == "HISTORY"
        for o in origins
    )
    assert any(o["rule"] == "TYPED_SEMANTIC" for o in origins)


def test_e14_e15_scenarios_and_unknown_metrics_not_reconstructed(verified):
    _, source = verified
    p = source.projection().body
    assert {r["scenario"] for r in p.cases} == {"BASE"}
    for row in p.cases:
        assert row["trades"] == 0
        assert row["profit_factor"] is None
        assert row["metrics"]["sharpe"] is None
    assert p.primary["verdict"] == "NO_DECISION"


@pytest.mark.parametrize(
    "token", [None, True, "SOURCE_AUDITED", {"artifact_role": "HOST_VERIFIED"}]
)
def test_e16_host_capability_cannot_be_constructed_from_json(token):
    with pytest.raises(TypeError, match="HOST_VERIFIER_FACTORY_REQUIRED"):
        HostVerifiedAuditProjection(token, None, None, None, None, None, None, None)


def test_e17_coverage_inventory_accounts_for_all_original_fields(verified):
    _, source = verified
    full = source.verdict().model_dump(mode="json")
    coverage = parse(source._bundle)["coverage"]
    assert {tuple(e["segments"]) for e in coverage} >= {
        *((k,) for k in full),
        *(("observations", k) for k in full["observations"]),
    }
    assert len(coverage) == source.projection().body.coverage_count


@pytest.mark.parametrize(
    "mutation,code",
    [
        ("unknown", "PROJECTION_UNKNOWN_OBSERVATION"),
        ("semantic", "PROJECTION_SEMANTIC_FORMAT_UNSUPPORTED"),
        ("private", "PROJECTION_PRIVATE_MATERIAL"),
    ],
)
def test_e18_e21_e22_material_unknown_or_private_fails_closed(verified, mutation, code):
    d, source = verified
    v = source.verdict()
    primary = deepcopy(source.projection().body.primary)
    if mutation == "unknown":
        v.observations["unmapped_material_evidence"] = {"selection_bias": True}
    elif mutation == "semantic":
        primary["scientific_history"]["selection_history"]["robustness_plan"] = (
            '{"semantic_version":"UNKNOWN"}'
        )
    else:
        primary["limitations"].append(r"C:\private\credential.json")
        primary["scientific_history"]["selection_history"]["robustness_plan"] = None
    from trading_lab_orchestration.protocol_compatibility import load

    record, _ = load(d["work"].queue, d["ref"])
    with pytest.raises(ResearchError, match=code):
        transform(v, primary, d["spec"], record.model_dump(mode="json"))


def test_e20_known_semantic_format_is_typed_and_original_is_committed(verified):
    _, source = verified
    value = source.projection().body.primary["scientific_history"]["selection_history"][
        "robustness_plan"
    ]
    assert value["representation"] == "TLAgents.semantic-value/1.0"
    assert value["declared"]["selection_segment"] == "TRAIN"
    assert value["scientific_data"]["cost_scenarios"]


@pytest.mark.parametrize(
    "field,value",
    [
        ("verdict_bytes", 0),
        ("references", 1001),
        ("document_bytes", 2097153),
        ("total_bytes", 16777217),
        ("depth", 25),
        ("depth", True),
    ],
)
def test_explicit_resource_caps_cannot_be_relaxed(field, value):
    with pytest.raises(ValueError):
        VerificationLimits.model_validate({field: value})


@pytest.mark.parametrize(
    "raw", [b'{"a":1,"a":2}', b'{"x":NaN}', b'{"x":Infinity}', b'{"x":-Infinity}']
)
def test_duplicate_and_nonfinite_private_json_is_rejected(raw):
    with pytest.raises(ValueError):
        bounded_value(raw, 1024, 24)


def test_depth_and_document_limits_are_enforced(verified):
    _, source = verified
    v, raw, docs = source_data(source)
    with pytest.raises(ResearchError, match="DEPTH_LIMIT"):
        bounded_value(b'{"x":' + b"[" * 25 + b"0" + b"]" * 25 + b"}", 1024, 24)
    with pytest.raises(ResearchError, match="PRIVATE_DOCUMENT_LIMIT"):
        document_index(v, raw, docs, VerificationLimits(document_bytes=10))
    with pytest.raises(ResearchError, match="RESOURCE_LIMIT"):
        document_index(v, raw, docs, VerificationLimits(total_bytes=10))


def test_host_capability_is_immutable(verified):
    _, source = verified
    with pytest.raises(AttributeError):
        source._raw = b"forged"


def test_e02_exactly_342_logical_entries_in_independent_index_unit_fixture():
    """Index-only fixture, never a registered audit or provider-admissible source."""
    from trading_lab_orchestration.audit_contracts import AuditVerdict, EvidenceRef, Gate

    documents = {"logical_" + str(i).zfill(4): b"{}" for i in range(342)}
    references = {
        k: EvidenceRef(path="unresolved_unit_fixture_" + k, sha256=sha(v))
        for k, v in documents.items()
    }
    verdict = AuditVerdict(
        audit_id="unit_audit",
        audit_task_id="unit_task",
        task_id="unit_task",
        candidate_id="unit_candidate",
        implementation_id="unit_implementation",
        execution_id="unit_execution",
        experiment_id="unit_experiment",
        run_id="unit_run",
        effective_review_mode="DETERMINISTIC_ONLY",
        audit_timestamp_utc="2026-01-01T00:00:00Z",
        audit_status="COMPLETED_WITH_LIMITATIONS",
        gates={
            k: Gate(
                status=status,
                findings=["Synthetic index unit fixture only"],
                references=list(documents),
            )
            for k, status in {
                "A": "INTEGRITY_OK",
                "B": "DESIGN_LIMITED",
                "C": "INSUFFICIENT_EVIDENCE",
                "D": "NOT_READY",
            }.items()
        },
        auditor_verdict="NO_DECISION",
        original_classifications=[],
        observations={},
        references=references,
        blockers=[],
        uncertainties=["Not a registered or accredited scientific source"],
        recommended_next_test="Unit index test only",
        scope_of_verification=["Logical index construction only"],
    )
    raw = canonical(verdict.model_dump(mode="json")).encode()
    index, total = document_index(verdict, raw, documents, VerificationLimits())
    assert len(index.entries) == 342 and len({e.reference_key for e in index.entries}) == 342
    assert total == 684
    assert len({e.document_sha256 for e in index.entries}) == 1
    assert index.audit_verdict_sha256 == sha(raw)
