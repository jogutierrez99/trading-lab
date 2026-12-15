"""Closed, versioned transformations of host-verified audit facts."""

from quant_lab.lab_schema import Experiment
from trading_lab_catalog.read_models import public_data
from trading_lab_catalog.verification import parse, sha
from trading_lab_orchestration.contracts import canonical

from .context import ResearchError
from .designer_semantics import Evaluation
from .verified_audit_models import (
    MATERIAL_VERSION,
    FieldOrigin,
    MaterialDeclaration,
    ProjectionDatasetIdentity,
    SyntheticRunnerPlan,
    classification_commitments,
)

OBSERVATIONS = {
    "base_commit",
    "code_provenance",
    "dataset_identity",
    "execution_plan",
    "final_files",
    "hypothesis_manifest_sha256",
    "implementation_checks",
    "implementation_origin",
    "implementation_provenance",
    "independent_economic_evidence",
    "model_development_attempts",
    "native_interface",
    "native_results",
    "protocol",
    "protocol_sha256",
    "resolved_configuration",
    "runner_plan",
    "runner_status",
    "scope",
    "search_history",
    "selection_history",
    "summary",
    "synthetic",
    "search_history_scope",
}


def _runner_plan_projection(observations):
    """Distinguish a real native run on synthetic data from a no-calculation fixture."""
    try:
        raw = observations["runner_plan"]
        if observations.get("implementation_origin") != "DECLARATIVE_VERIFIED":
            fixture = SyntheticRunnerPlan.model_validate_json(canonical(raw))
            return "TLAgents.synthetic-runner-plan/1.0", fixture.model_dump(
                mode="json", exclude_unset=True
            )
        plan = Experiment.model_validate_json(canonical(raw))
        historical = observations.get("scope") == "DECLARED_RESEARCH_PERIODS"
        if (
            observations.get("synthetic") is not (not historical)
            or observations.get("scope") not in {"SYNTHETIC_TECHNICAL", "DECLARED_RESEARCH_PERIODS"}
            or observations.get("runner_status") != "COMPLETE"
            or plan.strategy.id != "declarative_ohlcv"
            or len(plan.markets) != 1
            or len(plan.modes) != 1
            or plan.markets[0].dataset_format != "bundle"
            or plan.markets[0].timeframe not in {"1h", "4h", "1d"}
            or plan.markets[0].dataset_id is None
            or plan.markets[0].perpetual_data is not None
            or plan.execution.market_mode not in {"spot", "synthetic"}
            or plan.modes[0] not in {"LONG_ONLY", "SHORT_ONLY"}
            or plan.strategy_parameters
            or plan.diagnostic_periods
            or plan.validation.walk_forward
            or set(plan.validation.cost_stress) != {"adverse"}
            or plan.costs is None
            or historical
            and (
                plan.execution.market_mode != "spot"
                or plan.modes != ["LONG_ONLY"]
                or plan.markets[0].symbol != "BTCUSDT"
                or plan.markets[0].timeframe != "1h"
            )
        ):
            raise ValueError("Unsupported declarative native runner plan")
        dataset_pins = observations["dataset_identity"]
        if (
            len(dataset_pins) != 1
            or dataset_pins[0]["kind"] != ("LOCAL_HISTORICAL" if historical else "SYNTHETIC")
            or dataset_pins[0]["dataset_id"] != plan.markets[0].dataset_id
        ):
            raise ValueError("Native runner plan dataset mismatch")
        fields = plan.model_dump(
            mode="json",
            exclude={
                "app": True,
                "description": True,
                "strategy": {"config"},
                "markets": {"__all__": {"dataset"}},
            },
        )
        representation = (
            "TLAgents.declarative-historical-runner-plan/1.0"
            if historical
            else "TLAgents.declarative-native-runner-plan/1.0"
        )
        return representation, fields
    except (KeyError, TypeError, ValueError, IndexError):
        raise ResearchError("PROJECTION_RUNNER_PLAN_UNSUPPORTED") from None


