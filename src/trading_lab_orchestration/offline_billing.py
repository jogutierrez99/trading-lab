"""Closed, synthetic billing pair for the disposable real-admission exercise.

No source in this module authenticates OpenAI billing or can access a network.
"""

from fractions import Fraction
from typing import Annotated, Literal

from pydantic import Field

from .billing import EvidenceUnavailable
from .billing_snapshots import attribute_offline_fixture
from .real_cost import DECIMAL
from .real_permits import ID, SHA, Document, UTCText


class FixtureScope(Document):
    workspace_binding: SHA
    organization_id: ID
    project_id: ID
    service_account_id: ID
    model_snapshot: ID
    service_tier: Literal["default"]
    exclusive_project: Literal[True]


class FixtureUsage(Document):
    requests: Annotated[int, Field(ge=0, le=1000000)]
    input_tokens: Annotated[int, Field(ge=0, le=2000000)]
    output_tokens: Annotated[int, Field(ge=0, le=2000000)]
    cached_input_tokens: Annotated[int, Field(ge=0, le=2000000)]
    cache_write_tokens: Annotated[int, Field(ge=0, le=2000000)]


class FixtureCostLine(Document):
    category: Literal["input_tokens", "output_tokens"]
    quantity: Annotated[int, Field(ge=0, le=2000000)]
    amount_usd: str
    currency: Literal["USD"]


class FixtureSnapshot(Document):
    captured_at_utc: UTCText
    usage: FixtureUsage
    costs: Annotated[list[FixtureCostLine], Field(max_length=2)]


class FixtureBaseline(Document):
    contract: Literal["TLAgents.OfflineBillingBaseline/1.0"]
    scope: FixtureScope
    snapshot: FixtureSnapshot


class FixtureInvoice(Document):
    contract: Literal["TLAgents.OfflineBillingPair/1.0"]
    kind: Literal["OFFLINE_BILLING_EVIDENCE"]
    source: Literal["OFFLINE_FIXTURE_NOT_PROVIDER_BILLING"]
    call_id: ID
    scope: FixtureScope
    permit_sha: SHA
    count_proof_sha: SHA
    bound_sha: SHA
    baseline_sha: SHA
    posterior: FixtureSnapshot
    fx_eur_per_usd: str
    tax_multiplier: str
    fee_eur: str


def decimal_ratio(value, *, maximum):
    if type(value) is not str or len(value) > 35 or not DECIMAL.fullmatch(value):
        raise EvidenceUnavailable("Invalid fixture billing decimal")
    ratio = Fraction(value)
    if not 0 <= ratio <= maximum:
        raise EvidenceUnavailable("Fixture billing factor outside accredited bound")
    return ratio


def attribute_fixture(invoice, baseline, bound, receipt_usage):
    """Return the billed charge in cents; all comparisons are exact rational math."""
    before = baseline.snapshot
    after = invoice.posterior
    if before.captured_at_utc > after.captured_at_utc:
        raise EvidenceUnavailable("Fixture billing window reversed")
    for line in (*before.costs, *after.costs):
        decimal_ratio(line.amount_usd, maximum=100000)
    try:
        usd, delta = attribute_offline_fixture(
            before.model_dump(mode="json", exclude={"captured_at_utc"}),
            after.model_dump(mode="json", exclude={"captured_at_utc"}),
            model=invoice.scope.model_snapshot,
        )
    except (ValueError, KeyError, TypeError) as exc:
        raise EvidenceUnavailable("Fixture Usage/Costs cannot be attributed") from exc
    if receipt_usage is not None and (
        receipt_usage.get("scope") != "OFFLINE_FIXTURE_NOT_REAL_BILLING"
        or delta != {k: receipt_usage.get(k) for k in delta}
    ):
        raise EvidenceUnavailable("Fixture billing contradicts response Usage")
    inputs = bound.inputs
    fx = decimal_ratio(invoice.fx_eur_per_usd, maximum=Fraction(inputs["F_max"]))
    tax = decimal_ratio(invoice.tax_multiplier, maximum=Fraction(inputs["T_max"]))
    fee = decimal_ratio(invoice.fee_eur, maximum=Fraction(inputs["E_fee"]))
    if fx == 0 or tax < 1:
        raise EvidenceUnavailable("Invalid fixture conversion")
    eur_cents = 100 * (Fraction(usd) * fx * tax + fee)
    cents = (eur_cents.numerator + eur_cents.denominator - 1) // eur_cents.denominator
    if not 0 < cents < 2**63:
        raise EvidenceUnavailable("Fixture charge outside ledger range")
    return cents, delta, str(usd)
