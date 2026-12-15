import json
import subprocess
from copy import deepcopy
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from zipfile import ZipFile

import pandas as pd
import pytest

from quant_lab.config import CostsConfig, RiskConfig, load_yaml
from quant_lab.execution_config import ExecutionConfig
from quant_lab.experiments import provenance
from quant_lab.lab_data import inspect_bundle, load_bundle
from quant_lab.lab_schema import Experiment
from tests.coordinator import conftest as coordinator_fixtures
from tests.coordinator.test_design_execution import authorize, circuit, design_data, execute
from tests.coordinator.test_pre_backtest_validation import empty_journal
from trading_lab_agents.context import ResearchError
from trading_lab_agents.designer_capabilities import DesignCapabilities
from trading_lab_agents.verified_audit_runner import _projection_context
from trading_lab_agents.verified_audit_transform import _runner_plan_projection, transform
from trading_lab_catalog.store import Store as CatalogueStore
from trading_lab_catalog.verification import sha
from trading_lab_orchestration.agent_coordinator import AgentCoordinator, binding
from trading_lab_orchestration.agent_evidence_projection import projection_request
from trading_lab_orchestration.agent_store import SimulationWorkspace
from trading_lab_orchestration.contracts import canonical, load_manifest
from trading_lab_orchestration.declarative_delivery import (
    ADAPTER,
    BASE,
    _materialize,
    prepare_delivery,
)
from trading_lab_orchestration.declarative_implementation import recover_candidate
from trading_lab_orchestration.execution import Executor
from trading_lab_orchestration.execution_contracts import ExecutionPlan
from trading_lab_orchestration.execution_inputs import archive_base, prepare_inputs

__all__ = ["circuit", "design_data", "empty_journal"]

ROOT = Path(__file__).parents[2]


def test_native_consultative_context_commits_private_rows_and_preserves_metrics():
    rows = [{"backtest_id": "case", "filter_status": "FAIL"}]
    primary = {"run_id": "run", "reference_id": "primary"}
    comparison = {"winner": None}
    sealed = {
        "projection_id": "projection.fixture",
        "content_sha256": "a" * 64,
        "body": {
            "run_id": "run",
            "primary": primary,
            "comparison": comparison,
            "cases": [{"id": "case"}],
            "source_details": {
                "runner_plan": {"representation": "TLAgents.declarative-native-runner-plan/1.0"},
                "classifications": [
                    {"origin_reference_key": "classification", "protocol": "fixture", "rows": rows}
                ],
                "native_cases": [
                    {
                        "backtest_id": "case",
                        "experimental_conditions": {"period": "train", "starting_equity": 1},
                        "metrics": {"period": "train", "starting_equity": 1.0, "sharpe": None},
                    }
                ],
                "gates": {"B": {"findings": ["Preserved limitation"]}},
                "material_declarations": [{"value": "Preserved declaration"}],
            },
        },
    }
    projection = SimpleNamespace(model_dump=lambda *, mode: deepcopy(sealed))
    capture = {"primary_audits": [primary], "comparison": comparison}

    view = _projection_context(projection, capture)
    body = view["consultative_body"]
    assert view["content_sha256"] == sealed["content_sha256"]
    assert body["catalogue_case_ids"] == ["case"]
    assert body["catalogue_primary_reference_id"] == "primary"
    assert body["comparison_in_catalogue"] is True
    details = body["source_details"]
    original = sealed["body"]["source_details"]
    assert details["gates"] == original["gates"]
    assert details["material_declarations"] == original["material_declarations"]
    assert details["classification_commitments"][0]["rows_sha256"] == sha(canonical(rows).encode())
    assert "classifications" not in details
    assert original["classifications"][0]["rows"] == rows
    case = details["native_cases"][0]
    assert case["metric_keys_from_conditions"] == ["period"]
    restored = case["metrics"] | {
        key: case["experimental_conditions"][key] for key in case["metric_keys_from_conditions"]
    }
    assert canonical(restored) == canonical(original["native_cases"][0]["metrics"])

    original["runner_plan"]["representation"] = "TLAgents.synthetic-runner-plan/1.0"
    assert _projection_context(projection, capture) == sealed


