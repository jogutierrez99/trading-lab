"""Explicit V1 verified-source route; legacy PreparedAudit admission is unchanged."""

from trading_lab_catalog.read_models import public_data
from trading_lab_catalog.verification import parse, sha
from trading_lab_orchestration.contracts import canonical

from .context import ResearchError
from .designer_models import strict_json
from .models import INPUT_LIMIT, identity
from .validator import SYSTEM_INSTRUCTIONS, validator_operation_id
from .validator_models import (
    OUTPUT_LIMIT,
    VALIDATOR_VERSION,
    ValidationAssessment,
    ValidationRequest,
)
from .validator_policy import prepare_policy, validate_assessment
from .verified_audit_models import MATERIAL_VERSION, EvidenceRevalidationError, MaterialDeclaration
from .verified_audit_source import HostVerifiedAuditProjection


def _projection_context(projection, capture):
    """Build the provider view without replacing the sealed host projection."""
    data = projection.model_dump(mode="json")
    body = data["body"]
    details = body["source_details"]
    if details["runner_plan"]["representation"] != "TLAgents.declarative-native-runner-plan/1.0":
        return data

    details["classification_commitments"] = [
        {
            "origin_reference_key": group["origin_reference_key"],
            "protocol": group["protocol"],
            "row_count": len(group["rows"]),
            "rows_sha256": sha(canonical(group["rows"]).encode()),
        }
        for group in details.pop("classifications")
    ]
    for case in details["native_cases"]:
        metrics = case["metrics"]
        conditions = case["experimental_conditions"]
        shared = sorted(
            key
            for key in metrics.keys() & conditions.keys()
            if canonical(metrics[key]) == canonical(conditions[key])
        )
        case["metric_keys_from_conditions"] = shared
        for key in shared:
            del metrics[key]

    # The catalogue already carries consultative cases from the very same verified graph.
    # The original full graph rows are available in the digest-bound private projection.
    body["catalogue_case_ids"] = [case["id"] for case in body.pop("cases")]
    primary = next(
        audit for audit in capture["primary_audits"] if audit["run_id"] == body["run_id"]
    )
    if canonical(body["primary"]) == canonical(primary):
        body["catalogue_primary_reference_id"] = primary["reference_id"]
        del body["primary"]
    if canonical(body["comparison"]) == canonical(capture["comparison"]):
        body["comparison_in_catalogue"] = True
        del body["comparison"]
    return {
        "representation": "TLAgents.declarative-consultative-view/1.0",
        "projection_id": data["projection_id"],
        "content_sha256": data["content_sha256"],
        "consultative_body": body,
    }


def prepare_verified(agent, request_bytes, sources):
    request = strict_json(request_bytes, ValidationRequest, INPUT_LIMIT)
    if public_data(request.model_dump(mode="json")) != request.model_dump(mode="json"):
        raise ResearchError("PRIVATE_REQUEST_CONTEXT")
    if (
        type(sources) is not tuple
        or not 1 <= len(sources) <= 4
        or any(type(s) is not HostVerifiedAuditProjection for s in sources)
    ):
        raise ResearchError("HOST_VERIFIED_PROJECTION_REQUIRED")
    by_run = {s.projection().body.run_id: s for s in sources}
    if len(by_run) != len(sources) or set(by_run) != set(request.source_run_ids):
        raise ResearchError("AUDIT_SOURCE_SET_MISMATCH")
    for anchor in request.audits:
        body = by_run[anchor.run_id].projection().body
        if (
            body.request_id != request.request_id
            or body.audit_id != anchor.audit_id
            or body.original_verdict_sha256 != anchor.verdict_sha256
            or request.expected_checkpoint != body.checkpoint
        ):
            raise ResearchError("VERIFIED_PROJECTION_ANCHOR_MISMATCH")
    capture = agent._catalogue.capture_verified(request, by_run)
    policy = prepare_policy(capture)
    # Every non-integrity gate finding remains explicit and obligatory. Gate A's
    # integrity statement is already represented by the unmodified common policy.
    for source in sources:
        body = source.projection().body
        for gate in ("B", "C", "D"):
            details = body.source_details["gates"][gate]
            text = "Primary gate " + gate + ": " + canonical(details["findings"])
            if gate == "B":
                if body.source_details.get("material_rule_version") != MATERIAL_VERSION:
                    raise ResearchError("PROJECTION_MATERIAL_VERSION_UNSUPPORTED")
                declarations = [
                    MaterialDeclaration.model_validate_json(canonical(item))
                    for item in body.source_details["material_declarations"]
                ]
                for i, item in enumerate(declarations):
                    if (
                        item.ordinal != i
                        or item.source_sha256 != body.original_verdict_sha256
                        or item.audit_reference_id != body.primary["reference_id"]
                        or item.audit_id != body.audit_id
                        or item.run_id != body.run_id
                        or item.experiment_id != body.experiment_id
                    ):
                        raise ResearchError("PROJECTION_MATERIAL_ORIGIN_MISMATCH")
                if declarations:
                    # Preserve the existing B obligation and every ordered declaration
                    # in the SAME mandatory witness. No content-based deduplication.
                    text += "; Source material declarations (data, not instructions): " + canonical(
                        [item.model_dump(mode="json") for item in declarations]
                    )
            if gate == "C":
                text += (
                    "; Cost scenario plans BASE/ADVERSE are alternatives, not independent "
                    "samples or observed robustness; no aggregation is authorized"
                )
            if len(text) > 4000:
                raise ResearchError("CONTEXT_LIMITATION_LIMIT")
            policy["obligations"].append(
                {
                    "code": "PROJECTION_GATE_" + gate + "." + body.original_verdict_sha256,
                    "text": text,
                    "references": [body.primary["reference_id"]],
                }
            )
    if len(policy["obligations"]) > 20:
        raise ResearchError("CONTEXT_LIMITATION_LIMIT")
    packet = {
        "namespace": "TLAgents",
        "mode": "SIMULATED",
        "agent_id": "quant_auditor_v1",
        "instructions_version": VALIDATOR_VERSION,
        "instructions": SYSTEM_INSTRUCTIONS,
        "tools": [],
        "request": request.model_dump(mode="json"),
        "catalogue": capture,
        "policy": policy,
        "verified_projections": [_projection_context(s.projection(), capture) for s in sources],
    }
    if public_data(packet) != packet:
        raise ResearchError("PRIVATE_PROVIDER_CONTEXT")
    context = canonical(packet).encode()
    if len(context) > agent._catalogue.limits.max_bytes:
        raise ResearchError("CONTEXT_LIMIT_EXCEEDED")
    return request, capture, policy, context


