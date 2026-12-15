from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier

import pytest
from pydantic import ValidationError

from trading_lab_orchestration.agent_store import AgentJournal, SimulationWorkspace
from trading_lab_orchestration.contracts import load_manifest
from trading_lab_orchestration.declarative_dispatch import verify_consumption
from trading_lab_orchestration.execution import Executor
from trading_lab_orchestration.execution_contracts import ExecutionRequest
from trading_lab_orchestration.store import utc_now

ROOT = Path(__file__).parents[2]
PIN = "a" * 64


@pytest.fixture
def prepared(tmp_path, request):
    historical = getattr(request, "param", False)
    if historical:
        workspace = SimulationWorkspace.create_historical_research(tmp_path / "dispatch-fixture")
    else:
        workspace = SimulationWorkspace.create(tmp_path / "synthetic")
    journal = AgentJournal(workspace)
    journal.admit("request_01", "fixture", {"kind": "isolated_dispatch_test"})
    task = workspace.queue.register(
        load_manifest(ROOT / "examples/orchestration/manual_valid.json")
    )
    location = workspace.root / "isolated_fixture"
    candidate, task_id = task["candidate_id"], task["task_id"]
    execution_id, attempt_id = "execution_fixture", "declarative_fixture"
    with workspace.queue.transaction() as conn:
        conn.execute(
            """INSERT INTO attempts(attempt_id,task_id,number,status,repo,root,
            workspace,branch,base_commit,created_at_utc)
            VALUES(?,?,1,'SUCCEEDED',?,?,?,'main',?,?)""",
            (attempt_id, task_id, str(ROOT), str(location), str(location), "b" * 40, utc_now()),
        )
        conn.execute(
            """INSERT INTO executions(execution_id,task_id,attempt_id,intent_sha256,status,
            root,request_sha256,created_at_utc) VALUES(?,?,?,?,'PREPARED',?,?,?)""",
            (execution_id, task_id, attempt_id, PIN, str(location), PIN, utc_now()),
        )
    request = ExecutionRequest.model_validate(
        {
            "schema_version": "1.0",
            "kind": "BacktestExecutionRequest",
            "execution_id": execution_id,
            "task_id": task_id,
            "candidate_id": candidate,
            "implementation_id": attempt_id,
            "implementation_receipt": str(location / "receipt.json"),
            "implementation_receipt_sha256": PIN,
            "implementation_final_files": {},
            "operator_format_repair": None,
            "base_commit": "b" * 40,
            "implementation_request_sha256": PIN,
            "workspace": str(location),
            "experiment": str(location / "experiment.yaml"),
            "results": str(location / "results"),
            "runner_entrypoint": str(location / "runner.py"),
            "runtime_files": {},
            "input_files": {},
            "implementation_origin": "DECLARATIVE_VERIFIED",
            "dispatch_journal": str(workspace.queue.path),
            "declarative_lineage": {
                "source_request_id": "request_01",
                "adapter_version": "1.0.0",
                **dict.fromkeys(
                    (
                        "design_execution_id",
                        "admission_id",
                        "specification_sha256",
                        "manifest_sha256",
                        "capabilities_sha256",
                        "projection_fingerprint",
                        "adapter_sha256",
                        "configuration_sha256",
                        "dataset_sha256",
                    ),
                    PIN,
                ),
            },
            "plan": {
                "schema_version": "1.0",
                "experiment": str(location / "experiment.yaml"),
                "experiment_sha256": PIN,
                "protocol": "StudyBackend v1 / lab_experiment_v1",
                "scope": "DECLARED_RESEARCH_PERIODS" if historical else "SYNTHETIC_TECHNICAL",
                "all_declared_periods_authorized": True,
                "review_note": "Synthetic dispatch persistence test",
                "enable_execution_copy": True,
                "datasets": [
                    {
                        "path": str(location / "dataset"),
                        "dataset_id": PIN,
                        "manifest_sha256": PIN,
                        "parquet_sha256": PIN,
                        "kind": "LOCAL_HISTORICAL" if historical else "SYNTHETIC",
                        "provenance_note": "Fixture only",
                        "provenance_files": {str(location / "origin.json"): PIN},
                    }
                ],
                "max_wall_seconds": 5,
                "validation_timeout_seconds": 5,
                "max_backtests": 1,
                "max_candles": 100,
                "max_dataset_bytes": 2048,
            },
        }
    )
    return workspace, request


@pytest.mark.parametrize("prepared", [True], indirect=True)
def test_historical_dispatch_requires_exact_external_approval(prepared, monkeypatch):
    workspace, request = prepared
    executor = Executor(workspace.queue)
    monkeypatch.setattr(Executor, "_load", lambda self, row: request)
    monkeypatch.setattr(Executor, "_approval", staticmethod(lambda row: {"backtests": 1}))
    with pytest.raises(ValueError, match="EXACT_HUMAN_HISTORICAL_APPROVAL_REQUIRED"):
        executor.authorize_declarative(request.execution_id, workspace=workspace, actor="tester")
    binding = executor.historical_approval_payload(request.execution_id)
    approval = {"authorization_id": "test_only", "actor": "tester", "binding": binding}
    crossed = approval | {"binding": binding | {"candidate_id": "different_candidate"}}
    with pytest.raises(ValueError, match="EXACT_HUMAN_HISTORICAL_APPROVAL_REQUIRED"):
        executor.authorize_declarative(
            request.execution_id, workspace=workspace, actor="tester", historical_approval=crossed
        )
    reference = executor.authorize_declarative(
        request.execution_id, workspace=workspace, actor="tester", historical_approval=approval
    )
    row = executor.get(request.execution_id)
    executor._claim_declarative(row, request, workspace, reference)
    assert verify_consumption(request, PIN) == reference
    with pytest.raises(ValueError, match="NOT_PREPARED"):
        executor._claim_declarative(row, request, workspace, reference)


