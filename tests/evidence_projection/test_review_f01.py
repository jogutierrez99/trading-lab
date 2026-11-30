"""F01: real sealed inputs, closed material schemas and mandatory response witnesses."""

from contextlib import ExitStack
from copy import deepcopy
from pathlib import Path

import pytest

from tests.evidence_projection.conftest import coherent as coherent
from tests.evidence_projection.conftest import coherent_case
from tests.evidence_projection.conftest import verified as verified
from trading_lab_agents.context import ResearchError
from trading_lab_agents.receipts import ReceiptBook
from trading_lab_agents.validator import QuantValidator
from trading_lab_agents.validator_context import ValidatorContext
from trading_lab_agents.validator_models import ValidationRequest
from trading_lab_agents.validator_provider import FakeValidatorProvider
from trading_lab_agents.verified_audit_models import MaterialDeclaration, SyntheticRunnerPlan
from trading_lab_agents.verified_audit_runner import prepare_verified
from trading_lab_agents.verified_audit_transform import transform
from trading_lab_catalog.verification import parse, sha
from trading_lab_orchestration.agent_evidence_projection import (
    build_verified_projection,
    projection_request,
)
from trading_lab_orchestration.contracts import canonical

NOTE = 'Declared limitation: "TEST" was used for exploratory selection; not independent OOS.'


def agent(d, provider=None):
    provider = provider or FakeValidatorProvider()
    return QuantValidator(
        ValidatorContext(d["coherent_catalogue"], fixture_root=d["work"].root),
        provider,
        ReceiptBook(),
    ), provider


@pytest.fixture(scope="module", params=["dataset", "runner", "unknown", "private"])
def material_case(tmp_path_factory, request):
    """Only fixture construction inputs change, before sealing/audit. No verifier mocks."""
    from tests.coordinator import synthetic_support

    pin, write = synthetic_support.DatasetPin, synthetic_support.write_json

    def dataset(**values):
        if request.param == "dataset":
            values["provenance_note"] = NOTE
        elif request.param == "private":
            values["provenance_note"] = r"Declared private input C:\synthetic-private\data.csv"
        return pin(**values)

    def document(path, value):
        if Path(path).name == "plan.json":
            if request.param == "runner":
                value = {**value, "material_limitations": [NOTE, NOTE, "Second limitation"]}
            elif request.param == "unknown":
                value = {**value, "unknown_nested": {"scientific_limit": NOTE}}
        return write(path, value)

    with ExitStack() as cases:
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(synthetic_support, "DatasetPin", dataset)
            patch.setattr(synthetic_support, "write_json", document)
            d = cases.enter_context(coherent_case(tmp_path_factory))
        # Construction is sealed; restore the input factories before consumers.
        yield d, request.param


def test_f01_material_pipeline_or_preprovider_block(material_case):
    d, mode = material_case
    provider = FakeValidatorProvider()
    if mode in {"unknown", "private"}:
        expected = (
            "PROJECTION_RUNNER_PLAN_UNSUPPORTED"
            if mode == "unknown"
            else "PROJECTION_PRIVATE_MATERIAL"
        )
        with pytest.raises(ResearchError, match=expected):
            build_verified_projection(d["controller"], d["request_id"])
        assert provider.calls == 0
        assert d["controller"].journal.operation(d["request_id"], "AUDIT") is None
        return
    source = build_verified_projection(d["controller"], d["request_id"])
    original = source._raw
    original_sha = sha(original)
    body = source.projection().body
    declarations = body.source_details["material_declarations"]
    if mode == "dataset":
        assert declarations[0]["value"] == NOTE
        expected_segments = ["observations", "dataset_identity", 0, "provenance_note"]
        assert declarations[0]["origin_segments"] == expected_segments
    else:
        runner = [r for r in declarations if r["kind"] == "RUNNER_MATERIAL_LIMITATION"]
        assert [r["value"] for r in runner] == [NOTE, NOTE, "Second limitation"]
        assert [r["origin_segments"][-1] for r in runner] == [0, 1, 2]
        assert len({canonical(r["origin_segments"]) for r in runner}) == 3
    assert [r["ordinal"] for r in declarations] == list(range(len(declarations)))
    for r in declarations:
        assert r["source_sha256"] == original_sha
        assert r["original_value_sha256"] == sha(canonical(r["value"]).encode())
    a, _ = agent(d, provider)
    result = a.run_verified_projection(projection_request(source), sources=(source,))
    assert result["status"] == "COMPLETE", result
    assert provider.calls == 1
    gate = next(v for v in result["assessment"]["limitations"] if v.startswith("Primary gate B:"))
    assert NOTE.replace('"', '\\"') in gate
    assert all(canonical(r) in gate for r in declarations)
    assert result["assessment"]["model_review"]["verdict"] == "NO_DECISION"
    assert not result["assessment"]["model_review"]["demo_authorized"]
    assert source._raw == original and source.snapshot()["expected_sha256"] == original_sha
    coverage = parse(source._bundle)["coverage"]
    assert (
        next(c for c in coverage if c["segments"] == ["observations", "dataset_identity"])[
            "disposition"
        ]
        == "CONTAINER"
    )
    assert (
        next(c for c in coverage if c["segments"] == ["observations", "runner_plan"])["disposition"]
        == "CONTAINER"
    )
    assert all(
        c["justification"]
        for c in coverage
        if c["disposition"] in {"CONTAINER", "PRIVATE_COMMITTED"}
    )


