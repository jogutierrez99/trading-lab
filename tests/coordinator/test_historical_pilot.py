from io import BytesIO
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest

from quant_lab.history_cache import fingerprint
from quant_lab.lab_data import history_request
from trading_lab_agents.context import Capture, CatalogContext, source_context
from trading_lab_agents.designer_capabilities import HISTORICAL_MODE, DesignCapabilities
from trading_lab_agents.designer_context import DesignerContext
from trading_lab_agents.designer_models import StrategySpecification, strict_json
from trading_lab_agents.designer_semantics import seal_specification
from trading_lab_agents.models import ResearchRequest
from trading_lab_agents.provider import FakeProvider
from trading_lab_agents.researcher import QuantResearcher
from trading_lab_catalog.store import Store as CatalogueStore
from trading_lab_catalog.verification import sha
from trading_lab_orchestration.agent_coordinator import AgentCoordinator, binding
from trading_lab_orchestration.agent_store import SimulationWorkspace
from trading_lab_orchestration.contracts import canonical
from trading_lab_orchestration.declarative_delivery import prepare_historical_delivery
from trading_lab_orchestration.declarative_historical_metadata import (
    HistoricalDataApproval,
    inspect_spot_metadata,
    verify_spot_snapshot,
)
from trading_lab_orchestration.execution import Executor
from trading_lab_orchestration.execution_contracts import ExecutionPlan
from trading_lab_orchestration.historical_design import (
    historical_design_proposal,
    historical_research_input,
    historical_source,
    require_historical_source,
)
from trading_lab_orchestration.protocol_compatibility import projection

ROOT = Path(__file__).parents[2]


@pytest.fixture
def reports():
    request = {
        "provider": "binance",
        "market_type": "spot",
        "symbol": "BTC/USDT",
        "timeframe": "1h",
        "start": "2022-01-02T00:00:00Z",
        "end": "2022-03-01T00:00:00Z",
        "warmup_bars": 24,
    }
    sources = []
    for month, rows in (("2022-01", 744), ("2022-02", 672)):
        sources.append(
            {
                "url": "https://data.binance.vision/data/spot/monthly/klines/BTCUSDT/1h/"
                + f"BTCUSDT-1h-{month}.zip",
                "sha256": "a" * 64,
                "csv_sha256": "b" * 64,
                "expected_rows": rows,
                "rows": rows,
                "missing": [],
                "checks": dict.fromkeys(
                    (
                        "aligned",
                        "finite",
                        "nonnegative_volume",
                        "ohlc_bounds",
                        "positive_prices",
                        "sorted",
                        "unique",
                        "utc",
                    ),
                    True,
                ),
            }
        )
    acquisition = {"schema_version": 1, "request": request.copy(), "sources": sources}
    bundle = {
        "schema_version": 1,
        "dataset_id": "c" * 64,
        "parquet_sha256": "d" * 64,
        "request": request,
        "rows": 1416,
        "sources": [{k: s[k] for k in ("url", "sha256")} for s in sources],
    }
    return bundle, acquisition


def _inspect(bundle, acquisition, *, expected=None):
    a, b = canonical(bundle).encode(), canonical(acquisition).encode()
    return inspect_spot_metadata(a, b, bundle_sha256=expected or sha(a), acquisition_sha256=sha(b))


def test_pinned_metadata_leaves_data_and_authorization_untouched(reports):
    metadata = _inspect(*reports)
    assert metadata["dataset_id"] == "c" * 64
    assert metadata["coverage_start_utc"] == "2022-01-01T00:00:00+00:00"
    assert metadata["coverage_end_utc"] == "2022-03-01T00:00:00+00:00"
    assert metadata["rows_declared"] == 1416
    assert metadata["source_count"] == 2
    assert metadata["authorizes_execution"] is False
    with pytest.raises(ValueError, match="HISTORICAL_MANIFEST_IDENTITY_MISMATCH"):
        _inspect(*reports, expected="0" * 64)


