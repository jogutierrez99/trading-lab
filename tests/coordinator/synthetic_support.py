"""Sealed fixtures only. No runner or strategy is executed to make these bytes."""

import sqlite3
from pathlib import Path

from trading_lab_catalog.models import Bundle, Case, Experiment, Run, Strategy, Version
from trading_lab_catalog.verification import parse, sha
from trading_lab_orchestration.agent_coordinator import binding
from trading_lab_orchestration.audit_contracts import AuditRequest
from trading_lab_orchestration.contracts import canonical
from trading_lab_orchestration.execution import Executor
from trading_lab_orchestration.execution_contracts import (
    DatasetPin,
    ExecutionPlan,
    ExecutionRequest,
)
from trading_lab_orchestration.implementation import Coordinator
from trading_lab_orchestration.workspaces import file_hash, inventory, write_json


def approve(d, stage, payload):
    return d["controller"].journal.approve(
        d["request_id"], stage, binding(payload), actor="fixture_operator"
    )


def execution(d, *, status="SUCCEEDED", seal=True, implementation_operation=1):
    owner = d["controller"]
    impl = owner.journal.operation(d["request_id"], "IMPLEMENTATION", implementation_operation)
    assert impl["status"] == "COMPLETE"
    result = parse(impl["result_json"])
    attempt = Coordinator(d["work"].queue).attempt(result["attempt_id"])
    receipt_path = Path(attempt["error"].removeprefix("Verified receipt: "))
    implementation = parse(receipt_path.read_bytes())
    root = d["work"].root / "synthetic-execution"
    root.mkdir()
    workspace = root / "workspace"
    workspace.mkdir()
    (workspace / "fixture.txt").write_text("SYNTHETIC ONLY; NO BACKTEST WAS RUN")
    inputs = root / "inputs"
    inputs.mkdir()
    dataset = inputs / "dataset.parquet"
    dataset.write_bytes(d["raw"])
    provenance = inputs / "provenance.json"
    write_json(provenance, {"scope": "SYNTHETIC_FIXTURE", "not_market_data": True})
    manifest = inputs / "dataset-manifest.json"
    write_json(manifest, {"scope": "SYNTHETIC_ONLY", "file_sha256": file_hash(dataset)})
    experiment = inputs / "experiment.yaml"
    experiment.write_text("scope: SYNTHETIC_FIXTURE_NOT_EXECUTABLE\n")
    runner = inputs / "never-run.py"
    runner.write_text("raise AssertionError('No runner is authorized by this fixture')\n")
    pin = DatasetPin(
        path=str(dataset),
        dataset_id=sha(d["raw"]),
        manifest_sha256=file_hash(manifest),
        parquet_sha256=file_hash(dataset),
        kind="SYNTHETIC",
        provenance_note="Artificial fixture",
        provenance_files={str(provenance): file_hash(provenance)},
    )
    plan = ExecutionPlan(
        schema_version="1.0",
        experiment=str(experiment),
        experiment_sha256=file_hash(experiment),
        protocol="StudyBackend v1 / lab_experiment_v1",
        scope="SYNTHETIC_TECHNICAL",
        all_declared_periods_authorized=True,
        review_note="Host synthetic fixture only",
        enable_execution_copy=True,
        datasets=[pin],
        max_wall_seconds=10,
        validation_timeout_seconds=10,
        max_backtests=3,
        max_candles=20000,
        max_dataset_bytes=65536,
    )
    request = ExecutionRequest(
        schema_version="1.0",
        kind="BacktestExecutionRequest",
        execution_id="execution_synthetic",
        task_id=result["task_id"],
        candidate_id=result["candidate_id"],
        implementation_id=result["attempt_id"],
        implementation_receipt=str(receipt_path),
        implementation_receipt_sha256=file_hash(receipt_path),
        implementation_final_files=implementation["files"],
        operator_format_repair=None,
        base_commit=attempt["base_commit"],
        implementation_request_sha256=attempt["request_sha256"],
        workspace=str(workspace),
        experiment=str(experiment),
        results=str(root / "results"),
        runner_entrypoint=str(runner),
        runtime_files={str(runner): file_hash(runner)},
        input_files={
            str(dataset): file_hash(dataset),
            str(manifest): file_hash(manifest),
            str(provenance): file_hash(provenance),
            str(experiment): file_hash(experiment),
        },
        plan=plan,
    )
    write_json(root / "request.json", request.model_dump(mode="json"))
    write_json(root / "workspace-files.json", inventory(workspace))
    write_json(root / "adaptations.json", {"mode": "SYNTHETIC_FIXTURE_ONLY"})
    (root / "implementation-receipt.json").write_bytes(receipt_path.read_bytes())
    run = root / "results/sim_experiment/sim_run"
    run.mkdir(parents=True)
    write_json(
        run / "run.json",
        {
            "kind": "lab_experiment_v1",
            "experiment_id": "sim_experiment",
            "run_id": "sim_run",
            "expected_backtests": 3,
        },
    )
    write_json(run / "outcome.json", {"status": "COMPLETE", "backtests": 3})
    write_json(
        run / "summary.json",
        {
            "total_backtests": 3,
            "valid_backtests": 3,
            "failed_backtests": 0,
            "filter_rejected_backtests": 3,
            "survivors": 0,
            "configurations": 1,
        },
    )
    for name in ("plan", "resolved", "provenance", "environment"):
        write_json(run / (name + ".json"), {"synthetic_fixture": True, "no_calculation": True})
    costs = {
        k: getattr(d["spec"].manifest.execution_assumptions, k)
        for k in ("trading_fee_pct", "slippage_pct", "spread_pct")
    }
    with sqlite3.connect(run / "ledger.sqlite") as c:
        c.execute("CREATE TABLE experiments(id,status,result_sha256,metadata)")
        for segment in ("train", "validation", "test"):
            child = run / segment
            child.mkdir()
            (child / "equity.parquet").write_bytes(
                b"SYNTHETIC placeholder, never a calculated curve"
            )
            period = getattr(d["spec"].manifest.evaluation_plan, segment).model_dump(mode="json")
            metadata = {
                "symbol": "BTCUSDT",
                "timeframe": "1h",
                "mode": "LONG_ONLY",
                "period": segment,
                "scenario": "BASE",
                "start": period["start"],
                "end": period["end"],
                "costs": costs,
                "parameters": {"window": 20},
            }
            metrics = {
                **metadata,
                "backtest_id": segment,
                "strategy": d["plan"].target,
                "strategy_version": "1.0.0",
                "closed_trades": 0,
                "profit_factor": None,
                "sharpe": None,
                "return_pct": 0.0,
                "max_drawdown_pct": 0.0,
                "win_rate_pct": None,
                "starting_equity": 10000.0,
                "status": "completed",
            }
            write_json(
                child / "result.json",
                {
                    "metrics": metrics,
                    "trades": [],
                    "rejections": [],
                    "equity_sha256": file_hash(child / "equity.parquet"),
                },
            )
            c.execute(
                "INSERT INTO experiments VALUES(?,?,?,?)",
                (segment, "completed", file_hash(child / "result.json"), canonical(metadata)),
            )
    (run / "metrics.csv").write_text(
        "backtest_id,filter_status\ntrain,FAIL\nvalidation,FAIL\ntest,FAIL\n"
    )
    (run / "leaderboard.csv").write_text("filter_status\nFAIL\n")
    artifacts = {
        p.relative_to(root).as_posix(): file_hash(p) for p in root.rglob("*") if p.is_file()
    }
    verification = root / "verification"
    verification.mkdir()
    receipt = {
        "execution_id": request.execution_id,
        "task_id": request.task_id,
        "candidate_id": request.candidate_id,
        "implementation_id": request.implementation_id,
        "source_attempt_id": request.implementation_id,
        "manual_repair_id": None,
        "implementation_origin": "CODEX_CLI",
        "base_commit": request.base_commit,
        "request_sha256": file_hash(root / "request.json"),
        "implementation_receipt_sha256": file_hash(receipt_path),
        "implementation_final_files": implementation["files"],
        "run_id": "sim_run",
        "execution_status": "SUCCEEDED",
        "process": {"exit_code": 0, "timed_out": False},
        "artifacts_sha256": artifacts,
        "scope": "SYNTHETIC_FIXTURE_NOT_AN_EXECUTED_BACKTEST",
    }
    write_json(verification / "receipt.json", receipt)
    with d["work"].queue.transaction() as c:
        c.execute(
            """INSERT INTO executions(execution_id,task_id,attempt_id,intent_sha256,status,root,
            request_sha256,seal_sha256,created_at_utc,error) VALUES(?,?,?,?,?,?,?,?,?,?)""",
            (
                request.execution_id,
                request.task_id,
                request.implementation_id,
                "fixture-intent",
                status,
                str(root),
                file_hash(root / "request.json"),
                Executor._seal(root) if seal else None,
                "fixture",
                "Execution receipt: " + str(verification / "receipt.json"),
            ),
        )
    evidence = {
        "mode": "SYNTHETIC_SEALED_EXECUTION",
        "manifest_sha256": sha(d["spec"].manifest.snapshot().encode()),
        "implementation_operation": implementation_operation,
        "execution_id": request.execution_id,
        "execution_receipt_sha256": file_hash(verification / "receipt.json"),
    }
    audit = AuditRequest(
        task_id=request.task_id,
        candidate_id=request.candidate_id,
        implementation_id=request.implementation_id,
        execution_id=request.execution_id,
        experiment_id="sim_experiment",
        run_id="sim_run",
        execution_receipt=str(verification / "receipt.json"),
        execution_receipt_sha256=evidence["execution_receipt_sha256"],
        resolved_configuration_sha256=file_hash(run / "resolved.json"),
        dataset_manifest_sha256={pin.dataset_id: pin.manifest_sha256},
        max_files=1000,
        max_total_bytes=16 * 1024 * 1024,
    )
    return evidence, audit, run


