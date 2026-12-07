"""Frozen research admission documents. Only the trusted host records approvals."""

from datetime import datetime
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator

from trading_lab_catalog.verification import parse, sha

from .contracts import canonical
from .real_cost import calculate

ID = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")]
SHA = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
Positive = Annotated[int, Field(gt=0)]
Tokens = Annotated[int, Field(ge=1, le=4000)]


def timestamp(s):
    return datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ")


def valid_date(s):
    timestamp(s)
    return s


UTCText = Annotated[
    str,
    Field(pattern=r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$"),
    AfterValidator(valid_date),
]


class Document(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        strict=True,
        frozen=True,
        hide_input_in_errors=True,
        revalidate_instances="always",
    )

    def wire(self):
        return canonical(self.model_dump(mode="json")).encode()

    def digest(self):
        return sha(self.wire())

    @classmethod
    def decode(cls, raw):
        if type(raw) is not bytes or len(raw) > cls.size_limit():
            raise ValueError("ADMISSION_DOCUMENT_LIMIT")
        try:
            return cls.model_validate(parse(raw.decode("utf-8")))
        except (ValueError, TypeError):
            pass
        raise ValueError("INVALID_ADMISSION_DOCUMENT")

    @classmethod
    def size_limit(cls):
        return 65536


class RecordRef(Document):
    record_id: ID
    sha256: SHA
    bytes: Annotated[int, Field(ge=1, le=1048576)]
    encoding: Literal["UTF-8"]
    media_type: Literal["application/json"]


class Validity(Document):
    issued_at_utc: UTCText
    expires_at_utc: UTCText


class EvidenceRef(Document):
    record_id: ID
    sha256: SHA
    evidence_kind: ID
    valid_from_utc: UTCText
    expires_at_utc: UTCText


class SlotBinding(Document):
    request_id: ID
    origin_key: ID
    stage: Literal["RESEARCH"]
    revision: Annotated[int, Field(ge=1, le=1)]
    slot_key: SHA
    agent_id: Literal["quant_researcher_v1"]

    @model_validator(mode="after")
    def check_slot(self):
        if self.slot_key != sha(
            canonical(["TLAgents.coordination/1.1", self.request_id, "RESEARCH", 1]).encode()
        ):
            raise ValueError("INVALID_SLOT")
        return self


class ServiceBinding(Document):
    organization_id: ID
    project_id: ID
    service_account_id: ID
    api_key_id: ID
    service_attestation_ref: ID
    service_attestation_sha256: SHA


class ScientificBinding(Document):
    research_request_ref: RecordRef
    source_set_ref: RecordRef
    catalogue_capture_ref: RecordRef
    context_ref: RecordRef
    checkpoint_ref: RecordRef
    checkpoint_sha256: SHA
    instructions_ref: RecordRef
    schema_ref: RecordRef


class InferenceBinding(Document):
    provider: Literal["openai"]
    model_id: Literal["gpt-5.4-mini-2026-03-17"]
    model_snapshot: Literal["gpt-5.4-mini-2026-03-17"]
    model_profile_id: ID
    model_profile_version: ID
    model_profile_sha256: SHA
    adapter_protocol: Literal["TLAgents.openai-real-research/1.0"]
    response_contract: Literal["ResearchHypothesis/1.0"]
    parser_profile_id: ID
    parser_profile_version: ID
    parser_profile_sha256: SHA
    body_ref: RecordRef
    count_request_ref: RecordRef
    mapping_rule: Literal["TLAgents.CountProjection/1.0"]


class OperatorApproval(Document):
    actor_id: ID
    action_id: ID
    authorization_record_ref: ID
    authorization_record_sha256: SHA
    approved_permit_sha256: SHA
    authorized_at_utc: UTCText


class Endpoint(Document):
    method: Literal["POST"]
    origin: Literal["https://api.openai.com"]
    path: Literal["/v1/responses", "/v1/responses/input_tokens"]


class Consent(Document):
    purpose: Literal["COUNT_ONLY", "GENERATE_ONCE"]
    transmitted_records: Annotated[list[RecordRef], Field(min_length=1, max_length=1)]
    consent_evidence_ref: EvidenceRef


class Limits(Document):
    count_invocations: Annotated[int, Field(ge=0, le=1)]
    generate_invocations: Annotated[int, Field(ge=0, le=1)]
    automatic_retries: Annotated[int, Field(ge=0, le=0)]
    timeout_seconds: Annotated[int, Field(ge=30, le=30)]
    host_deadline_seconds: Annotated[int, Field(ge=60, le=60)]
    response_bytes_max: Annotated[int, Field(ge=65536, le=65536)]


class GenerateLimits(Limits):
    max_output_tokens: Annotated[int, Field(ge=128, le=1200)]


class Permit(Document):
    namespace: Literal["TLAgents"]
    schema_version: Literal["1.0"]
    admission_policy: Literal["TLAgents.RealResearchAdmission/1.1"]
    permit_id: ID
    slot: SlotBinding
    scientific: ScientificBinding
    inference: InferenceBinding
    service: ServiceBinding
    validity: Validity
    consent: Consent
    endpoint: Endpoint
    downstream_effects: Annotated[list[str], Field(max_length=0)]
    real_dispatch_gate: Literal["B4_B5_SEPARATE_AUTHORIZATION_REQUIRED"]
    operator_approval: OperatorApproval

    @model_validator(mode="after")
    def check_phase(self):
        count = isinstance(self, CountOnlyPermit)
        phase = "COUNT_ONLY" if count else "GENERATE_ONCE"
        bound = self.inference.count_request_ref if count else self.inference.body_ref
        start = self.validity.issued_at_utc
        end = self.validity.expires_at_utc
        if not (
            start <= self.operator_approval.authorized_at_utc < end
            and (timestamp(end) - timestamp(start)).total_seconds() <= (1800 if count else 600)
            and self.endpoint.path == ("/v1/responses/input_tokens" if count else "/v1/responses")
            and self.consent.purpose == phase
            and self.consent.transmitted_records == [bound]
            and self.limits.count_invocations == int(count)
            and self.limits.generate_invocations == int(not count)
            and self.scientific.checkpoint_sha256 == self.scientific.checkpoint_ref.sha256
            and self.scientific.context_ref.bytes <= 65536
            and self.consent.consent_evidence_ref.valid_from_utc
            <= self.operator_approval.authorized_at_utc
            and end <= self.consent.consent_evidence_ref.expires_at_utc
            and max(self.inference.body_ref.bytes, self.inference.count_request_ref.bytes) <= 131072
            and self.operator_approval.approved_permit_sha256
            == sha(canonical(self.model_dump(exclude={"operator_approval"})).encode())
        ):
            raise ValueError("PERMIT_BINDING_CONFLICT")
        return self


class CountOnlyPermit(Permit):
    contract_kind: Literal["CountOnlyPermit"]
    allowed_transport: Literal["HOST_ADMITTED_COUNT_TLS_V1"]
    zero_cost_evidence: EvidenceRef
    limits: Limits

    @model_validator(mode="after")
    def check_zero_kind(self):
        if not (
            self.zero_cost_evidence.evidence_kind == "COUNT_ZERO_COST_ATTESTATION"
            and self.zero_cost_evidence.valid_from_utc <= self.operator_approval.authorized_at_utc
            and self.validity.expires_at_utc <= self.zero_cost_evidence.expires_at_utc
        ):
            raise ValueError("COUNT_ZERO_COST_REQUIRED")
        return self


class CountProof(Document):
    slot_key: SHA
    count_permit_ref: ID
    count_permit_sha256: SHA
    count_intent_event_id: Positive
    count_intent_sha256: SHA
    generation_body_ref: RecordRef
    generation_body_sha256: SHA
    count_request_ref: RecordRef
    count_request_sha256: SHA
    mapping_rule: Literal["TLAgents.CountProjection/1.0"]
    service_binding_sha: SHA
    requested_snapshot: ID
    model_basis: Literal["PINNED_REQUEST_NO_MODEL_ECHO"]
    response_object: Literal["response.input_tokens"]
    input_tokens: Tokens
    safe_response_ref: RecordRef
    safe_response_sha256: SHA
    provider_request_id: ID | None
    received_at_utc: UTCText
    proof_expires_utc: UTCText
    validation_profile: Literal["CountProof/1.0"]
    zero_cost_evidence_sha: SHA
    validated_by_host_record_ref: ID

    @classmethod
    def size_limit(cls):
        return 131072


class CountParent(Document):
    count_permit_ref: ID
    count_permit_sha256: SHA
    count_intent_event_id: Positive
    count_proof_ref: ID
    count_proof_sha256: SHA
    count_result_event_id: Positive
    input_tokens: Tokens
    mapping_rule: Literal["TLAgents.CountProjection/1.0"]


class Economic(Document):
    exact_costbound_ref: ID
    exact_costbound_sha256: SHA
    math_domain: Literal["D1"]
    algorithm: Literal["TLAgents.ExactRealCostBound/1.0"]
    tariff_profile_ref: EvidenceRef
    FX_evidence_ref: EvidenceRef
    tax_evidence_ref: EvidenceRef
    fee_evidence_ref: EvidenceRef
    ledger_binding_ref: EvidenceRef
    required_reserved_cents: Annotated[int, Field(ge=1, le=5)]
    operator_request_max_cents: Positive
    operator_execution_max_cents: Positive
    investigation_limit_ref: EvidenceRef
    global_policy_ref: EvidenceRef
    billing_baseline_ref: EvidenceRef


class GenerateOncePermit(Permit):
    contract_kind: Literal["GenerateOncePermit"]
    allowed_transport: Literal["HOST_ADMITTED_GENERATE_TLS_V1"]
    count_parent: CountParent
    limits: GenerateLimits
    economic: Economic


class TariffSegment(Document):
    segment_id: ID
    through_input_tokens: Annotated[int, Field(ge=0, le=2000000)]
    P_in: str
    P_out: str


class RealCostBound(Document):
    contract: Literal["RealCostBound/1.0"]
    algorithm: Literal["TLAgents.ExactRealCostBound/1.0"]
    math_domain: Literal["D1"]
    inputs: dict[str, int | str]
    tariff_segment_id: ID
    units: Literal["USD_PER_MILLION_TOKENS;USD;EUR_PER_USD;EUR;EUR_CENTS"]
    calculation: dict
    economic_evidence: dict[str, EvidenceRef]
    body_sha256: SHA
    count_proof_sha256: SHA
    service_binding_sha256: SHA

    @model_validator(mode="after")
    def check_bound(self):
        if canonical(self.calculation) != canonical(calculate(self.inputs)) or set(
            self.economic_evidence
        ) != set(Economic.model_fields) - {
            "exact_costbound_ref",
            "exact_costbound_sha256",
            "math_domain",
            "algorithm",
            "required_reserved_cents",
            "operator_request_max_cents",
            "operator_execution_max_cents",
        }:
            raise ValueError("COST_BOUND_CONFLICT")
        return self


def check_selected_segment(profile, bound):
    """Closed inclusive upper thresholds. No interpolation or fallback pricing."""
    if type(profile) is not list or not 1 <= len(profile) <= 16:
        raise ValueError("TARIFF_SEGMENTS_REQUIRED")
    previous = -1
    names = set()
    selected = None
    for data in profile:
        segment = TariffSegment.model_validate(data)
        if segment.through_input_tokens <= previous or segment.segment_id in names:
            raise ValueError("AMBIGUOUS_TARIFF_SEGMENT")
        quote = calculate(dict(bound.inputs, P_in=segment.P_in, P_out=segment.P_out))
        if previous < bound.inputs["N_in"] <= segment.through_input_tokens:
            selected = (segment.segment_id, quote["math_inputs_sha256"])
        previous = segment.through_input_tokens
        names.add(segment.segment_id)
    if selected != (bound.tariff_segment_id, bound.calculation["math_inputs_sha256"]):
        raise ValueError("TARIFF_SEGMENT_MISMATCH")