@pytest.mark.parametrize("change", ["gap", "market", "interval", "source_hash", "missing_month"])
def test_rejects_changed_or_incomplete_provenance(reports, change):
    bundle, acquisition = reports
    if change == "gap":
        acquisition["sources"][0]["missing"] = ["2022-01-03T00:00:00Z"]
    elif change == "market":
        bundle["request"]["market_type"] = acquisition["request"]["market_type"] = "perpetual"
    elif change == "interval":
        acquisition["request"]["end"] = "2022-03-02T00:00:00Z"
    elif change == "source_hash":
        bundle["sources"][0]["sha256"] = "0" * 64
    else:
        acquisition["sources"].pop()
        bundle["sources"].pop()
    with pytest.raises(ValueError, match="HISTORICAL_PROVENANCE_OR_COVERAGE_INVALID"):
        _inspect(bundle, acquisition)


def test_historical_handoff(reports, tmp_path, monkeypatch):
    bundle, acquisition = reports
    req = history_request(bundle["request"])
    index = pd.date_range(req.download_start, req.end, freq="h", inclusive="left")
    frame = pd.DataFrame(
        {"open": 100.0, "high": 101.0, "low": 99.0, "close": 100.0, "volume": 5.0}, index=index
    )
    target = BytesIO()
    frame.to_parquet(target)
    parquet = target.getvalue()
    bundle |= {"dataset_id": fingerprint(frame, req), "parquet_sha256": sha(parquet)}
    manifest, origin = canonical(bundle).encode(), canonical(acquisition).encode()
    approval = HistoricalDataApproval.model_validate_json(
        canonical(
            {
                "authorization_id": "synthetic_test_only",
                "actor": "fixture",
                "bundle_path": str(ROOT / "dummy_fixture" / bundle["dataset_id"]),
                "acquisition_path": str(ROOT / "dummy_fixture" / "acquisition.json"),
                "dataset_id": bundle["dataset_id"],
                "parquet_sha256": bundle["parquet_sha256"],
                "bundle_manifest_sha256": sha(manifest),
                "acquisition_manifest_sha256": sha(origin),
                "train": {"start": "2022-01-10T00:00:00Z", "end": "2022-02-01T00:00:00Z"},
                "validation": {"start": "2022-02-01T00:00:00Z", "end": "2022-02-15T00:00:00Z"},
                "test": {"start": "2022-02-15T00:00:00Z", "end": "2022-03-01T00:00:00Z"},
                "warmup_bars": 200,
            }
        )
    )
    capabilities = DesignCapabilities.historical(
        ROOT, parquet=parquet, bundle=manifest, acquisition=origin, approval=approval
    )
    cap = capabilities.payload()
    assert cap["mode"] == HISTORICAL_MODE
    assert cap["dataset"]["sha256"] == sha(parquet)
    assert cap["dataset"]["historical_data_approval_sha256"] == sha(
        canonical(approval.model_dump(mode="json")).encode()
    )
    assert approval.bundle_path not in canonical(cap)
    with pytest.raises(ValueError, match="HISTORICAL_PARQUET_IDENTITY_MISMATCH"):
        verify_spot_snapshot(parquet + b"x", manifest, origin, approval=approval)
    bad = approval.model_copy(update={"warmup_bars": 217})
    with pytest.raises(ValueError, match="HISTORICAL_STUDY_COVERAGE_OR_WARMUP"):
        verify_spot_snapshot(parquet, manifest, origin, approval=bad)

    raw_request, documents = historical_research_input(ROOT, "historical_contract_fixture")
    request = ResearchRequest.model_validate_json(raw_request)
    capture = {
        "references": [],
        "limitations": [],
        "warning_provenance": [],
        "match_status": "NONE",
    }
    raw = FakeProvider("historical_technical").respond(
        canonical(
            {
                "mode": "SIMULATED",
                "tools": [],
                "request": request.model_dump(mode="json"),
                "documents": source_context(request, documents),
                "catalogue": capture,
            }
        ).encode()
    )
    hypothesis = QuantResearcher.validate_response(raw, request, SimpleNamespace(**capture))
    candidate = hypothesis.candidates[0]
    proposed = historical_design_proposal(
        request.request_id,
        candidate.model_dump(mode="json"),
        capabilities,
        created_at_utc="2026-12-15T00:00:00Z",
    )
    sealed, _ = seal_specification(
        strict_json(proposed, StrategySpecification),
        request,
        candidate,
        {"experiments": []},
        {"capability_fingerprint": capabilities.fingerprint},
        cap,
    )
    projected = projection(sealed, cap)
    assert projected["expressions"]["sma50"]["window"] == 50
    assert projected["expressions"]["sma200"]["window"] == 200
    assert sealed.manifest.evaluation_plan.holdout_status == "CONSUMED"

    # Only catalogue captures are substituted here. Providers, journal, scientific
    # validation, delivery, and Executor FULL use their existing production entry points.
    checkpoint = "e" * 64
    monkeypatch.setattr(
        CatalogContext,
        "capture",
        lambda *_: Capture(checkpoint, (), (), "NONE", (), 0, 1),
    )
    monkeypatch.setattr(
        DesignerContext,
        "capture",
        lambda *_, **kwargs: {"checkpoint": checkpoint, "experiments": [], "metrics": {}},
    )
    workspace = SimulationWorkspace.create_historical_research(tmp_path / "h")
    catalogue = CatalogueStore(workspace.root / "catalogue" / "strategy-catalog.sqlite3")
    catalogue.init()
    owner = AgentCoordinator(workspace, catalogue.path)
    owner.admit(raw_request, documents, origin_key="fixture_event")
    rid = request.request_id
    researcher_permission = owner.journal.approve(
        rid, "RESEARCH", binding(owner.journal.request(rid)), actor="test_operator"
    )
    result = owner.research(rid, researcher_permission, scenario="historical_technical")["result"]
    assert result["status"] == "COMPLETE", result
    cid = result["hypothesis"]["candidates"][0]["hypothesis_id"]
    review = owner.journal.approve(
        rid, "DESIGN", owner.design_binding(rid, cid, capabilities), actor="test_operator"
    )
    result = owner.design(rid, cid, review, capabilities, proposed)["result"]
    assert result["status"] == "COMPLETE", result
    decision = owner.historical_pre_backtest_admission(rid)
    assert decision["admitted"] and not decision["authorizes_execution"]
    reopened = AgentCoordinator(SimulationWorkspace(workspace.root), catalogue.path)
    assert reopened.historical_pre_backtest_admission(rid) == decision
    receipt = prepare_historical_delivery(
        reopened,
        rid,
        repo=ROOT,
        artifacts=workspace.root / "i",
        parquet=parquet,
        bundle=manifest,
        acquisition=origin,
        approval=approval,
    )
    assert receipt["status"] == "IMPLEMENTED_VERIFIED"
    assert not receipt["authorizes_execution"]
    executor = Executor(workspace.queue)
    plan = ExecutionPlan.model_validate_json(canonical(receipt["plan"]))
    prepared = executor.prepare(receipt["attempt_id"], plan, workspace.root / "x")
    assert prepared["status"] == "PREPARED", prepared
    report = executor.validate(prepared["execution_id"])
    assert report.get("validation") == "FULL", report.get("error")
    assert report["report"]["backtests"] == 6
    with pytest.raises(ValueError, match="AUTHORIZATION_REQUIRED"):
        executor.run(prepared["execution_id"], dispatch_workspace=workspace)


