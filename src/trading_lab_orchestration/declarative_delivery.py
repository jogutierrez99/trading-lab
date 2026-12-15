"""Verified delivery of one admitted configuration to the existing Executor."""

from io import BytesIO
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import yaml

from quant_lab.config import AppConfig, RiskConfig, StrategyConfig
from quant_lab.lab_schema import Experiment
from quant_lab.strategies.declarative_ohlcv import DeclarativeOHLCV
from quant_lab.strategies.registry import StrategyRegistry
from quant_lab.study_data import audit
from trading_lab_agents.context import ContextLimits
from trading_lab_agents.designer_models import StrategySpecification, strict_json
from trading_lab_catalog.verification import parse, read, sha

from .agent_store import AgentJournal, SimulationWorkspace, safe_path
from .contracts import HypothesisManifest, canonical
from .declarative_implementation import recover_candidate
from .design_intake import DesignInputBinding
from .execution_contracts import DECLARATIVE_ORIGIN, DeclarativeLineage, ExecutionPlan
from .native_interface import check_signal_interface
from .processes import coordinator_lock
from .store import utc_now
from .workspaces import git, write_json

PROTOCOL = "TLAgents.DeclarativeImplementation/1.0"
PREFIX = "declarative_"
ADAPTER = "src/quant_lab/strategies/declarative_ohlcv.py"
BASE = "951651d62609a97b671a53570c78890493abd134"