@pytest.fixture
def dataset_bytes():
    index = pd.date_range("2023-12-01", "2024-07-01", freq="h", inclusive="left", tz="UTC")
    frame = pd.DataFrame(
        {"open": 100.0, "high": 102.0, "low": 98.0, "close": 101.0, "volume": 10.0},
        index=index,
    )
    target = BytesIO()
    frame.to_parquet(target, compression="zstd")
    return target.getvalue()


@pytest.fixture
def setup(tmp_path, monkeypatch, dataset_bytes):
    capabilities = DesignCapabilities(
        Path(__file__).parents[2],
        dataset_id="synthetic_data",
        dataset_bytes=dataset_bytes,
        asset="BTCUSDT",
        market_type="spot",
        timeframe="1h",
        coverage_start_utc="2023-12-01T00:00:00Z",
        coverage_end_utc="2024-07-01T00:00:00Z",
    )
    monkeypatch.setattr(
        coordinator_fixtures,
        "design_capabilities",
        SimpleNamespace(__wrapped__=lambda: capabilities),
    )
    return coordinator_fixtures.setup.__wrapped__(tmp_path, monkeypatch)


def test_recovers_exact_admission_configuration_and_dataset(design_data, dataset_bytes):
    admission = AgentCoordinator.pre_backtest_validation(design_data.owner)
    outcome = execute(design_data, authorize(design_data))
    execution_id = outcome["execution_id"]
    with pytest.raises(ValueError, match="PERSISTED_DECLARATIVE_ADMISSION_REQUIRED"):
        recover_candidate(admission, execution_id, dataset_bytes=dataset_bytes)
    decision = admission.admit(execution_id)
    evidence = recover_candidate(admission, execution_id, dataset_bytes=dataset_bytes)
    assert evidence["admission"] == decision
    assert evidence["authorizes_execution"] is False
    assert evidence["dataset_sha256"] == sha(dataset_bytes)
    assert evidence["dataset_rows"] == 5112
    assert evidence["configuration"]["parameters"]["expressions"]["prior_high"]["window"] == 20
    assert evidence["configuration"]["risk"] == evidence["projection"]["risk"]
    assert recover_candidate(admission, execution_id, dataset_bytes=dataset_bytes) == evidence
    with pytest.raises(ValueError, match="DATASET_BYTES_CHANGED"):
        recover_candidate(admission, execution_id, dataset_bytes=dataset_bytes + b"x")
    assert design_data.provider.calls == 1


def test_missing_admission_and_operational_simulation_permission_are_blocked(
    empty_journal, tmp_path
):
    design = AgentCoordinator.design_execution(empty_journal, tmp_path / "catalogue")
    admission = AgentCoordinator.pre_backtest_validation(design)
    with pytest.raises(ValueError, match="PERSISTED_DECLARATIVE_ADMISSION_REQUIRED"):
        recover_candidate(admission, "0" * 64, dataset_bytes=b"x")
    with pytest.raises(ValueError, match="OPERATIONAL_DISPATCH_AND_PERMITS_CLOSED"):
        empty_journal.approve("request_01", "BACKTEST", "0" * 64, actor="fixture_operator")


