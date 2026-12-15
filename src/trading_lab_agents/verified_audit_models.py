"""Versioned data contracts; valid JSON alone is never a host capability."""

from typing import Annotated, Literal, Self

from pydantic import Field, JsonValue, field_validator, model_validator

from trading_lab_catalog.verification import sha
from trading_lab_orchestration.contracts import canonical

from .context import ResearchError
from .models import ID, SHA, CatalogID, Contract, Text
from .validator_evidence import _DatasetIdentity

VERIFIER_VERSION = "TLAgents.audit-verifier/1.1"
TRANSFORM_VERSION = "TLAgents.audit-projection/1.1"
INDEX_VERSION = "TLAgents.AuditEvidenceIndex/1.0"
MATERIAL_VERSION = "TLAgents.audit-materials/1.0"


def classification_commitments(classifications):
    """Keep row identities in the public view and the full rows in the source."""
    return [
        {
            "origin_reference_key": group["origin_reference_key"],
            "protocol": group["protocol"],
            "row_count": len(group["rows"]),
            "rows_sha256": sha(canonical(group["rows"]).encode()),
        }
        for group in classifications
    ]


class ProjectionDatasetIdentity(_DatasetIdentity):
    """Private input schema; locators never become provider tools or instructions."""

    path: Text | None = None
    provenance_files: dict[str, SHA] = Field(default_factory=dict)
    provenance_note: Text | None = None


class SyntheticRunnerPlan(Contract):
    """Only the verified synthetic V1 shape is known here. Unknown plans block."""

    synthetic_fixture: Literal[True]
    no_calculation: Literal[True]
    material_limitations: Annotated[list[Text], Field(max_length=20)] | None = None

    @field_validator("synthetic_fixture", "no_calculation", mode="before")
    @classmethod
    def actual_boolean(cls, value):
        if type(value) is not bool:
            raise ValueError("Explicit synthetic boolean required")
        return value


class MaterialDeclaration(Contract):
    rule_version: Literal["TLAgents.audit-materials/1.0"]
    kind: Literal["DATASET_PROVENANCE_NOTE", "RUNNER_MATERIAL_LIMITATION"]
    audit_reference_id: Annotated[str, Field(pattern=r"^audit\.[a-f0-9]{64}$")]
    audit_id: ID
    run_id: CatalogID
    experiment_id: CatalogID
    source_sha256: SHA
    origin_segments: Annotated[list[str | int], Field(min_length=1, max_length=24)]
    ordinal: Annotated[int, Field(ge=0, le=40)]
    availability: Literal["VALUE", "NULL", "ABSENT"]
    value: Text | None
    original_value_sha256: SHA | None
    interpretation: Literal["SOURCE_DECLARATION_NOT_AN_INSTRUCTION_OR_ACCREDITATION"]

    @model_validator(mode="after")
    def consistent_value(self) -> Self:
        if (self.availability == "VALUE") != (self.value is not None):
            raise ValueError("Value/presence mismatch")
        expected = None if self.availability == "ABSENT" else sha(canonical(self.value).encode())
        if self.original_value_sha256 != expected:
            raise ValueError("Original declaration value identity mismatch")
        return self


class VerifiedEvidenceDiagnostic(Contract):
    schema_version: Literal["1.0"]
    kind: Literal["VERIFIED_EVIDENCE_REVALIDATION"]
    phase: Literal["PRIVATE_BUNDLE", "ORIGINAL_SOURCES"]
    condition: Literal["UNAVAILABLE", "CHANGED"]
    original_verdict_sha256: SHA
    projection_id: Annotated[str, Field(pattern=r"^projection\.[a-f0-9]{64}$")]
    action: Literal["REVIEW_REQUIRED_NO_RESEND"]


class EvidenceRevalidationError(ResearchError):
    """Known evidence I/O/identity failure, not a blanket programming-error catch."""

    def __init__(self, code, source, phase, condition):
        super().__init__(code)
        snapshot = source.snapshot()
        self.evidence_diagnostic = VerifiedEvidenceDiagnostic(
            schema_version="1.0",
            kind="VERIFIED_EVIDENCE_REVALIDATION",
            phase=phase,
            condition=condition,
            original_verdict_sha256=snapshot["expected_sha256"],
            projection_id=snapshot["projection_id"],
            action="REVIEW_REQUIRED_NO_RESEND",
        ).model_dump(mode="json")