def _write(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("xb") as stream:
        stream.write(content)


def _file_map(workspace, names):
    return {name: sha(read(safe_path(workspace, workspace / name))) for name in names}


def _specification(admission, execution_id, decision):
    outcome = admission.design.inspect(execution_id)
    raw = canonical(outcome["result"]["specification"]).encode()
    spec = strict_json(raw, StrategySpecification)
    if (
        sha(raw) != decision["specification_sha"]
        or sha(spec.manifest.snapshot().encode()) != decision["manifest_sha"]
    ):
        raise ValueError("DECLARATIVE_SPECIFICATION_CHANGED")
    return spec


def _materialize(tree, evidence, raw, manifest, adapter):
    projected = evidence["projection"]
    market = projected["market"]
    frame = pd.read_parquet(BytesIO(raw))
    quality = audit(frame, market["symbol"], market["timeframe"])
    if quality["status"] != "VALID" or len(frame) != evidence["dataset_rows"]:
        raise ValueError("DECLARATIVE_DATASET_INCOMPATIBLE")
    bundle = tree / "inputs" / quality["hash"]
    _write(bundle / "candles.parquet", raw)
    write_json(bundle / "manifest.json", {"audit": quality, "parquet_sha256": sha(raw)})
    provenance = bundle / "provenance.json"
    write_json(
        provenance,
        {
            "kind": "SYNTHETIC",
            "original_parquet_sha256": evidence["dataset_sha256"],
            "admission": evidence["admission"]["decision_id"],
            "candidate_evidence_id": evidence["evidence_id"],
        },
    )
    template = StrategyConfig.model_validate(evidence["configuration"] | {"enabled": False})
    app = AppConfig(starting_capital=projected["initial_cash"])
    experiment = Experiment.model_validate_json(
        canonical(
            {
                "schema_version": 1,
                "experiment_id": "declarative_" + evidence["evidence_id"][:24],
                "created_at": manifest.created_at_utc.isoformat(),
                "description": "Admitted declarative strategy on the original synthetic OHLCV",
                "app": "app.yaml",
                "strategy": {"id": template.name, "config": "strategy.yaml"},
                "markets": [market | {"dataset": str(bundle), "dataset_id": quality["hash"]}],
                "modes": projected["modes"],
                "initial_cash": projected["initial_cash"],
                "costs": projected["costs"]["BASE"],
                "execution": projected["execution"],
                "validation": projected["periods"]
                | {
                    "cost_stress": {"adverse": projected["costs"]["ADVERSE"]},
                },
            }
        )
    )
    config = tree / "declarative-config"
    config.mkdir()
    for name, value in {
        "app.yaml": app,
        "risk.yaml": RiskConfig(),
        "strategy.yaml": template,
        "experiment.yaml": experiment,
    }.items():
        with (config / name).open("x", encoding="utf-8") as stream:
            yaml.safe_dump(value.model_dump(mode="python"), stream, sort_keys=True)
    _write(tree / ADAPTER, adapter)
    registry = StrategyRegistry()
    registry.register(DeclarativeOHLCV)
    parameters = template.parameters
    check_signal_interface(
        registry,
        template.model_copy(update={"enabled": True}),
        parameters,
        experiment.markets[0],
        frame,
        experiment.validation.train,
    )
    return ExecutionPlan.model_validate(
        {
            "schema_version": "1.0",
            "experiment": str(config / "experiment.yaml"),
            "experiment_sha256": sha(read(config / "experiment.yaml")),
            "protocol": "StudyBackend v1 / lab_experiment_v1",
            "scope": "SYNTHETIC_TECHNICAL",
            "all_declared_periods_authorized": True,
            "review_note": "Technical plan only; separate one-shot dispatch authorization required",
            "enable_execution_copy": True,
            "datasets": [
                {
                    "path": str(bundle),
                    "dataset_id": quality["hash"],
                    "manifest_sha256": sha(read(bundle / "manifest.json")),
                    "parquet_sha256": sha(raw),
                    "kind": "SYNTHETIC",
                    "provenance_note": "Unchanged Parquet from the original durable admission",
                    "provenance_files": {str(provenance): sha(read(provenance))},
                }
            ],
            "max_wall_seconds": 120,
            "validation_timeout_seconds": 60,
            "max_backtests": 6,
            "max_candles": len(frame),
            "max_dataset_bytes": 100000,
        }
    )


def prepare_delivery(admission, execution_id, *, dataset_bytes, workspace, repo, artifacts):
    """Verify and record an implementation attempt. This operation never dispatches."""
    if type(workspace) is not SimulationWorkspace:
        raise TypeError("DECLARATIVE_DELIVERY_REQUIRES_SIMULATION")
    workspace.check()
    repo = Path(repo).absolute()
    if git(repo, "rev-parse", "HEAD") != BASE:
        raise ValueError("DECLARATIVE_BASE_CHANGED")
    if (
        any(
            root.is_relative_to(repo) or repo.is_relative_to(root)
            for root in (workspace.root, admission.journal.workspace.root)
        )
        or workspace.root.is_relative_to(admission.journal.workspace.root)
        or (admission.journal.workspace.root.is_relative_to(workspace.root))
    ):
        raise ValueError("DECLARATIVE_WORKSPACE_NOT_ISOLATED")
    evidence = recover_candidate(admission, execution_id, dataset_bytes=dataset_bytes)
    decision = evidence["admission"]
    spec = _specification(admission, execution_id, decision)
    manifest = spec.manifest
    source_request_id = decision["request_id"]
    with admission.journal.store.connection() as conn:
        records = admission.design._records(conn, execution_id)
        original_request = records["ATTEMPT"]["request_hex"]
        source_binding = DesignInputBinding.model_validate(records["ATTEMPT"]["source_binding"])
        if (
            source_binding.digest() != decision["input_binding_sha"]
            or sha(bytes.fromhex(original_request)) != source_binding.request_sha
        ):
            raise ValueError("DECLARATIVE_RESEARCH_REQUEST_CHANGED")
    adapter = read(Path(__file__).resolve().parents[2] / ADAPTER)
    if sha(adapter) != evidence["adapter_sha256"]:
        raise ValueError("DECLARATIVE_ADAPTER_CHANGED")
    lineage = DeclarativeLineage(
        source_request_id=source_request_id,
        design_execution_id=execution_id,
        admission_id=decision["decision_id"],
        specification_sha256=decision["specification_sha"],
        manifest_sha256=decision["manifest_sha"],
        capabilities_sha256=decision["capabilities_sha"],
        projection_fingerprint=decision["projection_fingerprint"],
        adapter_version=evidence["configuration"]["version"],
        adapter_sha256=evidence["adapter_sha256"],
        configuration_sha256=sha(canonical(evidence["configuration"]).encode()),
        dataset_sha256=evidence["dataset_sha256"],
    )
    store = workspace.queue
    identifier = PREFIX + evidence["evidence_id"][:32]
    root = safe_path(workspace.root, Path(artifacts) / identifier)
    tree = root / "delivery"
    journal = AgentJournal(workspace)
    with coordinator_lock(store.path.with_suffix(".implementation.lock")):
        with store.connection() as conn:
            known = conn.execute(
                "SELECT 1 FROM attempts WHERE attempt_id=?", (identifier,)
            ).fetchone()
        if known:
            previous, _, _, receipt = resolve_delivery(store, identifier)
            if (
                receipt["candidate_evidence_id"] != evidence["evidence_id"]
                or Path(previous["root"]) != root
            ):
                raise ValueError("DECLARATIVE_DELIVERY_ID_CONFLICT")
            return receipt
        root.mkdir(parents=True, exist_ok=False)
        plan = _materialize(tree, evidence, dataset_bytes, manifest, adapter)
        write_json(root / "baseline.json", {})
        write_json(root / "evidence.json", evidence)
        files = _file_map(
            tree,
            [
                ADAPTER,
                *(
                    "declarative-config/" + name
                    for name in ("app.yaml", "risk.yaml", "strategy.yaml", "experiment.yaml")
                ),
            ],
        )
        request = {
            "protocol": PROTOCOL,
            "implementation_id": identifier,
            "lineage": lineage.model_dump(mode="json"),
            "hypothesis_manifest": manifest.model_dump(mode="json"),
            "specification": spec.model_dump(mode="json"),
            "plan": plan.model_dump(mode="json"),
            "base_commit": BASE,
            "candidate_evidence_id": evidence["evidence_id"],
            "source_workspace_sha256": admission.journal.workspace.identity,
            "files": files,
        }
        write_json(root / "request.json", request)
        journal.admit(
            source_request_id,
            source_request_id,
            {
                "kind": "DECLARATIVE_ADMISSION_REFERENCE",
                "source_workspace_sha256": request["source_workspace_sha256"],
                "request_hex": original_request,
                "limits": ContextLimits().model_dump(),
            },
        )
        with store.transaction() as conn:
            registered = store._register(conn, manifest)
            if not registered["created"]:
                raise ValueError("DECLARATIVE_TASK_ALREADY_REGISTERED")
            candidate, task = (registered[k] for k in ("candidate_id", "task_id"))
            receipt = {
                "protocol": PROTOCOL,
                "status": "IMPLEMENTED_VERIFIED",
                "origin": DECLARATIVE_ORIGIN,
                "attempt_id": identifier,
                "task_id": task,
                "candidate_id": candidate,
                "request_sha256": sha(read(root / "request.json")),
                "candidate_evidence_id": evidence["evidence_id"],
                "lineage": lineage.model_dump(mode="json"),
                "plan": plan.model_dump(mode="json"),
                "files": files,
                "check": "NATIVE_SIGNAL_INTERFACE_VALID",
                "source_artifacts_sha256": {"evidence.json": sha(read(root / "evidence.json"))},
                "base_commit": BASE,
                "authorizes_execution": False,
            }
            write_json(root / "receipt.json", receipt)
            now = utc_now()
            conn.execute(
                """INSERT INTO attempts(attempt_id,task_id,number,status,repo,root,
                workspace,branch,base_commit,request_sha256,created_at_utc,ended_at_utc,error)
                VALUES(?,?,1,'SUCCEEDED',?,?,?,'main',?,?,?,?,?)""",
                (
                    identifier,
                    task,
                    str(repo),
                    str(root),
                    str(tree),
                    BASE,
                    receipt["request_sha256"],
                    now,
                    now,
                    "Verified declarative delivery",
                ),
            )
            conn.execute(
                "UPDATE candidates SET status='IMPLEMENTATION_READY' WHERE candidate_id=?",
                (candidate,),
            )
            conn.execute("UPDATE tasks SET status='SUCCEEDED' WHERE task_id=?", (task,))
            journal.event(
                conn,
                source_request_id,
                {
                    "protocol": PROTOCOL,
                    "kind": "IMPLEMENTATION_VERIFIED",
                    "implementation_id": identifier,
                    "receipt_sha256": sha(read(root / "receipt.json")),
                    "candidate_evidence_id": evidence["evidence_id"],
                },
            )
        return receipt


def resolve_delivery(store, identifier):
    workspace = SimulationWorkspace(store.path.parent.parent)
    if workspace.queue.path != store.path:
        raise ValueError("DECLARATIVE_STORE_MISMATCH")
    with store.connection() as conn:
        attempt = conn.execute(
            "SELECT * FROM attempts WHERE attempt_id=?", (identifier,)
        ).fetchone()
        if attempt is None or attempt["status"] != "SUCCEEDED":
            raise ValueError("DECLARATIVE_IMPLEMENTATION_NOT_VERIFIED")
        attempt = dict(attempt)
        root = safe_path(workspace.root, Path(attempt["root"]))
        tree = safe_path(root, Path(attempt["workspace"]))
        path = safe_path(root, root / "receipt.json")
        receipt_raw = read(path)
        receipt = parse(receipt_raw)
        req_raw = read(root / "request.json")
        request = parse(req_raw)
        lineage = DeclarativeLineage.model_validate(receipt["lineage"])
        relevant = []
        for row in conn.execute(
            "SELECT payload,payload_sha FROM agent_events WHERE request_id=?",
            (lineage.source_request_id,),
        ):
            payload = row["payload"].encode()
            if sha(payload) != row["payload_sha"]:
                raise ValueError("DECLARATIVE_EVENT_CHANGED")
            event = parse(payload)
            if event.get("protocol") == PROTOCOL and event.get("implementation_id") == identifier:
                relevant.append(event)
    state = store.show(attempt["task_id"])
    plan = ExecutionPlan.model_validate_json(canonical(receipt["plan"]))
    if (
        len(relevant) != 1
        or relevant[0].get("kind") != "IMPLEMENTATION_VERIFIED"
        or relevant[0].get("receipt_sha256") != sha(receipt_raw)
        or receipt["protocol"] != PROTOCOL
        or receipt["origin"] != DECLARATIVE_ORIGIN
        or receipt["status"] != "IMPLEMENTED_VERIFIED"
        or receipt["authorizes_execution"] is not False
        or (receipt["attempt_id"], receipt["task_id"], receipt["candidate_id"])
        != (identifier, attempt["task_id"], state["candidate_id"])
        or sha(req_raw) != receipt["request_sha256"]
        or receipt["request_sha256"] != attempt["request_sha256"]
        or receipt["lineage"] != request["lineage"]
        or receipt["plan"] != request["plan"]
        or request["base_commit"] != attempt["base_commit"]
        or attempt["base_commit"] != BASE
        or state["task"]["status"] != "SUCCEEDED"
        or state["status"] != "IMPLEMENTATION_READY"
        or state["manifest_sha256"] != lineage.manifest_sha256
        or plan.scope != "SYNTHETIC_TECHNICAL"
        or len(plan.datasets) != 1
        or plan.datasets[0].kind != "SYNTHETIC"
        or plan.datasets[0].parquet_sha256 != lineage.dataset_sha256
        or _file_map(tree, receipt["files"]) != receipt["files"]
        or _file_map(root, receipt["source_artifacts_sha256"]) != receipt["source_artifacts_sha256"]
        or receipt["files"][ADAPTER] != lineage.adapter_sha256
    ):
        raise ValueError("DECLARATIVE_IMPLEMENTATION_EVIDENCE_CHANGED")
    implementation = SimpleNamespace(
        candidate_id=state["candidate_id"],
        hypothesis_manifest=HypothesisManifest.model_validate_json(
            canonical(request["hypothesis_manifest"])
        ),
        specification=strict_json(
            canonical(request["specification"]).encode(), StrategySpecification
        ),
    )
    if (
        implementation.specification.manifest != implementation.hypothesis_manifest
        or sha(canonical(request["specification"]).encode()) != lineage.specification_sha256
    ):
        raise ValueError("DECLARATIVE_SPECIFICATION_CHANGED")
    return attempt, implementation, path, receipt