def test_native_declarative_backtest_to_consultative_result(design_data, dataset_bytes, tmp_path):
    admission = AgentCoordinator.pre_backtest_validation(design_data.owner)
    execution_id = execute(design_data, authorize(design_data))["execution_id"]
    decision = admission.admit(execution_id)
    workspace = SimulationWorkspace.create(tmp_path / "declarative_technical")
    catalogue = CatalogueStore(workspace.root / "catalogue/strategy-catalog.sqlite3")
    catalogue.init()
    owner = AgentCoordinator(workspace, catalogue.path)
    operator = "fixture_operator"
    request_id = decision["request_id"]
    receipt = prepare_delivery(
        admission,
        execution_id,
        dataset_bytes=dataset_bytes,
        workspace=workspace,
        repo=Path(__file__).parents[2],
        artifacts=workspace.root / "implementations",
    )
    assert receipt["status"] == "IMPLEMENTED_VERIFIED"
    assert not receipt["authorizes_execution"]
    assert receipt["lineage"]["dataset_sha256"] == sha(dataset_bytes)
    executor = Executor(workspace.queue)
    plan = ExecutionPlan.model_validate_json(json.dumps(receipt["plan"]))
    prepared = executor.prepare(receipt["attempt_id"], plan, workspace.root / "executions")
    assert prepared["status"] == "PREPARED", prepared.get("error")
    identifier = prepared["execution_id"]
    validated = executor.validate(identifier)
    assert validated["validation"] == "FULL", validated
    with pytest.raises(ValueError, match="REQUIRES_SYNTHETIC_WORKSPACE"):
        executor.run(identifier)
    with pytest.raises(ValueError, match="AUTHORIZATION_REQUIRED"):
        executor.run(identifier, dispatch_workspace=workspace)
    permission = executor.authorize_declarative(identifier, workspace=workspace, actor=operator)
    with pytest.raises(ValueError, match="AUTHORIZATION_MISMATCH"):
        executor.run(identifier, dispatch_workspace=workspace, dispatch_reference="0" * 64)
    complete = executor.run(identifier, dispatch_workspace=workspace, dispatch_reference=permission)
    worker_result = Path(complete["root"]) / "runner-result.json"
    diagnostic = json.loads(worker_result.read_bytes()) if worker_result.is_file() else complete
    assert complete["status"] == "SUCCEEDED", diagnostic
    with pytest.raises(ValueError, match="cannot be relaunched"):
        executor.run(identifier, dispatch_workspace=workspace, dispatch_reference=permission)

    reference, audit = owner.declarative_execution_inputs(request_id, identifier)
    review = owner.journal.approve(request_id, "BACKTEST", binding(reference), actor=operator)
    accepted = owner.accept_execution(request_id, review, reference)
    assert accepted["result"]["status"] == "COMPLETE", accepted
    artifacts = workspace.root / "audits"
    audit_inputs = {
        "request": audit.model_dump(mode="json"),
        "artifacts": str(artifacts),
        "execution_sha": owner.journal.operation(request_id, "BACKTEST")["result_sha"],
    }
    audit_permission = owner.journal.approve(
        request_id, "AUDIT_PRIMARY", binding(audit_inputs), actor=operator
    )
    audited = owner.audit_primary(request_id, audit_permission, audit, artifacts)
    assert audited["result"]["status"] == "COMPLETE", audited
    assert owner.ingest_declarative_catalogue(request_id)["run_id"] == audit.run_id
    source = owner.verified_audit_projection(request_id)
    raw = projection_request(source)
    inputs = owner.verified_validation_inputs(request_id, raw, (source,))
    review = owner.journal.approve(request_id, "AUDIT", binding(inputs), actor=operator)
    validation = owner.validate_verified_projection(request_id, review, raw, (source,))
    assert validation["result"]["status"] == "COMPLETE", validation
    reopened = AgentCoordinator(SimulationWorkspace(workspace.root), catalogue.path)
    result = reopened.declarative_result(request_id)
    assert result["assessment"]["result"] == validation["result"]
    assert len(result["cases"]) == 6
    assert result["authorizes_execution"] is False