@pytest.mark.parametrize("extra", [0, 1, 2])
def test_f01_nineteen_twenty_twenty_one_without_truncation(verified, monkeypatch, extra):
    # Policy-layer data injection after a genuine complete capture, not source accreditation.
    d, source = verified
    a, p = agent(d)
    request = ValidationRequest.model_validate_json(projection_request(source))
    capture = a._catalogue.capture_verified(request, {source.verdict().run_id: source})
    capture["primary_audits"][0]["limitations"].extend(
        "Additional host limit " + str(i) for i in range(extra)
    )
    monkeypatch.setattr(a._catalogue, "capture_verified", lambda *args: deepcopy(capture))
    result = a.run_verified_projection(projection_request(source), sources=(source,))
    if extra < 2:
        assert result["status"] == "COMPLETE", result
        assert len(result["assessment"]["limitations"]) == 19 + extra
        assert p.calls == 1
    else:
        assert result["status"] == "BLOCKED" and result["error_code"] == "CONTEXT_LIMITATION_LIMIT"
        assert result["assessment"] is None and p.calls == 0


def test_f01_specific_material_warning_cannot_be_removed(verified):
    d, source = verified
    a, _ = agent(d)
    request, capture, policy, _ = prepare_verified(a, projection_request(source), (source,))
    texts = [o["text"] for o in policy["obligations"]]
    original_b = next(t for t in texts if t.startswith("Primary gate B:"))
    stripped = original_b.split("; Source material declarations")[0]
    assert stripped != original_b
    texts = [stripped if text == original_b else text for text in texts]
    payload = {
        "schema_version": "1.0",
        "contract_kind": "ValidationAssessment",
        "request_id": request.request_id,
        "agent_role": "validator",
        "status": "NEEDS_REVIEW",
        "source_run_ids": request.source_run_ids,
        "model_review": {
            "schema_version": "1.0",
            "findings": policy["allowed_findings"],
            "evidence_references": [r["reference_id"] for r in capture["references"]],
            "uncertainties": texts,
            "verdict": "NO_DECISION",
            "demo_authorized": False,
        },
        "recommendation": "REQUEST_MORE_EVIDENCE",
        "limitations": texts,
        "does_not_override_source": True,
        "notes": None,
    }
    bad, p = agent(d, FakeValidatorProvider(response=canonical(payload).encode()))
    result = bad.run_verified_projection(projection_request(source), sources=(source,))
    assert result["error_code"] == "LIMITATION_DROPPED_OR_INVENTED" and result["assessment"] is None
    assert p.calls == 1


@pytest.mark.parametrize(
    "bad",
    [
        {"material_limitations": {"unknown": [NOTE]}},
        {"material_limitations": [{"claim": NOTE}]},
        {"material_limitations": [NOTE] * 21},
        {"new_container": {"known": NOTE}},
        {"no_calculation": False},
        {"no_calculation": 1},
    ],
)
def test_f01_runner_shape_is_closed(bad):
    with pytest.raises(ValueError):
        SyntheticRunnerPlan.model_validate_json(
            canonical({"synthetic_fixture": True, "no_calculation": True, **bad})
        )


def test_f01_a04_pure_transformation_retains_material_child(verified):
    d, source = verified
    v = source.verdict()
    v.observations["runner_plan"]["material_limitations"] = [NOTE]
    primary = deepcopy(source.projection().body.primary)
    primary["scientific_history"]["selection_history"]["robustness_plan"] = v.observations[
        "selection_history"
    ]["robustness_plan"]
    with d["work"].queue.connection() as c:
        bridge = parse(c.execute("SELECT payload FROM agent_compatibility").fetchone()[0])
    _, details, coverage = transform(v, primary, d["spec"], bridge)
    assert details["material_declarations"][-1]["value"] == NOTE
    assert details["material_declarations"][-1]["origin_segments"] == [
        "observations",
        "runner_plan",
        "material_limitations",
        0,
    ]
    assert any(
        r["rule"] == "MATERIAL_DECLARATION" and r["disposition"] == "TYPED_TRANSFORM"
        for r in coverage
    )


@pytest.mark.parametrize(
    "present,value,availability",
    [(False, None, "ABSENT"), (True, None, "NULL"), (True, "Known declaration", "VALUE")],
)
def test_f01_declaration_presence_is_not_coerced(verified, present, value, availability):
    _, source = verified
    item = deepcopy(source.projection().body.source_details["material_declarations"][0])
    item.update(
        value=value,
        availability=availability,
        original_value_sha256=sha(canonical(value).encode()) if present else None,
    )
    parsed = MaterialDeclaration.model_validate(item)
    assert parsed.value == value and parsed.availability == availability
