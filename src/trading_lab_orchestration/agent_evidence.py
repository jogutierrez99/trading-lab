"""Resolve sealed synthetic evidence using existing read-only source verifiers.

No runner, downloader, execution preparation, catalogue ingestion or model transport.
The embedding host supplies disposable fixtures; this module never invents results.
"""

from pathlib import Path

from trading_lab_agents.coordination_models import (
    HistoricalExecutionReference,
    SyntheticExecutionReference,
)
from trading_lab_agents.designer_models import strict_json
from trading_lab_agents.validator_evidence import AuditDocument, PreparedAudit
from trading_lab_catalog.verification import parse, sha

from .agent_store import safe_path
from .audit import Auditor
from .audit_contracts import AuditRequest
from .contracts import canonical
from .execution import Executor
from .execution_contracts import DECLARATIVE_ORIGIN, HISTORICAL_SCOPE, ExecutionRequest
from .execution_inputs import resolve_implementation


def bounded(owner, path, *, maximum=2 * 1024 * 1024):
    path = safe_path(owner.workspace.root, path)
    if not path.is_file() or not 0 <= path.stat().st_size <= maximum:
        raise ValueError("BOUNDED_SYNTHETIC_EVIDENCE_REQUIRED")
    raw = path.read_bytes()
    if len(raw) > maximum:
        raise ValueError("BOUNDED_SYNTHETIC_EVIDENCE_REQUIRED")
    return raw


def reference(evidence):
    if type(evidence) is not dict:
        raise ValueError("SYNTHETIC_EXECUTION_EVIDENCE_REQUIRED")
    if evidence.get("mode") == "HISTORICAL_SEALED_EXECUTION":
        return strict_json(canonical(evidence).encode(), HistoricalExecutionReference)
    try:
        return strict_json(canonical(evidence).encode(), SyntheticExecutionReference)
    except ValueError:
        raise ValueError("SYNTHETIC_EXECUTION_EVIDENCE_REQUIRED") from None