def test_full_without_permission_does_not_dispatch_and_consumption_is_durable(
    prepared, monkeypatch
):
    workspace, request = prepared
    executor = Executor(workspace.queue)
    # This fixture isolates the dispatch gate from native validation and the process.
    monkeypatch.setattr(Executor, "_load", lambda self, row: request)
    monkeypatch.setattr(Executor, "_approval", staticmethod(lambda row: {"backtests": 1}))
    with pytest.raises(ValueError, match="AUTHORIZATION_REQUIRED"):
        executor.run(request.execution_id, dispatch_workspace=workspace)
    assert executor.get(request.execution_id)["status"] == "PREPARED"
    with pytest.raises(ValueError, match="CONSUMPTION_REQUIRED"):
        verify_consumption(request, PIN)
    reference = executor.authorize_declarative(
        request.execution_id, workspace=workspace, actor="fixture_operator"
    )
    row = executor.get(request.execution_id)
    executor._claim_declarative(row, request, workspace, reference)
    assert Executor(workspace.queue).get(request.execution_id)["status"] == "RUNNING"
    assert verify_consumption(request, PIN) == reference
    with pytest.raises(ValueError, match="NOT_PREPARED"):
        executor._claim_declarative(row, request, workspace, reference)


@pytest.mark.parametrize(
    "field", ["candidate_id", "implementation_receipt_sha256", "configuration"]
)
def test_permission_cannot_authorize_changed_binding(prepared, monkeypatch, field):
    workspace, request = prepared
    executor = Executor(workspace.queue)
    monkeypatch.setattr(Executor, "_load", lambda self, row: request)
    monkeypatch.setattr(Executor, "_approval", staticmethod(lambda row: {"backtests": 1}))
    reference = executor.authorize_declarative(
        request.execution_id, workspace=workspace, actor="fixture_operator"
    )
    if field == "configuration":
        altered = request.model_copy(
            update={
                "declarative_lineage": request.declarative_lineage.model_copy(
                    update={"configuration_sha256": "c" * 64}
                )
            }
        )
    else:
        value = "other_candidate" if field == "candidate_id" else "c" * 64
        altered = request.model_copy(update={field: value})
    row = executor.get(request.execution_id)
    with pytest.raises(ValueError, match="AUTHORIZATION_MISMATCH"):
        executor._claim_declarative(row, altered, workspace, reference)
    assert executor.get(request.execution_id)["status"] == "PREPARED"


def test_contract_rejects_replaced_parquet_and_historical_scope(prepared):
    _, request = prepared
    raw = request.model_dump(mode="json")
    raw["plan"]["datasets"][0]["parquet_sha256"] = "c" * 64
    with pytest.raises(ValidationError, match="original synthetic dataset"):
        ExecutionRequest.model_validate(raw)
    raw = request.model_dump(mode="json")
    raw["plan"]["scope"] = "DECLARED_RESEARCH_PERIODS"
    with pytest.raises(ValidationError, match="original synthetic dataset"):
        ExecutionRequest.model_validate(raw)


def test_concurrent_claim_and_rollback_preserve_one_shot_permission(prepared, monkeypatch):
    workspace, request = prepared
    executor = Executor(workspace.queue)
    monkeypatch.setattr(Executor, "_load", lambda self, row: request)
    monkeypatch.setattr(Executor, "_approval", staticmethod(lambda row: {"backtests": 1}))
    reference = executor.authorize_declarative(
        request.execution_id, workspace=workspace, actor="fixture_operator"
    )
    row = executor.get(request.execution_id)
    with monkeypatch.context() as patch:

        def interrupted(*args, **kwargs):
            raise RuntimeError("interruption before transaction commit")

        patch.setattr(workspace.queue, "_event", interrupted)
        with pytest.raises(RuntimeError, match="interruption"):
            executor._claim_declarative(row, request, workspace, reference)
    assert executor.get(request.execution_id)["status"] == "PREPARED"
    barrier = Barrier(2)

    def claim(_):
        barrier.wait(timeout=10)
        try:
            Executor(workspace.queue)._claim_declarative(row, request, workspace, reference)
        except ValueError as exc:
            return str(exc)
        return "RUNNING"

    with ThreadPoolExecutor(2) as pool:
        outcomes = list(pool.map(claim, range(2)))
    assert sorted(outcomes) == ["DECLARATIVE_DISPATCH_REQUEST_NOT_PREPARED", "RUNNING"]
    assert verify_consumption(request, PIN) == reference