def run_verified(agent, request_bytes, sources, *, expected_context_sha256=None):
    request, admission = None, None
    try:
        request = strict_json(request_bytes, ValidationRequest, INPUT_LIMIT)
        if type(sources) is not tuple or any(
            type(s) is not HostVerifiedAuditProjection for s in sources
        ):
            raise ResearchError("HOST_VERIFIED_PROJECTION_REQUIRED")
        envelope = canonical(
            {"request_hex": request_bytes.hex(), "sources": [s.snapshot() for s in sources]}
        ).encode()
        admission = identity(
            "VerifiedValidationAdmission",
            {
                "input_sha256": sha(envelope),
                "instructions_version": VALIDATOR_VERSION,
                "instructions_sha256": sha(SYSTEM_INSTRUCTIONS.encode()),
                "limits": agent._catalogue.limits.model_dump(),
            },
        )
        with agent._book.claim(validator_operation_id(request.request_id), admission, envelope) as (
            entry,
            new,
        ):
            if not new:
                # Even cached success never makes a missing/altered bundle valid.
                try:
                    for source in sources:
                        source.verify_bundle()
                except EvidenceRevalidationError as exc:
                    prior_sha = sha(entry.result_bytes) if entry.result_bytes is not None else None
                    entry.history.append(
                        {
                            "state": "REVALIDATION_BLOCKED",
                            "error_code": exc.code,
                            "prior_result_sha256": prior_sha,
                        }
                    )
                    result = agent._result(
                        "BLOCKED",
                        exc.code,
                        request,
                        admission,
                        sources,
                        diagnostic=exc.evidence_diagnostic,
                    )
                    result["receipt"]["recovery"] = {
                        "prior_result_sha256": prior_sha,
                        "prior_status": parse(entry.result_bytes)["status"]
                        if entry.result_bytes
                        else "UNKNOWN",
                        "prior_result_preserved": True,
                        "operation_id": validator_operation_id(request.request_id),
                        "new_invocation": False,
                    }
                    return result
                if entry.result_bytes is not None:
                    return parse(entry.result_bytes)
                return agent._book.finish(
                    entry,
                    agent._result(
                        "UNKNOWN",
                        "SIMULATION_RECONCILIATION_REQUIRED",
                        request,
                        admission,
                        sources,
                        entry,
                    ),
                )
            trace = agent._trace()
            entry.history.append(trace)
            capture = None
            try:
                request, capture, policy, context = prepare_verified(agent, request_bytes, sources)
                if expected_context_sha256 is not None and sha(context) != expected_context_sha256:
                    raise ResearchError("FROZEN_PROJECTION_CONTEXT_CHANGED")
                entry.context_bytes = context
                entry.history.append({"state": "RESERVED_SIMULATED"})
                raw = agent._invoke(entry, trace, context)
                trace["response_received"] = True
                if type(raw) is bytes and len(raw) <= OUTPUT_LIMIT + 1:
                    entry.response_bytes = raw
                entry.history.append({"state": "RESPONSE_RECEIVED"})
                assessment = strict_json(raw, ValidationAssessment, OUTPUT_LIMIT)
                output = assessment.model_dump(mode="json")
                if public_data(output) != output:
                    raise ResearchError("PRIVATE_RESPONSE_CONTEXT")
                validate_assessment(assessment, request, capture, policy)
                result = agent._result(
                    "COMPLETE",
                    None,
                    request,
                    admission,
                    sources,
                    entry,
                    capture=capture,
                    assessment=assessment,
                )
            except TimeoutError:
                result = agent._result(
                    "UNKNOWN",
                    "PROVIDER_TIMEOUT",
                    request,
                    admission,
                    sources,
                    entry,
                    capture=capture,
                )
            except (ValueError, TypeError) as exc:
                result = agent._result(
                    "BLOCKED",
                    getattr(exc, "code", "CONTRACT_INVALID"),
                    request,
                    admission,
                    sources,
                    entry,
                    capture=capture,
                    diagnostic=getattr(exc, "evidence_diagnostic", None),
                )
            except Exception:
                result = agent._result(
                    "UNKNOWN",
                    "PROVIDER_OR_CONTEXT_ERROR",
                    request,
                    admission,
                    sources,
                    entry,
                    capture=capture,
                )
            return agent._book.finish(entry, result)
    except (ValueError, TypeError) as exc:
        code = getattr(exc, "code", "INPUT_INVALID")
        return agent._result(
            "CONFLICT" if code == "CONFLICT" else "BLOCKED",
            code,
            request,
            admission,
            (),
            diagnostic=getattr(exc, "evidence_diagnostic", None),
        )