def verify_execution(owner, request_id, evidence):
    ref = reference(evidence)
    store = owner.workspace.queue
    with store.connection() as c:
        row = c.execute(
            "SELECT * FROM executions WHERE execution_id=?", (ref.execution_id,)
        ).fetchone()
    if row is None:
        raise ValueError("EXECUTION_NOT_REGISTERED")
    row = dict(row)
    if row["status"] != "SUCCEEDED":
        raise ValueError(
            "EXECUTION_UNKNOWN"
            if row["status"] in {"RUNNING", "UNKNOWN", "PREPARED"}
            else "EXECUTION_NOT_SUCCEEDED"
        )
    root = safe_path(owner.workspace.root, row["root"])
    raw = bounded(owner, root / "request.json", maximum=65536)
    if sha(raw) != row["request_sha256"] or row["seal_sha256"] is None:
        raise ValueError("EXECUTION_SEAL_REQUIRED")
    # Parse duplicate keys/non-finite values before the historical model.
    parse(raw)
    request = ExecutionRequest.model_validate_json(raw)
    historical = type(ref) is HistoricalExecutionReference
    if historical and request.implementation_origin != DECLARATIVE_ORIGIN:
        raise ValueError("HISTORICAL_DECLARATIVE_EVIDENCE_REQUIRED")
    if request.implementation_origin == DECLARATIVE_ORIGIN:
        from .declarative_dispatch import verify_consumption

        lineage = request.declarative_lineage
        if (
            lineage.source_request_id != request_id
            or lineage.manifest_sha256 != ref.manifest_sha256
            or ref.implementation_operation != 1
            or Path(request.dispatch_journal) != store.path
        ):
            raise ValueError("DECLARATIVE_EXECUTION_LINEAGE_MISMATCH")
        verify_consumption(request, row["request_sha256"], terminal=True)
        _, declaration, _, _ = resolve_implementation(store, request.implementation_id)
        spec = declaration.specification
        result = {
            "task_id": request.task_id,
            "candidate_id": declaration.candidate_id,
            "attempt_id": request.implementation_id,
        }
    else:
        spec = owner.specification(request_id)
        operation = owner.journal.operation(
            request_id, "IMPLEMENTATION", ref.implementation_operation
        )
        if operation is None or operation["status"] != "COMPLETE":
            raise ValueError("VERIFIED_IMPLEMENTATION_REQUIRED")
        result = parse(operation["result_json"])
        if result["implementation_status"] != "SUCCEEDED":
            raise ValueError("VERIFIED_IMPLEMENTATION_REQUIRED")
    if ref.manifest_sha256 != sha(spec.manifest.snapshot().encode()):
        raise ValueError("EXECUTION_SCIENTIFIC_IDENTITY_MISMATCH")
    if (row["attempt_id"], row["task_id"], row["manual_repair_id"]) != (
        result["attempt_id"],
        result["task_id"],
        None,
    ):
        raise ValueError("EXECUTION_IMPLEMENTATION_LINEAGE_MISMATCH")
    if (request.task_id, request.candidate_id, request.implementation_id) != (
        result["task_id"],
        result["candidate_id"],
        result["attempt_id"],
    ) or request.plan.scope != (HISTORICAL_SCOPE if historical else "SYNTHETIC_TECHNICAL"):
        raise ValueError("COORDINATED_EXECUTION_LINEAGE_OR_SCOPE_MISMATCH")
    if any(
        d.kind != ("LOCAL_HISTORICAL" if historical else "SYNTHETIC") for d in request.plan.datasets
    ):
        raise ValueError("COORDINATED_DATASET_SCOPE_MISMATCH")
    paths = [
        request.workspace,
        request.results,
        request.experiment,
        request.runner_entrypoint,
        request.implementation_receipt,
        *request.input_files,
        *request.runtime_files,
    ]
    for dataset in request.plan.datasets:
        paths.extend([dataset.path, *dataset.provenance_files])
    for path in paths:
        safe_path(owner.workspace.root, path)
    # Pre-bound every tree the original source validator will inspect.
    workspace = Path(request.workspace)
    files = list(workspace.rglob("*"))
    if len(files) > 1000:
        raise ValueError("EXECUTION_EVIDENCE_LIMIT")
    total = 0
    for file in files:
        safe_path(owner.workspace.root, file)
        if file.is_file():
            total += file.stat().st_size
    if total > 16 * 1024 * 1024:
        raise ValueError("EXECUTION_EVIDENCE_LIMIT")
    for name in ("workspace-files.json", "adaptations.json", "implementation-receipt.json"):
        bounded(owner, root / name)
    verified = Executor(store)._load(row)  # read-only, never prepare/validate/run
    attempt, implementation, receipt_path, receipt = resolve_implementation(
        store, verified.implementation_id
    )
    if implementation.hypothesis_manifest != spec.manifest:
        raise ValueError("EXECUTION_SCIENTIFIC_IDENTITY_MISMATCH")
    prefix = "Execution receipt: "
    if not row["error"] or not row["error"].startswith(prefix):
        raise ValueError("EXECUTION_RECEIPT_REQUIRED")
    path = safe_path(root, row["error"][len(prefix) :])
    if path.name != "receipt.json":
        raise ValueError("EXECUTION_RECEIPT_REQUIRED")
    raw_receipt = bounded(owner, path)
    if sha(raw_receipt) != ref.execution_receipt_sha256:
        raise ValueError("EXECUTION_RECEIPT_CHANGED")
    proof = parse(raw_receipt)
    declarative = request.implementation_origin == DECLARATIVE_ORIGIN
    if declarative and (
        proof.get("implementation_origin") != DECLARATIVE_ORIGIN
        or proof.get("declarative_lineage") != lineage.model_dump(mode="json")
    ):
        raise ValueError("DECLARATIVE_EXECUTION_RECEIPT_LINEAGE_MISMATCH")
    for key, value in {
        "execution_id": ref.execution_id,
        "task_id": result["task_id"],
        "candidate_id": result["candidate_id"],
        "implementation_id": result["attempt_id"],
        "execution_status": "SUCCEEDED",
        "base_commit": attempt["base_commit"],
        "request_sha256": row["request_sha256"],
        "implementation_receipt_sha256": sha(bounded(owner, receipt_path)),
    }.items():
        if proof.get(key) != value:
            raise ValueError("EXECUTION_RECEIPT_LINEAGE_MISMATCH")
    artifacts = proof.get("artifacts_sha256")
    if type(artifacts) is not dict or not 1 <= len(artifacts) <= 512:
        raise ValueError("EXECUTION_EVIDENCE_LIMIT")
    total = 0
    for name, expected in artifacts.items():
        raw_file = bounded(owner, safe_path(root, root / name))
        total += len(raw_file)
        if sha(raw_file) != expected or total > 16 * 1024 * 1024:
            raise ValueError("EXECUTION_ARTIFACT_CHANGED_OR_LIMIT")
    verified_result = {
        "status": "COMPLETE",
        "error_code": None,
        **ref.model_dump(mode="json"),
        "task_id": result["task_id"],
        "candidate_id": result["candidate_id"],
        "attempt_id": result["attempt_id"],
        "execution_request_sha256": row["request_sha256"],
        "execution_seal_sha256": row["seal_sha256"],
        "receipt_reference": str(path),
        "base_commit": attempt["base_commit"],
        "synthetic": not historical,
        "economic_verdict": "NO_DECISION",
    }
    if declarative:
        verified_result["implementation_origin"] = DECLARATIVE_ORIGIN
        verified_result["declarative_lineage"] = lineage.model_dump(mode="json")
    return verified_result