def test_authentic_repository_antecedent_is_an_internal_source():
    source = historical_source(ROOT)
    request = ResearchRequest.model_validate(
        {
            "schema_version": "1.0",
            "contract_kind": "ResearchRequest",
            "request_id": "pilot_fixture",
            "flow": "FLOW1",
            "objective": "Evaluate a fixed trend-regime hypothesis as a technical exercise",
            "market": {
                "asset": "BTCUSDT",
                "market_type": "spot",
                "timeframe": "1h",
                "requested_years": None,
                "coverage_start_utc": None,
                "coverage_end_utc": None,
            },
            "source_refs": [
                {
                    "reference_id": source.reference_id,
                    "kind": source.kind,
                    "sha256": sha(source.content),
                    "verification": "HASH_VERIFIED",
                    "limitations": ["Internal crossover antecedent; no validation for level rules"],
                }
            ],
            "catalog_context": [],
            "discovery": {
                "statistics_reference_id": None,
                "searches_count": None,
                "period_start_utc": None,
                "period_end_utc": None,
            },
            "max_hypotheses": 1,
            "status": "PREPARED",
            "limitations": [],
            "notes": None,
        }
    )
    require_historical_source(request, {"source_ids": [source.reference_id]})
    assert source_context(request, (source,))[0]["kind"] == "INTERNAL_RESEARCH_ANTECEDENT"
    with pytest.raises(ValueError, match="HISTORICAL_RESEARCH_SOURCE_REQUIRED"):
        require_historical_source(request, {"source_ids": ["unknown"]})
