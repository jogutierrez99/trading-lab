"""Publish verified synthetic facts to the existing catalogue and consult the dossier."""

from pathlib import Path

from quant_lab.config import load_yaml
from quant_lab.lab_schema import Experiment
from trading_lab_catalog.models import Bundle
from trading_lab_catalog.store import Store as CatalogueStore
from trading_lab_catalog.verification import parse, sha

from .agent_evidence import bounded, execution_reference, verify_execution
from .audit import Auditor
from .audit_contracts import AuditRequest
from .contracts import canonical
from .execution import Executor
from .execution_contracts import DECLARATIVE_ORIGIN, HISTORICAL_SCOPE
from .execution_inputs import resolve_implementation


def execution_inputs(owner, request_id, execution_id):
    """Derive the post-run review inputs from a terminal native execution."""
    row = Executor(owner.workspace.queue).get(execution_id)
    if row["status"] != "SUCCEEDED" or not row["error"].startswith("Execution receipt: "):
        raise ValueError("COMPLETED_DECLARATIVE_EXECUTION_REQUIRED")
    receipt_path = Path(row["error"].removeprefix("Execution receipt: "))
    raw = bounded(owner, receipt_path)
    receipt = parse(raw)
    if receipt.get("implementation_origin") != DECLARATIVE_ORIGIN:
        raise ValueError("DECLARATIVE_ORIGIN_REQUIRED")
    lineage = receipt["declarative_lineage"]
    root = Path(row["root"])
    frozen = parse(bounded(owner, root / "request.json"))
    historical = frozen["plan"]["scope"] == HISTORICAL_SCOPE
    reference = {
        "mode": "HISTORICAL_SEALED_EXECUTION" if historical else "SYNTHETIC_SEALED_EXECUTION",
        "execution_id": execution_id,
        "execution_receipt_sha256": sha(raw),
        "manifest_sha256": lineage["manifest_sha256"],
        "implementation_operation": 1,
    }
    verified = verify_execution(owner, request_id, reference)
    run_id = receipt["run_id"]
    experiment_path = Path(frozen["plan"]["experiment"])
    bounded(owner, experiment_path)
    experiment = load_yaml(experiment_path, Experiment).experiment_id
    result = root / "results" / experiment / run_id
    audit = AuditRequest(
        task_id=verified["task_id"],
        candidate_id=verified["candidate_id"],
        implementation_id=verified["attempt_id"],
        execution_id=execution_id,
        experiment_id=experiment,
        run_id=run_id,
        execution_receipt=str(receipt_path),
        execution_receipt_sha256=sha(raw),
        resolved_configuration_sha256=sha(bounded(owner, result / "resolved.json")),
        dataset_manifest_sha256={
            d["dataset_id"]: d["manifest_sha256"] for d in frozen["plan"]["datasets"]
        },
        max_files=1000,
        max_total_bytes=16 * 1024 * 1024,
    )
    return reference, audit


def _verified_audit(owner, request_id):
    row = owner.journal.operation(request_id, "BACKTEST")
    primary = owner.journal.operation(request_id, "AUDIT_PRIMARY")
    if not row or not primary or row["status"] != "COMPLETE" or primary["status"] != "COMPLETE":
        raise ValueError("COMPLETED_PRIMARY_AUDIT_REQUIRED")
    execution, proof = parse(row["result_json"]), parse(primary["result_json"])
    if execution.get("implementation_origin") != DECLARATIVE_ORIGIN:
        raise ValueError("DECLARATIVE_ORIGIN_REQUIRED")
    if verify_execution(owner, request_id, execution_reference(execution)) != execution:
        raise ValueError("DECLARATIVE_EXECUTION_CHANGED")
    inspected = Auditor(owner.workspace.queue).inspect(proof["audit_id"])
    raw = bounded(owner, Path(inspected["root"]) / "audit_verdict.json")
    verdict = parse(raw)
    if (
        sha(raw) != proof["verdict_sha256"]
        or verdict["audit_status"] != "COMPLETED_WITH_LIMITATIONS"
        or verdict["execution_id"] != execution["execution_id"]
        or verdict["implementation_id"] != execution["attempt_id"]
        or verdict["run_id"] != proof["run_id"]
        or verdict["observations"]["hypothesis_manifest_sha256"] != execution["manifest_sha256"]
        or verdict["observations"]["implementation_origin"] != DECLARATIVE_ORIGIN
    ):
        raise ValueError("DECLARATIVE_AUDIT_LINEAGE_MISMATCH")
    return execution, proof, verdict


