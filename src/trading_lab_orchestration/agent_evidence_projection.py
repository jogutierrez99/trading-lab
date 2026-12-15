"""Trusted host factory: full private verification, bounded consultative projection.

Only registered disposable execution/audit records can enter this factory. Hashes
commit corresponding bytes; they do not authenticate an independent producer.
"""

from pathlib import Path
from time import perf_counter

from trading_lab_agents.context import ResearchError
from trading_lab_agents.designer_models import strict_json
from trading_lab_agents.validator_evidence import PreparedAudit
from trading_lab_agents.validator_models import ValidationRequest
from trading_lab_agents.verified_audit_models import (
    INDEX_VERSION,
    TRANSFORM_VERSION,
    VERIFIER_VERSION,
    AuditEvidenceIndex,
    EvidenceRevalidationError,
    ProjectionBody,
    VerificationLimits,
    VerifiedAuditProjection,
)
from trading_lab_agents.verified_audit_source import (
    HostVerifiedAuditProjection,
    _issue_verified_source,
)
from trading_lab_agents.verified_audit_transform import transform
from trading_lab_catalog.read_api import CatalogReader
from trading_lab_catalog.read_models import public_data
from trading_lab_catalog.verification import parse, sha

from .agent_evidence import execution_reference, verify_execution
from .agent_evidence_files import EvidenceFiles
from .audit import Auditor
from .audit_contracts import AuditVerdict
from .contracts import canonical


def code_identity():
    paths = [Path(__file__), Path(__file__).with_name("agent_evidence_files.py")]
    agents = Path(__file__).parent.parent / "trading_lab_agents"
    paths += [
        agents / name
        for name in (
            "verified_audit_models.py",
            "verified_audit_transform.py",
            "verified_audit_runner.py",
            "verified_audit_source.py",
            "validator_evidence.py",
            "validator_context.py",
            "validator_policy.py",
        )
    ]
    return sha(canonical({p.name: sha(p.read_bytes()) for p in paths}).encode())


def bounded_value(raw, maximum, depth):
    if type(raw) is not bytes or len(raw) > maximum:
        raise ResearchError("PRIVATE_EVIDENCE_RESOURCE_LIMIT")
    try:
        value = parse(raw)
        pending = [(value, 0)]
        while pending:
            item, level = pending.pop()
            if level > depth:
                raise ResearchError("PRIVATE_EVIDENCE_DEPTH_LIMIT")
            if isinstance(item, dict):
                pending.extend((v, level + 1) for v in item.values())
            elif isinstance(item, list):
                pending.extend((v, level + 1) for v in item)
        return value
    except (RecursionError, OverflowError):
        raise ResearchError("PRIVATE_EVIDENCE_DEPTH_LIMIT") from None


def document_index(verdict, raw, documents, limits):
    """Exact logical-key equality; duplicate physical bytes retain every alias."""
    if not 1 <= len(verdict.references) <= limits.references:
        raise ResearchError("PRIVATE_REFERENCE_LIMIT")
    if type(documents) is not dict or set(documents) != set(verdict.references):
        raise ResearchError("PRIVATE_DOCUMENT_SET_MISMATCH")
    entries, total = [], 0
    for key, ref in sorted(verdict.references.items()):
        content = documents[key]
        if type(content) is not bytes or len(content) > limits.document_bytes:
            raise ResearchError("PRIVATE_DOCUMENT_LIMIT")
        total += len(content)
        if total > limits.total_bytes:
            raise ResearchError("PRIVATE_EVIDENCE_RESOURCE_LIMIT")
        if sha(content) != ref.sha256:
            raise ResearchError("PRIVATE_DOCUMENT_HASH_MISMATCH")
        # Parse structured documents without changing their bytes. Text/Parquet/
        # SQLite are verified as opaque bytes by the registered source verifier.
        if key.endswith(".json") or key in {"execution_receipt", "execution_request"}:
            bounded_value(content, limits.document_bytes, limits.depth)
        entries.append(
            {"reference_key": key, "document_sha256": ref.sha256, "byte_length": len(content)}
        )
    if any(set(g.references) - set(documents) for g in verdict.gates.values()):
        raise ResearchError("PRIVATE_GATE_REFERENCE_MISMATCH")
    index = AuditEvidenceIndex.model_validate(
        {
            "domain": INDEX_VERSION,
            "audit_verdict_sha256": sha(raw),
            "entries": entries,
        }
    )
    return index, total


