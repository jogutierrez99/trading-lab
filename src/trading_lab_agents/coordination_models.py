"""Host-produced coordination data, never model-issued permissions."""

from typing import Literal

from pydantic import Field, field_validator

from .models import ID, SHA, Contract, IDs, Text, Texts, UTCText


class CoordinationDecision(Contract):
    schema_version: Literal["1.0"] = "1.0"
    contract_kind: Literal["CoordinationDecision"] = "CoordinationDecision"
    decision_id: ID
    request_id: ID
    actor: Literal["coordinator_python"] = "coordinator_python"
    decision: Literal["WAIT_FOR_OPERATOR", "PREPARE_HANDOFF", "BLOCK", "RECONCILE", "CLOSE"]
    stage: Literal[
        "RESEARCH", "DESIGN", "IMPLEMENTATION", "BACKTEST", "AUDIT", "BILLING", "NOTICE", "CLOSED"
    ]
    resource_state: Text | None
    reason_codes: Texts = Field(min_length=1)
    evidence_reference_ids: IDs
    authorization_reference_id: ID | None
    next_action: Literal["NONE", "REVIEW", "READ_EXISTING", "PREPARE_REVIEW"]
    created_at_utc: UTCText
    notes: Text | None = None


class SyntheticQuote(Contract):
    """Disposable policy-test bound, not a current OpenAI price profile."""

    mode: Literal["SYNTHETIC_ONLY"] = "SYNTHETIC_ONLY"
    maximum_cents: int = Field(ge=1, le=5)
    expires_utc: UTCText

    @field_validator("maximum_cents", mode="before")
    @classmethod
    def integer_bound(cls, value):
        if type(value) is not int:
            raise ValueError("Exact integer cents required")
        return value


class SyntheticExecutionReference(Contract):
    """Host reference to an existing sealed fixture, never a runner command."""

    mode: Literal["SYNTHETIC_SEALED_EXECUTION"]
    manifest_sha256: SHA
    implementation_operation: int = Field(ge=1, le=3)
    execution_id: ID
    execution_receipt_sha256: SHA


class HistoricalExecutionReference(Contract):
    """Host reference to a completed authorized historical run."""

    mode: Literal["HISTORICAL_SEALED_EXECUTION"]
    manifest_sha256: SHA
    implementation_operation: Literal[1]
    execution_id: ID
    execution_receipt_sha256: SHA