def ingest_catalogue(owner, request_id):
    """Ingest projections of audited native cases without granting catalogue accreditation."""
    execution, proof, verdict = _verified_audit(owner, request_id)
    _, implementation, _, receipt = resolve_implementation(
        owner.workspace.queue, execution["attempt_id"]
    )
    lineage = receipt["lineage"]
    obs = verdict["observations"]
    results = obs["native_results"]
    if not results:
        raise ValueError("DECLARATIVE_NATIVE_CASES_REQUIRED")
    first = results[0]["metadata"]
    manifest = implementation.hypothesis_manifest
    market = manifest.execution_assumptions.market_mode
    run_id = verdict["run_id"]
    strategy_id = "declarative_ohlcv"
    version_id = "version-" + receipt["candidate_evidence_id"]
    config_sha = verdict["references"]["native:resolved.json"]["sha256"]
    cases = []
    for row in results:
        meta, metrics = row["metadata"], row["result"]["metrics"]
        for key in ("parameters", "symbol", "timeframe", "mode", "strategy_version"):
            if meta[key] != first[key]:
                raise ValueError("DECLARATIVE_CATALOGUE_CONDITION_MISMATCH")
        cases.append(
            {
                "id": row["backtest_id"],
                "run_id": run_id,
                "segment": meta["period"],
                "scenario": meta["scenario"],
                "period_start_utc": meta["start"],
                "period_end_utc": meta["end"],
                "warmup_bars": manifest.data_requirements.warmup_bars,
                "trades": metrics["closed_trades"],
                "net_return_pct": metrics["return_pct"],
                "max_drawdown_pct": metrics["max_drawdown_pct"],
                "win_rate_pct": metrics["win_rate_pct"],
                "profit_factor": metrics["profit_factor"],
                "capital_initial": metrics["starting_equity"],
                "costs": meta["costs"],
                "audit_status": "UNVERIFIED",
            }
        )
    bundle = Bundle.model_validate_json(
        canonical(
            {
                "schema_version": "1.0",
                "strategies": [
                    {
                        "id": strategy_id,
                        "name": strategy_id,
                        "description": "Closed declarative OHLCV strategy",
                        "source": DECLARATIVE_ORIGIN,
                    }
                ],
                "versions": [
                    {
                        "id": version_id,
                        "strategy_id": strategy_id,
                        "semantic_version": first["strategy_version"],
                        "implementation_reference": execution["attempt_id"],
                        "git_commit": receipt["base_commit"],
                        "code_sha256": lineage["adapter_sha256"],
                        "configuration_sha256": lineage["configuration_sha256"],
                    }
                ],
                "experiments": [
                    {
                        "id": verdict["experiment_id"],
                        "version_id": version_id,
                        "hypothesis": manifest.market_hypothesis,
                        "market_type": market,
                        "asset": first["symbol"],
                        "timeframe": first["timeframe"],
                        "direction": first["mode"],
                        "parameters": first["parameters"],
                        "configuration_sha256": config_sha,
                        "dataset_sha256": lineage["dataset_sha256"],
                        "experimental_protocol": obs["protocol"],
                        "risk": {},
                        "execution_assumptions": {},
                        "holdout": "UNOBSERVED"
                        if manifest.evaluation_plan.holdout_status == "UNOBSERVED_DECLARED"
                        else manifest.evaluation_plan.holdout_status,
                        "capital_policy": implementation.specification.capital_policy,
                    }
                ],
                "runs": [
                    {
                        "id": run_id,
                        "experiment_id": verdict["experiment_id"],
                        "engine": "StudyBackend",
                        "engine_version": "1",
                        "execution_commit": receipt["base_commit"],
                        "job_sha256": execution["execution_request_sha256"],
                        "status": "COMPLETE",
                        "kind": "SYNTHETIC" if execution["synthetic"] else "HISTORICAL",
                        "evidence_reference": "execution_receipt",
                        "evidence_sha256": execution["execution_receipt_sha256"],
                        "audit_status": "UNVERIFIED",
                    }
                ],
                "case_results": cases,
            }
        )
    )
    store = CatalogueStore(owner.catalogue)
    result = store.ingest(bundle, f"declarative-audit:{proof['verdict_sha256']}")
    return result | {"run_id": run_id, "verdict_sha256": proof["verdict_sha256"]}


def result(owner, request_id):
    """Read persisted execution, primary audit and optional consultative assessment."""
    execution, proof, verdict = _verified_audit(owner, request_id)
    _, delivery, _, receipt = resolve_implementation(owner.workspace.queue, execution["attempt_id"])
    manifest = delivery.hypothesis_manifest
    assessment = owner.journal.operation(request_id, "AUDIT")
    assessment_record = None
    if assessment is not None:
        saved = assessment["result_json"]
        if saved is not None and sha(saved.encode()) != assessment["result_sha"]:
            raise ValueError("DECLARATIVE_ASSESSMENT_CHANGED")
        assessment_record = {
            "status": assessment["status"],
            "result": parse(saved) if saved is not None else None,
            "result_sha256": assessment["result_sha"],
        }
    result = {
        "study_id": request_id,
        "design_candidate_id": delivery.specification.research_hypothesis_id,
        "strategy_version": receipt["lineage"]["adapter_version"],
        "instrument": manifest.data_requirements.assets[0],
        "timeframe": manifest.data_requirements.timeframe,
        "periods_and_selection": manifest.evaluation_plan.model_dump(mode="json"),
        "parameters": manifest.parameter_space.model_dump(mode="json"),
        "rules": manifest.signal_spec.model_dump(mode="json"),
        "execution": execution,
        "audit": proof,
        "assessment": assessment_record,
        "cases": [
            {"backtest_id": row["backtest_id"], "metrics": row["result"]["metrics"]}
            for row in verdict["observations"]["native_results"]
        ],
        "authorizes_execution": False,
    }
    if not execution["synthetic"]:
        dataset = verdict["observations"]["dataset_identity"][0]
        result["dataset"] = {
            key: dataset[key]
            for key in (
                "dataset_id",
                "manifest_sha256",
                "parquet_sha256",
                "kind",
                "provenance_note",
            )
        }
    return result