def _verify_capability(source):
    if type(source) is not HostVerifiedAuditProjection or code_identity() != source._check:
        raise ResearchError("PROJECTION_VERIFIER_CHANGED")
    try:
        source._owner.workspace.check()
    except OSError:
        raise EvidenceRevalidationError(
            "ORIGINAL_SOURCE_UNAVAILABLE", source, "ORIGINAL_SOURCES", "UNAVAILABLE"
        ) from None
    try:
        with EvidenceFiles(source._owner.workspace.root) as files:
            if files.read(source._path, len(source._bundle)) != source._bundle:
                raise EvidenceRevalidationError(
                    "PRIVATE_BUNDLE_CHANGED", source, "PRIVATE_BUNDLE", "CHANGED"
                )
    except OSError:
        raise EvidenceRevalidationError(
            "PRIVATE_BUNDLE_UNAVAILABLE", source, "PRIVATE_BUNDLE", "UNAVAILABLE"
        ) from None
    except ValueError as exc:
        if type(exc) is ValueError and str(exc) == "PRIVATE_EVIDENCE_RESOURCE_LIMIT":
            raise EvidenceRevalidationError(
                "PRIVATE_BUNDLE_CHANGED", source, "PRIVATE_BUNDLE", "CHANGED"
            ) from None
        raise
    try:
        replay = _build(source._owner, source.projection().body.request_id, archive=False)
    except OSError:
        raise EvidenceRevalidationError(
            "ORIGINAL_SOURCE_UNAVAILABLE", source, "ORIGINAL_SOURCES", "UNAVAILABLE"
        ) from None
    if replay._body != source._body or replay._bundle != source._bundle:
        raise ResearchError("VERIFIED_PROJECTION_CHANGED")


def build_verified_projection(owner, request_id, *, limits=None):
    """No model input, no provider, no reservation and no economic authorization."""
    try:
        return _build(owner, request_id, limits=limits, archive=True)
    except OSError:
        raise ResearchError("PRIVATE_EVIDENCE_UNAVAILABLE") from None


def _executed_compatibility(owner, request_id, execution, specification):
    """Resolve immutable attempt -> admission, never dossier ordering/count.

    Technical revision and attempt number are separate identities. Subsequent
    unused admissions do not replace the link of the execution being verified.
    Full native request/workspace/receipt validation still runs in verify_execution.
    """
    from .agent_coordinator import binding
    from .protocol_compatibility import load, permission_binding

    with owner.workspace.queue.connection() as c:
        registered = c.execute(
            "SELECT * FROM executions WHERE execution_id=?", (execution["execution_id"],)
        ).fetchone()
        attempt = c.execute(
            "SELECT * FROM attempts WHERE attempt_id=?", (execution["attempt_id"],)
        ).fetchone()
        links = c.execute(
            "SELECT * FROM agent_compatibility_attempts WHERE attempt_id=?",
            (execution["attempt_id"],),
        ).fetchall()
    if (
        registered is None
        or attempt is None
        or (
            registered["attempt_id"],
            registered["task_id"],
            registered["status"],
            attempt["task_id"],
            attempt["status"],
            attempt["base_commit"],
        )
        != (
            execution["attempt_id"],
            execution["task_id"],
            "SUCCEEDED",
            execution["task_id"],
            "SUCCEEDED",
            execution["base_commit"],
        )
    ):
        raise ResearchError("VERIFIED_EXECUTED_ATTEMPT_REQUIRED")
    if len(links) != 1:
        raise ResearchError("VERIFIED_EXECUTED_COMPATIBILITY_REQUIRED")
    link = links[0]
    record, evidence = load(owner.workspace.queue, link["reference"])
    facts = record.facts
    op = owner.journal.operation(
        request_id, "IMPLEMENTATION", execution["implementation_operation"]
    )
    design = owner.journal.operation(request_id, "DESIGN")
    if op is None or design is None or op["status"] != "COMPLETE":
        raise ResearchError("VERIFIED_EXECUTED_OPERATION_REQUIRED")
    inputs = parse(op["input_json"])
    result = parse(op["result_json"])
    design_inputs = parse(design["input_json"])["inputs"]
    manifest = specification.manifest
    if (
        facts.request_id != request_id
        or facts.revision != op["revision"]
        or facts.candidate_id != specification.research_hypothesis_id
        or facts.design_result_sha256 != design["result_sha"]
        or facts.design_review_reference != design_inputs["review"]
        or facts.admission_sha256 != binding(owner.journal.request(request_id))
        or facts.manifest_sha256 != execution["manifest_sha256"]
        or bytes.fromhex(evidence["manifest_hex"]) != manifest.snapshot().encode()
        or facts.scientific_fingerprint != manifest.fingerprint()
        or facts.target_base != attempt["base_commit"]
        or inputs["compatibility"] != record.reference
        or inputs["binding"] != permission_binding(record)
        or op["permission"] != link["permission"]
        or result["attempt_id"] != attempt["attempt_id"]
        or result["task_id"] != registered["task_id"]
        or result["candidate_id"] != execution["candidate_id"]
        or result["attempt_number"] != attempt["number"]
        or result["implementation_status"] != "SUCCEEDED"
    ):
        raise ResearchError("EXECUTED_COMPATIBILITY_IDENTITY_MISMATCH")
    with owner.workspace.queue.connection() as c:
        saved = c.execute(
            "SELECT request_id FROM agent_compatibility WHERE reference=?", (record.reference,)
        ).fetchone()
        if saved is None or saved["request_id"] != request_id:
            raise ResearchError("EXECUTED_COMPATIBILITY_DOSSIER_MISMATCH")
        owner.journal.permission(
            c, link["permission"], request_id, "IMPLEMENTATION", permission_binding(record)
        )
    return record.model_dump(mode="json")