def transform(verdict, primary, specification, bridge):
    """Never selects winners or computes metrics. Unknown material formats block."""
    full = verdict.model_dump(mode="json")
    observations = full["observations"]
    if set(observations) - OBSERVATIONS:
        raise ResearchError("PROJECTION_UNKNOWN_OBSERVATION")
    for item in observations["native_results"]:
        if set(item) != {"backtest_id", "metadata", "result"} or set(item["result"]) != {
            "metrics",
            "rejections",
            "trades",
            "equity_sha256",
        }:
            raise ResearchError("PROJECTION_UNKNOWN_RESULT_FORMAT")
    history = primary["scientific_history"]
    raw = history["selection_history"].get("robustness_plan")
    if raw is not None:
        try:
            semantic = parse(raw)
            if (
                type(semantic) is not dict
                or set(semantic) != {"semantic_version", "declared", "scientific_data"}
                or semantic["semantic_version"] != "TLAgents.semantic/1.0"
                or type(semantic["declared"]) is not str
            ):
                raise ValueError("Unknown semantic envelope")
            declared = Evaluation.model_validate_json(semantic["declared"]).model_dump(mode="json")
        except (ValueError, TypeError):
            raise ResearchError("PROJECTION_SEMANTIC_FORMAT_UNSUPPORTED") from None
        expected = {
            "cost_scenarios": sorted(specification.cost_scenarios, key=lambda c: c.name),
            "capability_fingerprint": bridge["facts"]["capability_fingerprint"],
            "protocol_sha256": bridge["facts"]["protocol_sha256"],
            "dataset_sha256": bridge["facts"]["dataset_file_sha256"],
        }
        expected["cost_scenarios"] = [c.model_dump(mode="json") for c in expected["cost_scenarios"]]
        if semantic["scientific_data"] != expected:
            raise ResearchError("PROJECTION_SEMANTIC_IDENTITY_CONTRADICTION")
        history["selection_history"]["robustness_plan"] = {
            "representation": "TLAgents.semantic-value/1.0",
            "original_value_sha256": sha(raw.encode()),
            "declared": declared,
            "scientific_data": semantic["scientific_data"],
        }
    coverage = []

    def origin(segments, value, rule, explicit=True, *, disposition=None, reason=None, target=None):
        disposition = disposition or ("EXPLICIT" if explicit else "PRIVATE_COMMITTED")
        coverage.append(
            FieldOrigin(
                segments=segments,
                rule=rule,
                original_value_sha256=sha(canonical(value).encode()),
                disposition=disposition,
                justification=reason
                or (
                    "Full bytes retained in the private index; local locators and auxiliary "
                    "verification material are not consultation inputs."
                    if disposition == "PRIVATE_COMMITTED"
                    else None
                ),
                target_segments=target,
            ).model_dump(mode="json")
        )

    for gate, value in full["gates"].items():
        origin(["gates", gate, "references"], value["references"], "REFERENCE_INDEX", False)
        for field in ("status", "findings"):
            origin(
                ["gates", gate, field],
                value[field],
                "SOURCE_LIMITATION",
                target=["source_details", "gates", gate, field],
            )
    for i, value in enumerate(observations["native_results"]):
        origin(
            ["observations", "native_results", i, "metadata"],
            value["metadata"],
            "NATIVE_CONDITIONS_NAME_MAPPING",
            disposition="TYPED_TRANSFORM",
            target=["source_details", "native_cases", i, "experimental_conditions"],
        )
        origin(
            ["observations", "native_results", i, "result", "trades"],
            value["result"]["trades"],
            "PRIVATE_COMMITTED",
            False,
        )
        origin(
            ["observations", "native_results", i, "backtest_id"],
            value["backtest_id"],
            "PRIMARY_FACT",
            target=["source_details", "native_cases", i, "backtest_id"],
        )
        for field in ("metrics", "rejections", "equity_sha256"):
            origin(
                ["observations", "native_results", i, "result", field],
                value["result"][field],
                "CASE_METRICS",
                target=["source_details", "native_cases", i, field],
            )

    for key, value in sorted(full.items()):
        rule = (
            "REFERENCE_INDEX"
            if key == "references"
            else "SOURCE_LIMITATION"
            if key in {"gates", "blockers", "uncertainties"}
            else "UNIT_NAME_MAPPING"
            if key == "consumption"
            else "IDENTITY"
        )
        # Composite parents are not claims that every descendant is visible.
        if isinstance(value, (dict, list)):
            origin(
                [key],
                value,
                rule,
                disposition="CONTAINER",
                reason=(
                    "Container accounted by child transformations or private retention, "
                    "not full disclosure."
                ),
            )
        else:
            origin([key], value, rule)
    for key, value in sorted(observations.items()):
        explicit = key in {
            "hypothesis_manifest_sha256",
            "protocol",
            "protocol_sha256",
            "runner_status",
            "search_history",
            "selection_history",
            "native_results",
            "summary",
            "independent_economic_evidence",
            "synthetic",
            "dataset_identity",
            "resolved_configuration",
        }
        rule = (
            "HISTORY"
            if key in {"search_history", "selection_history"}
            else "CASE_METRICS"
            if key == "native_results"
            else "PRIMARY_FACT"
            if explicit
            else "PRIVATE_COMMITTED"
        )
        if key in {"dataset_identity", "runner_plan", "native_results"}:
            if key == "runner_plan":
                rule = "TYPED_RUNNER_PLAN"
            origin(
                ["observations", key],
                value,
                rule,
                disposition="CONTAINER",
                reason=(
                    "Closed child rules below account for material values; parent is not EXPLICIT."
                ),
            )
        elif key == "resolved_configuration":
            origin(
                ["observations", key],
                value,
                "PRIVATE_COMMITTED",
                False,
                reason=(
                    "Original resolved bytes are checked against the source pin; "
                    "public hash domains and case conditions are separate. "
                    "No public full-configuration claim."
                ),
            )
        elif key in {"selection_history", "search_history"}:
            origin(
                ["observations", key],
                value,
                rule,
                disposition="TYPED_TRANSFORM",
                target=["primary", "scientific_history", key],
            )
        else:
            origin(["observations", key], value, rule, explicit)
    if raw is not None:
        origin(["observations", "selection_history", "robustness_plan"], raw, "TYPED_SEMANTIC")
    declarations = []

    def declaration(kind, segments, value, *, present=True):
        item = MaterialDeclaration(
            rule_version=MATERIAL_VERSION,
            kind=kind,
            audit_reference_id=primary["reference_id"],
            audit_id=verdict.audit_id,
            run_id=verdict.run_id,
            experiment_id=verdict.experiment_id,
            source_sha256=primary["sha256"],
            origin_segments=segments,
            ordinal=len(declarations),
            availability="ABSENT" if not present else "NULL" if value is None else "VALUE",
            value=value,
            original_value_sha256=sha(canonical(value).encode()) if present else None,
            interpretation="SOURCE_DECLARATION_NOT_AN_INSTRUCTION_OR_ACCREDITATION",
        )
        declarations.append(item.model_dump(mode="json"))
        if present:
            origin(
                segments,
                value,
                "MATERIAL_DECLARATION",
                disposition="TYPED_TRANSFORM",
                target=["source_details", "material_declarations", item.ordinal, "value"],
            )

    identities = observations.get("dataset_identity")
    for i, dataset in enumerate(identities or []):
        try:
            parsed = ProjectionDatasetIdentity.model_validate_json(canonical(dataset))
        except ValueError:
            raise ResearchError("PROJECTION_DATASET_PROVENANCE_INVALID") from None
        declaration(
            "DATASET_PROVENANCE_NOTE",
            ["observations", "dataset_identity", i, "provenance_note"],
            parsed.provenance_note,
            present="provenance_note" in dataset,
        )
        for key, value in dataset.items():
            if key == "provenance_note":
                continue
            segments = ["observations", "dataset_identity", i, key]
            if key in {"path", "provenance_files"}:
                origin(
                    segments,
                    value,
                    "PRIVATE_COMMITTED",
                    False,
                    reason=(
                        "Private input locators; identities and bytes are verified "
                        "in the complete index, not provider tools."
                    ),
                )
            else:
                origin(
                    segments,
                    value,
                    "PRIMARY_FACT",
                    target=["primary", "identity_pins", "datasets", "source_pins", i, key],
                )
    representation, runner_fields = _runner_plan_projection(observations)
    native_runner = representation in {
        "TLAgents.declarative-native-runner-plan/1.0",
        "TLAgents.declarative-historical-runner-plan/1.0",
    }
    for key, value in observations["runner_plan"].items():
        if native_runner:
            retained = key in runner_fields
            origin(
                ["observations", "runner_plan", key],
                value,
                "TYPED_RUNNER_PLAN",
                disposition=(
                    "TYPED_TRANSFORM"
                    if key in {"strategy", "markets"}
                    else "EXPLICIT"
                    if retained
                    else "PRIVATE_COMMITTED"
                ),
                target=["source_details", "runner_plan", "fields", key] if retained else None,
            )
            continue
        if key != "material_limitations":
            origin(
                ["observations", "runner_plan", key],
                value,
                "TYPED_RUNNER_PLAN",
                target=["source_details", "runner_plan", "fields", key],
            )
    if "material_limitations" in runner_fields:
        limitations = runner_fields["material_limitations"]
        if limitations is None:
            declaration(
                "RUNNER_MATERIAL_LIMITATION",
                ["observations", "runner_plan", "material_limitations"],
                None,
            )
        else:
            origin(
                ["observations", "runner_plan", "material_limitations"],
                limitations,
                "TYPED_RUNNER_PLAN",
                disposition="CONTAINER",
                reason=(
                    "Each ordered occurrence has its own declaration; "
                    "no deduplication or truncation."
                ),
            )
            for i, value in enumerate(limitations):
                declaration(
                    "RUNNER_MATERIAL_LIMITATION",
                    ["observations", "runner_plan", "material_limitations", i],
                    value,
                )
    classifications = [
        {("origin_reference_key" if k == "source" else k): v for k, v in item.items()}
        for item in verdict.original_classifications
    ]
    if representation == "TLAgents.declarative-historical-runner-plan/1.0":
        classification_details = {
            "classification_commitments": classification_commitments(classifications)
        }
        for i, group in enumerate(classifications):
            origin(
                ["original_classifications", i, "rows"],
                group["rows"],
                "PRIVATE_COMMITTED",
                disposition="PRIVATE_COMMITTED",
                reason="Exact classification rows remain in the sealed original verdict and index.",
                target=["source_details", "classification_commitments", i, "rows_sha256"],
            )
    else:
        classification_details = {"classifications": classifications}
    # Full original paths and the full reference lists remain private. Each gate's
    # exact finding and status stays explicit; its complete member list is committed.
    details = {
        "material_rule_version": MATERIAL_VERSION,
        "material_declarations": declarations,
        "runner_plan": {
            "representation": representation,
            "fields": runner_fields,
        },
        "primary_control": {
            k: v
            for k, v in full.items()
            if k
            not in {
                "references",
                "observations",
                "gates",
                "original_classifications",
                "consumption",
                "implementation_id",
            }
        },
        "implementation_identity": {
            "domain": "PRIVATE_IMPLEMENTATION_IDENTIFIER_JSON_SHA256",
            "sha256": sha(canonical(verdict.implementation_id).encode()),
            "origin_segments": ["implementation_id"],
        },
        "gates": {
            k: {
                "status": g.status,
                "findings": g.findings,
                "reference_subset_sha256": sha(canonical(sorted(g.references)).encode()),
            }
            for k, g in verdict.gates.items()
        },
        **classification_details,
        "summary": observations.get("summary"),
        "native_cases": [
            {
                "backtest_id": item["backtest_id"],
                "experimental_conditions": item["metadata"],
                "metrics": item["result"]["metrics"],
                "rejections": item["result"]["rejections"],
                "trade_rows_sha256": sha(canonical(item["result"]["trades"]).encode()),
                "trade_record_count": len(item["result"]["trades"]),
                "equity_sha256": item["result"]["equity_sha256"],
            }
            for item in observations["native_results"]
        ],
        "independent_economic_evidence": observations.get("independent_economic_evidence"),
        "synthetic": observations.get("synthetic"),
        "consumption": {
            (
                "api_input_units"
                if k == "api_input_tokens"
                else "api_output_units"
                if k == "api_output_tokens"
                else k
            ): v
            for k, v in verdict.consumption.items()
        },
        "unit_field_mapping": {
            "api_input_units": ["consumption", "api_input_tokens"],
            "api_output_units": ["consumption", "api_output_tokens"],
        },
        "api_cost_measured_eur": verdict.api_cost_measured_eur,
        "model_executed": verdict.model_executed,
        "recommended_next_test": verdict.recommended_next_test,
        "scope_of_verification": verdict.scope_of_verification,
    }
    if public_data(primary) != primary or public_data(details) != details:
        raise ResearchError("PROJECTION_PRIVATE_MATERIAL")
    return primary, details, coverage