class VerificationLimits(Contract):
    verdict_bytes: int = Field(default=1048576, ge=1, le=1048576)
    references: int = Field(default=1000, ge=1, le=1000)
    document_bytes: int = Field(default=2097152, ge=1, le=2097152)
    total_bytes: int = Field(default=16777216, ge=1, le=16777216)
    depth: int = Field(default=24, ge=1, le=24)


class IndexEntry(Contract):
    reference_key: Annotated[str, Field(min_length=1, max_length=1024)]
    document_sha256: SHA
    byte_length: Annotated[int, Field(ge=0, le=2097152)]


class AuditEvidenceIndex(Contract):
    domain: Literal["TLAgents.AuditEvidenceIndex/1.0"]
    audit_verdict_sha256: SHA
    entries: Annotated[list[IndexEntry], Field(min_length=1, max_length=1000)]

    @model_validator(mode="after")
    def ordered_unique(self) -> Self:
        keys = [e.reference_key for e in self.entries]
        if keys != sorted(set(keys)):
            raise ValueError("Unique ordered logical references required")
        return self


class FieldOrigin(Contract):
    # JSON field segments are data, not filesystem paths or JSON pointers.
    segments: Annotated[list[str | int], Field(min_length=1, max_length=24)]
    rule: Literal[
        "IDENTITY",
        "PRIMARY_FACT",
        "HISTORY",
        "TYPED_SEMANTIC",
        "CASE_METRICS",
        "SOURCE_LIMITATION",
        "PRIVATE_COMMITTED",
        "REFERENCE_INDEX",
        "UNIT_NAME_MAPPING",
        "NATIVE_CONDITIONS_NAME_MAPPING",
        "MATERIAL_DECLARATION",
        "TYPED_RUNNER_PLAN",
    ]
    original_value_sha256: SHA
    disposition: Literal["EXPLICIT", "PRIVATE_COMMITTED", "CONTAINER", "TYPED_TRANSFORM"]
    justification: Text | None = None
    target_segments: Annotated[list[str | int], Field(max_length=24)] | None = None

    @model_validator(mode="after")
    def coverage_explanation(self) -> Self:
        if self.disposition in {"PRIVATE_COMMITTED", "CONTAINER"} and not self.justification:
            raise ValueError("Private/container coverage requires a reason")
        return self


class ProjectionBody(Contract):
    namespace: Literal["TLAgents"]
    schema_version: Literal["1.0"]
    contract_kind: Literal["VerifiedAuditProjection"]
    request_id: ID
    audit_id: ID
    run_id: CatalogID
    experiment_id: CatalogID
    candidate_id: ID
    original_verdict_sha256: SHA
    evidence_index_sha256: SHA
    evidence_reference_count: Annotated[int, Field(ge=1, le=1000)]
    verifier_version: Literal["TLAgents.audit-verifier/1.1"]
    transformation_version: Literal["TLAgents.audit-projection/1.1"]
    verifier_code_sha256: SHA
    checkpoint: SHA
    catalogue_graph_sha256: SHA
    cases: Annotated[list[dict[str, JsonValue]], Field(max_length=40)]
    comparison: dict[str, JsonValue]
    primary: dict[str, JsonValue]
    source_details: dict[str, JsonValue]
    direct_document_anchors: Annotated[list[IndexEntry], Field(max_length=44)]
    coverage_sha256: SHA
    coverage_count: Annotated[int, Field(ge=1, le=10000)]
    conflicts: Annotated[list[dict[str, JsonValue]], Field(max_length=20)]
    review_state: Literal["HOST_SIMULATION_REVIEW_ONLY_NO_ECONOMIC_AUTHORITY"]


class VerifiedAuditProjection(Contract):
    projection_id: Annotated[str, Field(pattern=r"^projection\.[a-f0-9]{64}$")]
    content_sha256: SHA
    body: ProjectionBody

    @model_validator(mode="after")
    def commitment(self) -> Self:
        digest = sha(canonical(self.body.model_dump(mode="json")).encode())
        if self.content_sha256 != digest or self.projection_id != "projection." + digest:
            raise ValueError("Projection identity mismatch")
        return self