def test_materializes_native_bundle_without_reencoding_parquet(dataset_bytes, tmp_path):
    # Packaging/interface test only: this input cannot register an implementation or launch.
    predicate = {"operator": "GT", "left": "close", "right": "prior"}
    parameters = {
        "profile": "ohlcv_design_subset_v1",
        "timeframe": "1h",
        "mode": "LONG_ONLY",
        "warmup_bars": 4,
        "expressions": {
            "prior": {
                "operator": "PRICE",
                "input": "high",
                "window": 1,
                "shift": 1,
                "timeframe": "1h",
                "centered": False,
                "fill": "NONE",
                "closed": True,
            },
        },
        "long_entry": predicate,
        "long_exit": predicate,
        "short_entry": None,
        "short_exit": None,
    }
    bounds = ("2024-01-01", "2024-03-01", "2024-05-01", "2024-07-01")
    periods = {
        name: {"start": start + "T00:00:00Z", "end": end + "T00:00:00Z"}
        for name, start, end in zip(
            ("train", "validation", "test"), bounds[:-1], bounds[1:], strict=True
        )
    }
    evidence = {
        "dataset_rows": 5112,
        "dataset_sha256": sha(dataset_bytes),
        "evidence_id": "a" * 64,
        "admission": {"decision_id": "b" * 64},
        "configuration": {
            "name": "declarative_ohlcv",
            "version": "1.0.0",
            "parameters": parameters,
            "risk": RiskConfig().model_dump(mode="json"),
        },
        "projection": {
            "market": {"symbol": "BTCUSDT", "timeframe": "1h", "warmup_bars": 4},
            "modes": ["LONG_ONLY"],
            "initial_cash": 10000,
            "costs": {name: CostsConfig().model_dump(mode="json") for name in ("BASE", "ADVERSE")},
            "execution": ExecutionConfig(
                quantity_step=0.001,
                min_quantity=0.001,
                min_notional=10.0,
                filter_assumption="SYNTHETIC_FILTERS_NOT_VENUE_RULES",
            ).model_dump(mode="json"),
            "periods": periods,
        },
    }
    plan = _materialize(
        tmp_path,
        evidence,
        dataset_bytes,
        load_manifest(ROOT / "examples/orchestration/manual_valid.json"),
        (ROOT / ADAPTER).read_bytes(),
    )
    pin = plan.datasets[0]
    experiment = load_yaml(Path(plan.experiment), Experiment)
    assert experiment.validation.train.start.isoformat() == "2024-01-01T00:00:00+00:00"
    bundle = inspect_bundle(tmp_path, experiment.markets[0])
    assert len(load_bundle(bundle)) == 5112
    assert (Path(pin.path) / "candles.parquet").read_bytes() == dataset_bytes
    assert pin.parquet_sha256 == evidence["dataset_sha256"]
    source = {
        "implementation_origin": "DECLARATIVE_VERIFIED",
        "synthetic": True,
        "scope": "SYNTHETIC_TECHNICAL",
        "runner_status": "COMPLETE",
        "dataset_identity": [pin.model_dump(mode="json")],
        "runner_plan": experiment.model_dump(mode="json"),
    }
    representation, fields = _runner_plan_projection(source)
    assert representation == "TLAgents.declarative-native-runner-plan/1.0"
    assert fields["validation"] == source["runner_plan"]["validation"]
    assert fields["markets"][0]["dataset_id"] == pin.dataset_id
    assert str(tmp_path) not in str(fields)
    with pytest.raises(ResearchError, match="PROJECTION_RUNNER_PLAN_UNSUPPORTED"):
        _runner_plan_projection(source | {"implementation_origin": "CODEX_CLI"})
    with pytest.raises(ResearchError, match="PROJECTION_RUNNER_PLAN_UNSUPPORTED"):
        _runner_plan_projection(source | {"synthetic": False})
    crossed = source | {"dataset_identity": [{"kind": "SYNTHETIC", "dataset_id": "0" * 64}]}
    with pytest.raises(ResearchError, match="PROJECTION_RUNNER_PLAN_UNSUPPORTED"):
        _runner_plan_projection(crossed)
    historical_source = source | {
        "scope": "DECLARED_RESEARCH_PERIODS",
        "synthetic": False,
        "dataset_identity": [pin.model_dump(mode="json") | {"kind": "LOCAL_HISTORICAL"}],
    }
    representation, historical_fields = _runner_plan_projection(historical_source)
    assert representation == "TLAgents.declarative-historical-runner-plan/1.0"
    assert historical_fields == fields
    with pytest.raises(ResearchError, match="PROJECTION_RUNNER_PLAN_UNSUPPORTED"):
        _runner_plan_projection(historical_source | {"synthetic": True})

    # Dense historical CSV classifications must be compacted before the host size gate.
    rows = [{"description": "retrospective fixture classification " * 2048}]
    groups = [{"source": "native:metrics.csv", "protocol": plan.protocol, "rows": rows}]
    native_case = {
        "backtest_id": "fixture",
        "metadata": {"period": "train"},
        "result": {
            "metrics": {"closed_trades": 17, "return_pct": -1.5},
            "rejections": [],
            "trades": [],
            "equity_sha256": "a" * 64,
        },
    }
    original = {
        "gates": {},
        "original_classifications": groups,
        "observations": historical_source | {"native_results": [native_case]},
    }
    verdict = SimpleNamespace(
        model_dump=lambda *, mode: deepcopy(original),
        original_classifications=groups,
        audit_id="audit_fixture",
        run_id="run",
        experiment_id="experiment",
        implementation_id="declarative_fixture",
        gates={},
        consumption={},
        api_cost_measured_eur=None,
        model_executed=False,
        recommended_next_test="Review only",
        scope_of_verification="Retrospective fixture",
    )
    primary = {
        "sha256": "b" * 64,
        "reference_id": "audit." + "b" * 64,
        "scientific_history": {"selection_history": {}},
    }
    _, details, coverage = transform(verdict, primary, None, {})
    assert len(canonical(groups).encode()) > 65536
    assert len(canonical(details).encode()) < 65536
    commitment = details["classification_commitments"][0]
    assert commitment["rows_sha256"] == sha(canonical(rows).encode())
    assert commitment["row_count"] == 1
    assert details["native_cases"][0]["metrics"] == native_case["result"]["metrics"]
    assert any(
        row["segments"] == ["original_classifications", 0, "rows"]
        and row["disposition"] == "PRIVATE_COMMITTED"
        and row["original_value_sha256"] == commitment["rows_sha256"]
        for row in coverage
    )
    assert original["original_classifications"][0]["rows"] == rows

    # The published base already contains the adapter. Reuse it only byte for byte.
    (tmp_path / "baseline.json").write_text("{}", encoding="utf-8")
    attempt = {
        "repo": str(ROOT),
        "base_commit": "17acf75073654dd8dbc34b5b3c8506b4dd9fba54",
        "root": str(tmp_path),
        "workspace": str(tmp_path),
    }
    adapter = tmp_path / ADAPTER
    receipt = {
        "origin": "DECLARATIVE_VERIFIED",
        "plan": plan.model_dump(mode="json"),
        "files": {ADAPTER: sha(adapter.read_bytes())},
    }
    execution = tmp_path / "exact"
    execution.mkdir()
    _, files = prepare_inputs(execution, attempt, None, receipt, plan)
    assert files[ADAPTER] == receipt["files"][ADAPTER]

    adapter.write_bytes(adapter.read_bytes() + b"\n")
    receipt["files"][ADAPTER] = sha(adapter.read_bytes())
    altered = tmp_path / "altered"
    altered.mkdir()
    with pytest.raises(ValueError, match="Archived declarative adapter differs"):
        prepare_inputs(altered, attempt, None, receipt, plan)