def primary_audit(owner, request_id, permission, request, artifacts):
    if type(request) is not AuditRequest or request.review_mode != "DETERMINISTIC_ONLY":
        raise ValueError("DETERMINISTIC_AUDIT_REQUEST_REQUIRED")
    if request.max_files > 1000 or request.max_total_bytes > 16 * 1024 * 1024:
        raise ValueError("COORDINATED_AUDIT_LIMIT")
    previous = owner.journal.operation(request_id, "BACKTEST")
    if previous is None or previous["status"] != "COMPLETE":
        raise ValueError("PREPARED_EXECUTION_EVIDENCE_REQUIRED")
    execution = parse(previous["result_json"])
    if (
        request.execution_id != execution["execution_id"]
        or request.execution_receipt_sha256 != execution["execution_receipt_sha256"]
        or request.execution_receipt != execution["receipt_reference"]
        or request.task_id != execution["task_id"]
        or request.candidate_id != execution["candidate_id"]
        or request.implementation_id != execution["attempt_id"]
    ):
        raise ValueError("AUDIT_EXECUTION_LINEAGE_MISMATCH")
    artifacts = safe_path(owner.workspace.root, artifacts)
    inputs = {
        "request": request.model_dump(mode="json"),
        "artifacts": str(artifacts),
        "execution_sha": previous["result_sha"],
    }

    def probe():
        verify_execution(
            owner, request_id, reference(execution_reference(execution)).model_dump(mode="json")
        )

    def invoke():
        output = Auditor(owner.workspace.queue).run(request, artifacts)
        return primary_result(execution, output)

    return owner._local_stage(request_id, "AUDIT_PRIMARY", inputs, permission, invoke, probe=probe)


def execution_reference(execution):
    return {k: execution[k] for k in SyntheticExecutionReference.model_fields}