def primary(d, audit):
    op = d["controller"].journal.operation(d["request_id"], "BACKTEST")
    artifacts = d["work"].root / "audits"
    inputs = {
        "request": audit.model_dump(mode="json"),
        "artifacts": str(artifacts),
        "execution_sha": op["result_sha"],
    }
    permit = approve(d, "AUDIT_PRIMARY", inputs)
    return d["controller"].audit_primary(d["request_id"], permit, audit, artifacts)


def validation_catalogue(d, audit, run, *, holdout="CONSUMED"):
    # Fixture construction is separate from coordinator runtime: it never ingests.
    from trading_lab_catalog.store import Store
    from trading_lab_orchestration.agent_coordinator import AgentCoordinator

    store = Store(d["work"].root / "audit-catalogue/strategy-catalog.sqlite3")
    store.init()
    strategy = Strategy(
        id="sim_s", name="SYNTHETIC", description="Not economic evidence", source="fixture"
    )
    version = Version(
        id="sim_v",
        strategy_id="sim_s",
        semantic_version="1.0.0",
        implementation_reference="synthetic",
        code_sha256="a" * 64,
    )
    exp = Experiment(
        id="sim_experiment",
        version_id="sim_v",
        hypothesis="Synthetic only",
        market_type="spot",
        asset="BTCUSDT",
        timeframe="1h",
        direction="LONG_ONLY",
        parameters={"window": 20},
        configuration_sha256=audit.resolved_configuration_sha256,
        dataset_sha256=next(iter(audit.dataset_manifest_sha256.values())),
        experimental_protocol=audit.protocol,
        risk={"risk_per_trade_pct": 0.5},
        execution_assumptions={"entry_timing": "NEXT_OPEN"},
        holdout=holdout,
        capital_policy="RESET_PER_SEGMENT",
    )
    receipt = Path(audit.execution_receipt)
    row = Run(
        id="sim_run",
        experiment_id="sim_experiment",
        engine="synthetic_fixture",
        engine_version="1",
        job_sha256=sha((run.parents[2] / "request.json").read_bytes()),
        status="COMPLETE",
        kind="SYNTHETIC",
        evidence_reference="private host fixture",
        evidence_sha256=file_hash(receipt),
        audit_status="UNVERIFIED",
    )
    cases = []
    for segment in ("train", "validation", "test"):
        m = parse((run / segment / "result.json").read_bytes())["metrics"]
        cases.append(
            Case.model_validate_json(
                canonical(
                    {
                        "id": segment,
                        "run_id": "sim_run",
                        "segment": segment,
                        "scenario": "BASE",
                        "period_start_utc": m["start"],
                        "period_end_utc": m["end"],
                        "warmup_bars": d["spec"].manifest.data_requirements.warmup_bars,
                        "trades": 0,
                        "net_return_pct": 0.0,
                        "max_drawdown_pct": 0.0,
                        "win_rate_pct": None,
                        "profit_factor": None,
                        "capital_initial": 10000.0,
                        "costs": m["costs"],
                        "metrics": {"sharpe": None},
                        "audit_status": "UNVERIFIED",
                    }
                )
            )
        )
    store.ingest(
        Bundle(
            strategies=[strategy],
            versions=[version],
            experiments=[exp],
            runs=[row],
            case_results=cases,
        ),
        source="synthetic coordinator fixture",
    )
    d["controller"] = AgentCoordinator(d["work"], store.path)
    d["validation_catalogue"] = store.path


def validation(d, provider=None):
    from trading_lab_agents.validator_provider import FakeValidatorProvider

    owner = d["controller"]
    source = owner.prepared_audit(d["request_id"])
    verdict = source.verdict()
    raw = canonical(
        {
            "schema_version": "1.0",
            "contract_kind": "ValidationRequest",
            "request_id": d["request_id"],
            "source_run_ids": [verdict.run_id],
            "audits": [
                {
                    "run_id": verdict.run_id,
                    "audit_id": verdict.audit_id,
                    "verdict_sha256": source.snapshot()["expected_sha256"],
                }
            ],
            "expected_checkpoint": None,
        }
    ).encode()
    provider = provider or FakeValidatorProvider()
    inputs = {
        "validation_hex": raw.hex(),
        "sources": [source.snapshot()],
        "fake_scenario": provider._scenario,
        "fake_response": provider._response.hex() if provider._response is not None else None,
    }
    permit = approve(d, "AUDIT", inputs)
    result = owner.validate(d["request_id"], permit, raw, (source,), provider=provider)
    return result, raw, source, permit, provider