def _build(owner, request_id, *, limits=None, archive=False):
    from .agent_coordinator import AgentCoordinator

    if type(owner) is not AgentCoordinator:
        raise TypeError("TRUSTED_SIMULATION_COORDINATOR_REQUIRED")
    if limits is not None and type(limits) is not VerificationLimits:
        raise TypeError("EXPLICIT_VERIFICATION_LIMITS_REQUIRED")
    limits = VerificationLimits.model_validate((limits or VerificationLimits()).model_dump())
    start = perf_counter()
    owner._request(request_id)
    primary = owner.journal.operation(request_id, "AUDIT_PRIMARY")
    backtest = owner.journal.operation(request_id, "BACKTEST")
    if any(row is None or row["status"] != "COMPLETE" for row in (primary, backtest)):
        raise ResearchError("REGISTERED_VERIFIED_EVIDENCE_REQUIRED")
    proof, execution = parse(primary["result_json"]), parse(backtest["result_json"])
    row = Auditor(owner.workspace.queue).get(proof["audit_id"])
    if row["status"] != "COMPLETED_WITH_LIMITATIONS":
        raise ResearchError("BLOCKED_EVIDENCE")
    from .execution_contracts import DECLARATIVE_ORIGIN

    if execution.get("implementation_origin") == DECLARATIVE_ORIGIN:
        from .execution_inputs import resolve_implementation

        current = verify_execution(owner, request_id, execution_reference(execution))
        if current != execution:
            raise ResearchError("DECLARATIVE_EXECUTION_CHANGED")
        _, delivery, _, _ = resolve_implementation(owner.workspace.queue, execution["attempt_id"])
        spec = delivery.specification
        lineage = execution["declarative_lineage"]
        semantic = parse(spec.manifest.evaluation_plan.robustness_plan)["scientific_data"]
        bridge = {
            "facts": {
                "manifest_sha256": lineage["manifest_sha256"],
                "capability_fingerprint": lineage["capabilities_sha256"],
                "dataset_file_sha256": lineage["dataset_sha256"],
                "protocol_sha256": semantic["protocol_sha256"],
            }
        }
    else:
        spec = owner.specification(request_id)
        bridge = _executed_compatibility(owner, request_id, execution, spec)
    with EvidenceFiles(owner.workspace.root) as files:
        root = Path(row["root"])
        raw = files.read(root / "audit_verdict.json", limits.verdict_bytes)
        if sha(raw) != row["verdict_sha256"] or sha(raw) != proof["verdict_sha256"]:
            raise ResearchError("PRIMARY_VERDICT_CHANGED")
        bounded_value(raw, limits.verdict_bytes, limits.depth)
        verdict = strict_json(raw, AuditVerdict, limits.verdict_bytes)
        original = parse(raw)
        if any(
            type(original.get(name)) is not bool
            for name in (
                "model_executed",
                "economic_validation",
                "human_paper_review_eligible",
                "audit_activated_paper",
                "demo_orders_sent",
                "live_orders_sent",
            )
        ):
            raise ResearchError("AUDIT_BOOLEAN_INVALID")
        if (
            verdict.audit_id != proof["audit_id"]
            or verdict.run_id != proof["run_id"]
            or verdict.execution_id != execution["execution_id"]
            or verdict.task_id != execution["task_id"]
            or verdict.implementation_id != execution["attempt_id"]
            or verdict.experiment_id != parse(row["request_json"])["experiment_id"]
            or verdict.candidate_id != execution["candidate_id"]
            or verdict.observations.get("hypothesis_manifest_sha256")
            != sha(spec.manifest.snapshot().encode())
            or proof["manifest_sha256"] != sha(spec.manifest.snapshot().encode())
            or bridge["facts"]["manifest_sha256"] != proof["manifest_sha256"]
        ):
            raise ResearchError("AUDIT_SCIENTIFIC_IDENTITY_MISMATCH")
        manifest_data = spec.manifest.model_dump(mode="json")
        if (
            verdict.observations.get("search_history") != manifest_data["novelty"]
            or verdict.observations.get("selection_history") != manifest_data["evaluation_plan"]
        ):
            raise ResearchError("PROJECTION_FROZEN_HISTORY_MISMATCH")
        if len(verdict.references) > limits.references:
            raise ResearchError("PRIVATE_REFERENCE_LIMIT")
        documents, total = {}, 0
        for key, reference in sorted(verdict.references.items()):
            content = files.read(reference.path, limits.document_bytes)
            total += len(content)
            if total > limits.total_bytes:
                raise ResearchError("PRIVATE_EVIDENCE_RESOURCE_LIMIT")
            documents[key] = content
        index, total = document_index(verdict, raw, documents, limits)
        # Pin the audit controls before existing inspector reads them.
        files.read(root / "audit_request.json", limits.document_bytes)
        files.read(root / "audit_report.md", limits.document_bytes)
        inspected = Auditor(owner.workspace.queue).inspect(proof["audit_id"])
        if inspected["verdict_sha256"] != sha(raw):
            raise ResearchError("PRIMARY_VERDICT_CHANGED")
        verify_execution(owner, request_id, execution_reference(execution))
        profile = CatalogReader(owner.catalogue).for_profile("auditor")
        responses = [
            profile.query("get_run_details", run_id=verdict.run_id),
            profile.query("get_evidence_summary", run_id=verdict.run_id),
        ]
        if any(r.get("status") != "OK" or len(r.get("items", [])) != 1 for r in responses):
            raise ResearchError("CATALOGUE_SOURCE_UNAVAILABLE")
        checkpoint = responses[0]["checkpoint"]
        if any(r.get("checkpoint") != checkpoint for r in responses):
            raise ResearchError("CHECKPOINT_CHANGED")
        graph, summary = (r["items"][0] for r in responses)
        if summary["run_id"] != verdict.run_id:
            raise ResearchError("CATALOGUE_LINEAGE_MISMATCH")
        comparison = profile.query(
            "compare_results", case_ids=sorted(c["id"] for c in graph["case_results"])
        )
        if comparison.get("status") != "OK" or comparison.get("checkpoint") != checkpoint:
            raise ResearchError("CHECKPOINT_CHANGED")
        index_raw = canonical(index.model_dump(mode="json")).encode()
        saved = {
            "expected_sha256": sha(raw),
            "run_evidence_key": "execution_receipt",
            "case_bindings": {
                r["backtest_id"]: r["backtest_id"] for r in verdict.observations["native_results"]
            },
            "manifest_identity_verified": True,
            "history_scope": "HypothesisManifest.novelty/1.0",
        }
        try:
            facts = PreparedAudit.validate_captured(saved, verdict, graph, documents=documents)
        except ResearchError as exc:
            exc.evidence_diagnostic = {
                **getattr(exc, "evidence_diagnostic", {}),
                "code": exc.code,
                "audit_verdict_sha256": sha(raw),
                "evidence_index_sha256": sha(index_raw),
                "reference_count": len(index.entries),
                "document_bytes": total,
                "verdict_bytes": len(raw),
                "checkpoint": checkpoint,
                "source_holdout": verdict.observations.get("selection_history", {}).get(
                    "holdout_status"
                ),
                "catalogue_holdout": graph["experiment"]["holdout"],
                "simulated_invocations": 0,
            }
            raise
        provenance = {p["entity_id"]: p for p in summary["provenance"]}
        if len(provenance) != len(summary["provenance"]):
            raise ResearchError("EVIDENCE_PROVENANCE_AMBIGUOUS")
        for name, key in (("experiment", graph["experiment"]["id"]), ("run", verdict.run_id)):
            facts["identity_pins"][name + "_record_fingerprint"] = {
                "domain": "CATALOGUE_" + name.upper() + "_RECORD_FINGERPRINT",
                "sha256": provenance.get(key, {}).get("record_fingerprint"),
            }
        facts, details, coverage = transform(verdict, facts, spec, bridge)
        coverage_raw = canonical(coverage).encode()
        direct = {"execution_receipt", "native:resolved.json"} | {
            "result:" + r["backtest_id"] for r in verdict.observations["native_results"]
        }
        body = ProjectionBody(
            namespace="TLAgents",
            schema_version="1.0",
            contract_kind="VerifiedAuditProjection",
            request_id=request_id,
            audit_id=verdict.audit_id,
            run_id=verdict.run_id,
            experiment_id=verdict.experiment_id,
            candidate_id=verdict.candidate_id,
            original_verdict_sha256=sha(raw),
            evidence_index_sha256=sha(index_raw),
            evidence_reference_count=len(index.entries),
            verifier_version=VERIFIER_VERSION,
            transformation_version=TRANSFORM_VERSION,
            verifier_code_sha256=code_identity(),
            checkpoint=checkpoint,
            catalogue_graph_sha256=sha(canonical(graph).encode()),
            cases=graph["case_results"],
            comparison={k: v for k, v in comparison["items"][0].items() if k != "cases"},
            primary=facts,
            source_details=details,
            direct_document_anchors=[e for e in index.entries if e.reference_key in direct],
            coverage_sha256=sha(coverage_raw),
            coverage_count=len(coverage),
            conflicts=[],
            review_state="HOST_SIMULATION_REVIEW_ONLY_NO_ECONOMIC_AUTHORITY",
        )
        body_sha = sha(canonical(body.model_dump(mode="json")).encode())
        projection = VerifiedAuditProjection(
            projection_id="projection." + body_sha, content_sha256=body_sha, body=body
        )
        projection_raw = canonical(projection.model_dump(mode="json")).encode()
        if len(projection_raw) > 65536 or public_data(
            projection.model_dump(mode="json")
        ) != projection.model_dump(mode="json"):
            raise ResearchError("PROJECTION_CONTEXT_LIMIT_OR_PRIVACY")
        bundle = canonical(
            {
                "verdict_hex": raw.hex(),
                "index": index.model_dump(mode="json"),
                "documents": {k: content.hex() for k, content in sorted(documents.items())},
                "projection": projection.model_dump(mode="json"),
                "coverage": coverage,
            }
        ).encode()
        path = owner.workspace.root / "verified-audits" / (sha(raw) + ".json")
        if archive:
            # A different representation/checkpoint cannot create a new operation.
            marker = {
                "kind": "VERIFIED_AUDIT_BUNDLE",
                "audit_verdict_sha256": sha(raw),
                "bundle_sha256": sha(bundle),
                "projection_sha256": sha(projection_raw),
            }
            with owner.workspace.queue.transaction() as c:
                events = c.execute(
                    "SELECT payload,payload_sha FROM agent_events WHERE request_id=?", (request_id,)
                ).fetchall()
                if any(sha(e[0].encode()) != e[1] for e in events):
                    raise ResearchError("JOURNAL_EVENT_CHANGED")
                old = [parse(e[0]) for e in events if parse(e[0]).get("kind") == marker["kind"]]
                if old and old != [marker]:
                    raise ResearchError("VERIFIED_REPRESENTATION_CONFLICT")
                if old:
                    if files.read(path, len(bundle)) != bundle:
                        raise ResearchError("PRIVATE_BUNDLE_CHANGED")
                else:
                    files.publish(path, bundle)
                    owner.journal.event(c, request_id, marker)
        metrics = {
            "verdict_bytes": len(raw),
            "references": len(index.entries),
            "documents_bytes": total,
            "largest_document_bytes": max(len(d) for d in documents.values()),
            "index_bytes": len(index_raw),
            "projection_bytes": len(projection_raw),
            "bundle_bytes": len(bundle),
            "queries": 3,
            "capture_seconds": perf_counter() - start,
        }
        return _issue_verified_source(
            owner,
            projection,
            bundle,
            path,
            body.catalogue_graph_sha256,
            raw,
            metrics,
            code_identity(),
            _verify_capability,
        )


def projection_request(source):
    if type(source) is not HostVerifiedAuditProjection:
        raise TypeError("HOST_VERIFIED_PROJECTION_REQUIRED")
    p = source.projection().body
    request = ValidationRequest(
        schema_version="1.0",
        contract_kind="ValidationRequest",
        request_id=p.request_id,
        source_run_ids=[p.run_id],
        audits=[
            {
                "run_id": p.run_id,
                "audit_id": p.audit_id,
                "verdict_sha256": p.original_verdict_sha256,
            }
        ],
        expected_checkpoint=p.checkpoint,
    )
    return canonical(request.model_dump(mode="json")).encode()