def primary_result(execution, output):
    verdict = output["verdict"]
    if output["status"] != "COMPLETED_WITH_LIMITATIONS":
        return {
            "status": "BLOCKED",
            "error_code": "BLOCKED_EVIDENCE",
            "audit_id": output["audit_id"],
            "verdict_sha256": output["verdict_sha256"],
        }
    if verdict["observations"].get("hypothesis_manifest_sha256") != execution["manifest_sha256"]:
        raise ValueError("AUDIT_SCIENTIFIC_IDENTITY_MISMATCH")
    return {
        "status": "COMPLETE",
        "error_code": None,
        "audit_id": output["audit_id"],
        "run_id": verdict["run_id"],
        "execution_id": execution["execution_id"],
        "verdict_sha256": output["verdict_sha256"],
        "manifest_sha256": execution["manifest_sha256"],
        "economic_verdict": "NO_DECISION",
    }


def reconcile_primary(owner, request_id, permission):
    from .processes import coordinator_lock

    row = owner.journal.operation(request_id, "AUDIT_PRIMARY")
    if row is None:
        raise ValueError("NO_UNCERTAIN_OPERATION")
    expected = owner.reconciliation_binding(request_id, "AUDIT_PRIMARY", "VERIFY_EXISTING_AUDIT")
    with owner._lock, coordinator_lock(owner.workspace.root / "agents.lock"):
        with owner.workspace.queue.connection() as c:
            owner.journal.permission(c, permission, request_id, "RECONCILE", expected)
        execution = parse(owner.journal.operation(request_id, "BACKTEST")["result_json"])
        verify_execution(owner, request_id, execution_reference(execution))
        inputs = parse(row["input_json"])
        request = AuditRequest.model_validate_json(canonical(inputs["request"]))
        with owner.workspace.queue.connection() as c:
            audit = c.execute(
                "SELECT * FROM audits WHERE intent_sha256=?",
                (sha(canonical(request.model_dump(mode="json")).encode()),),
            ).fetchone()
        if audit is None or audit["status"] == "PREPARED":
            raise ValueError("NO_COMPLETE_PRIMARY_AUDIT")
        safe_path(owner.workspace.root, audit["root"])
        result = primary_result(
            execution, Auditor(owner.workspace.queue).inspect(audit["audit_id"])
        )
        owner.journal.reconcile(
            request_id,
            "AUDIT_PRIMARY",
            permission,
            expected,
            result,
            {"book": None, "resolution": "EXISTING_AUDIT_ONLY"},
        )
    return owner.inspect(request_id, "AUDIT_PRIMARY")


def prepared_audit(owner, request_id):
    row = owner.journal.operation(request_id, "AUDIT_PRIMARY")
    if row is None or row["status"] != "COMPLETE":
        raise ValueError("DETERMINISTIC_AUDIT_REQUIRED")
    proof = parse(row["result_json"])
    output = Auditor(owner.workspace.queue).inspect(proof["audit_id"])
    if output["status"] != "COMPLETED_WITH_LIMITATIONS":
        raise ValueError("BLOCKED_EVIDENCE")
    root = safe_path(owner.workspace.root, output["root"])
    raw = bounded(owner, root / "audit_verdict.json")
    if sha(raw) != proof["verdict_sha256"]:
        raise ValueError("PRIMARY_VERDICT_CHANGED")
    verdict = parse(raw)
    if verdict["observations"].get("hypothesis_manifest_sha256") != proof["manifest_sha256"]:
        raise ValueError("AUDIT_SCIENTIFIC_IDENTITY_MISMATCH")
    documents, total = [], 0
    for key, ref in verdict["references"].items():
        content = bounded(owner, ref["path"])
        total += len(content)
        if sha(content) != ref["sha256"] or total > 16 * 1024 * 1024:
            raise ValueError("AUDIT_SOURCE_CHANGED_OR_LIMIT")
        documents.append(AuditDocument(key, content))
    return PreparedAudit(
        raw,
        expected_sha256=sha(raw),
        documents=tuple(documents),
        case_bindings={
            r["backtest_id"]: r["backtest_id"] for r in verdict["observations"]["native_results"]
        },
        manifest_identity_verified=True,
    )