def test_legacy_runner_plan_retains_its_contract():
    plan = {"synthetic_fixture": True, "no_calculation": True, "material_limitations": ["Fixture"]}
    assert _runner_plan_projection({"runner_plan": plan}) == (
        "TLAgents.synthetic-runner-plan/1.0",
        plan,
    )
    with pytest.raises(ResearchError, match="PROJECTION_RUNNER_PLAN_UNSUPPORTED"):
        _runner_plan_projection({"runner_plan": plan | {"no_calculation": False}})


def test_declarative_archive_pins_metadata_required_by_native_provenance(tmp_path):
    source = tmp_path / "source_delivery"
    source.mkdir()
    (source / "baseline.json").write_text("{}", encoding="utf-8")
    destination = tmp_path / "execution_workspace"
    archive_base(
        {"repo": str(ROOT), "base_commit": BASE, "root": str(source)},
        destination,
        source_only=True,
    )
    archived = subprocess.run(
        ["git", "-C", str(ROOT), "archive", "--format=zip", BASE, "--", "pyproject.toml"],
        capture_output=True,
        check=True,
    ).stdout
    with ZipFile(BytesIO(archived)) as pinned:
        expected = pinned.read("pyproject.toml")
    assert (destination / "pyproject.toml").read_bytes() == expected
    assert provenance(destination)["files"]["pyproject.toml"] == sha(expected)
    assert not (destination / "docs").exists()
