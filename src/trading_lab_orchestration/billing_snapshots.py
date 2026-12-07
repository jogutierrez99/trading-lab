"""Pre-call OpenAI billing snapshots and conservative itemized differencing."""

import http.client
import json
from datetime import UTC, datetime
from decimal import Decimal
from fractions import Fraction
from pathlib import Path
from uuid import uuid4

from .billing import (
    EvidenceUnavailable,
    _admin_rows,
    _hash,
    _ledger_usage,
    _number,
    _usage,
    admin_evidence,
)
from .real_cost import DECIMAL
from .workspaces import write_json

DAY_SECONDS = 86400
ZERO_CACHE_LINES = {"cached input", "cache writes", "cache writes - 12hr"}
# Legacy billing exports have no decimal schema. These bounds exceed the 28
# fractional places accepted by the offline contract, while preventing an
# otherwise valid 4 MiB export from building multi-million-digit integers.
MAX_BILLING_AMOUNT_CHARS = 80
MAX_BILLING_AMOUNT_DIGITS = 64
MAX_BILLING_AMOUNT_EXPONENT = 64


def attribute_offline_fixture(baseline, posterior, *, model):
    """Attribute one isolated fixture request using the legacy itemized rules.

    This is pure validation of supplied snapshots. It never consults Admin APIs or
    treats response usage as a final charge. The caller authenticates the fixture
    scope and binds the pair to its immutable ledger call.
    """
    from collections import Counter

    def checked(snapshot):
        if type(snapshot) is not dict or set(snapshot) != {"usage", "costs"}:
            raise EvidenceUnavailable("Incomplete fixture billing snapshot")
        usage, costs = snapshot["usage"], snapshot["costs"]
        if (
            type(usage) is not dict
            or set(usage)
            != {
                "requests",
                "input_tokens",
                "output_tokens",
                "cached_input_tokens",
                "cache_write_tokens",
            }
            or any(type(v) is not int or v < 0 for v in usage.values())
        ):
            raise EvidenceUnavailable("Invalid fixture Usage quantities")
        if usage["cached_input_tokens"] or usage["cache_write_tokens"]:
            raise EvidenceUnavailable("Unmapped cache billing category")
        if type(costs) is not list or len(costs) != (2 if usage["requests"] else 0):
            raise EvidenceUnavailable("Incomplete itemized fixture Costs")
        expected = {"input_tokens", "output_tokens"}
        if costs and {row.get("category") for row in costs if type(row) is dict} != expected:
            raise EvidenceUnavailable("Unknown or duplicate fixture Costs category")
        rows = []
        exact = {}
        for row in costs:
            if type(row) is not dict or set(row) != {
                "category",
                "quantity",
                "amount_usd",
                "currency",
            }:
                raise EvidenceUnavailable("Invalid fixture Costs line")
            if row["currency"] != "USD" or type(row["quantity"]) is not int:
                raise EvidenceUnavailable("Incompatible fixture billing currency or quantity")
            if type(row["amount_usd"]) is not str:
                raise EvidenceUnavailable("Invalid fixture monetary representation")
            if len(row["amount_usd"]) > 35 or not DECIMAL.fullmatch(row["amount_usd"]):
                raise EvidenceUnavailable("Invalid fixture monetary representation")
            exact[row["category"].removesuffix("_tokens")] = Fraction(row["amount_usd"])
            rows.append(
                {
                    "line_item": f"{model}, {row['category'].removesuffix('_tokens')}",
                    "quantity_unit": "tokens",
                    "quantity": row["quantity"],
                    "amount_value": row["amount_usd"],
                    "amount_currency": "usd",
                }
            )
        counts = Counter(
            {
                ((model, "default"), "num_model_requests"): usage["requests"],
                ((model, "default"), "input_tokens"): usage["input_tokens"],
                ((model, "default"), "output_tokens"): usage["output_tokens"],
            }
        )
        # _itemized is the existing strict uncached Standard mapping. It rejects
        # missing quantities, extra categories and nonpositive billed quantities.
        return usage, _itemized(rows, counts) if costs else {}, exact

    old_usage, old_costs, old_exact = checked(baseline)
    new_usage, new_costs, new_exact = checked(posterior)
    if (
        new_usage["requests"] - old_usage["requests"] != 1
        or new_usage["input_tokens"] < old_usage["input_tokens"]
        or new_usage["output_tokens"] < old_usage["output_tokens"]
    ):
        raise EvidenceUnavailable("Billing pair does not isolate one request")
    delta = {name: new_usage[name] - old_usage[name] for name in ("input_tokens", "output_tokens")}
    if not all(delta.values()):
        raise EvidenceUnavailable("Missing billed input or output quantities")
    _delta(old_costs, new_costs, model)
    amount = sum(
        (
            new_exact.get(k, Fraction(0)) - old_exact.get(k, Fraction(0))
            for k in ("input", "output")
        ),
        Fraction(0),
    )
    if amount <= 0:
        raise EvidenceUnavailable("No positive attributable billed difference")
    return amount, delta


def _day(timestamp):
    return int(timestamp.timestamp()) // DAY_SECONDS * DAY_SECONDS


def _snapshot(directory, start, organization, project):
    captured_from = datetime.now(UTC)
    raw = {}
    usage, costs, sources = admin_evidence(start, project, organization=organization, archive=raw)
    snapshot = {
        "schema_version": "1.0",
        "started_at_utc": captured_from.isoformat(),
        "captured_at_utc": datetime.now(UTC).isoformat(),
        "scope": {"organization": organization, "project": project, "start": start},
        "sources": sources,
        "responses": raw,
    }
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / (uuid4().hex + ".json")
    write_json(path, snapshot)
    ref = {"path": str(path), "sha256": _hash(path.read_bytes())}
    return snapshot, usage, costs, ref


def capture_baseline(budget, provider, maximum_cents):
    """Capture inside the existing dispatch lock, before reserving or sending."""
    scope = getattr(provider, "billing_scope", None)
    if scope is None:
        return {}
    if budget.available() < maximum_cents:
        raise ValueError("GLOBAL_API_BUDGET_EXHAUSTED")
    start = _day(datetime.now(UTC))
    path = budget.store.path
    directory = path.with_name(path.stem + "-billing-snapshots")
    try:
        snapshot, usage, costs, ref = _snapshot(directory, start, *scope)
        if _day(datetime.fromisoformat(snapshot["captured_at_utc"])) != start:
            raise EvidenceUnavailable("UTC day changed during baseline capture")
        actual = _usage(usage, scope[1])
        peers = [
            row
            for row in budget.inspect()["calls"]
            if row["provider"] == "openai"
            and _day(datetime.fromisoformat(row["created_at_utc"])) == start
        ]
        if actual != _usage(_ledger_usage(peers), None):
            raise EvidenceUnavailable("Billing baseline Usage does not match the settled cohort")
        _itemized(costs, actual)
    except (
        OSError,
        http.client.HTTPException,
        ValueError,
        KeyError,
        TypeError,
        AttributeError,
    ) as exc:
        raise ValueError(
            "Billing baseline unavailable: "
            + (str(exc) if isinstance(exc, EvidenceUnavailable) else type(exc).__name__)
        ) from None
    return {"billing_baseline": ref}


def _itemized(costs, usage):
    """Require the entire scope to be accounted for by uncached Standard tokens."""
    if any(tier != "default" or field == "input_cached_tokens" for (_, tier), field in usage):
        raise EvidenceUnavailable("Snapshot attribution requires uncached Standard usage")
    expected = {
        (model, direction): usage[(model, "default"), direction + "_tokens"]
        for (model, _), field in usage
        if field == "num_model_requests"
        for direction in ("input", "output")
    }
    result = {}
    seen = set()
    for row in costs:
        if row.get("amount_currency") != "usd" or row.get("quantity_unit") != "tokens":
            raise EvidenceUnavailable("Costs must have USD line items with token quantities")
        model, _, direction = (row.get("line_item") or "").rpartition(", ")
        key = (model, direction)
        if key in seen:
            raise EvidenceUnavailable("Duplicate billing line item")
        seen.add(key)
        quantity = _number(row.get("quantity"))
        raw_amount = str(row.get("amount_value"))
        if len(raw_amount) > MAX_BILLING_AMOUNT_CHARS:
            raise EvidenceUnavailable("Billing amount representation exceeds limit")
        amount = _number(raw_amount)
        _bounded_amount_parts(amount)
        if (
            direction in ZERO_CACHE_LINES
            and quantity == amount == 0
            and (model, "input") in expected
        ):
            continue
        if key not in expected or quantity != expected[key] or bool(quantity) != bool(amount):
            raise EvidenceUnavailable(
                "Costs do not match Usage or include another charge",
                "COST_NOT_AVAILABLE"
                if key in expected and quantity < expected[key]
                else "ATTRIBUTION_UNCERTAIN",
            )
        result[key] = quantity, amount
    if any(quantity and key not in result for key, quantity in expected.items()):
        raise EvidenceUnavailable(
            "Costs have not published matching token quantities", "COST_NOT_AVAILABLE"
        )
    return result


def _bounded_amount_parts(amount):
    parts = amount.as_tuple()
    if (
        not amount.is_finite()
        or len(parts.digits) > MAX_BILLING_AMOUNT_DIGITS
        or abs(parts.exponent) > MAX_BILLING_AMOUNT_EXPONENT
    ):
        raise EvidenceUnavailable("Billing amount representation exceeds limit")
    return parts


def _scaled_amount(amount, count):
    """Canonical coefficient/exponent of a bounded product, without rounding."""
    parts = _bounded_amount_parts(amount)
    coefficient = 0
    for digit in parts.digits:
        coefficient = coefficient * 10 + digit
    coefficient *= int(count)
    if coefficient == 0:
        return 0, 0
    exponent = parts.exponent
    while coefficient % 10 == 0:
        coefficient //= 10
        exponent += 1
    return coefficient, exponent


def _delta(prior, current, model):
    amount = Decimal(0)
    for key in prior.keys() | current.keys():
        old_count, old_cost = prior.get(key, (0, Decimal(0)))
        new_count, new_cost = current.get(key, (0, Decimal(0)))
        if key[0] != model and (old_count, old_cost) != (new_count, new_cost):
            raise EvidenceUnavailable("Another model's billed lines changed")
        if (
            new_count < old_count
            or new_cost < old_cost
            or (
                old_count
                and _scaled_amount(old_cost, new_count) != _scaled_amount(new_cost, old_count)
            )
        ):
            raise EvidenceUnavailable("Billing rate or coverage changed between snapshots")
        amount += new_cost - old_cost
    if amount <= 0:
        raise EvidenceUnavailable(
            "No positive attributable billed difference", "COST_NOT_AVAILABLE"
        )
    return amount


def attribute_snapshot(row, start, project, target, others):
    ref = json.loads(row["provenance"]).get("billing_baseline")
    if not ref:
        raise EvidenceUnavailable("Call has no pre-dispatch billing snapshot", "BASELINE_MISSING")
    path = Path(ref["path"])
    raw = path.read_bytes()
    if _hash(raw) != ref["sha256"]:
        raise EvidenceUnavailable("Pre-dispatch billing snapshot hash changed")
    prior = json.loads(raw)
    scope = prior["scope"]
    before = datetime.fromisoformat(prior["started_at_utc"])
    captured = datetime.fromisoformat(prior["captured_at_utc"])
    dispatched = datetime.fromisoformat(row["created_at_utc"])
    if (
        prior["schema_version"] != "1.0"
        or scope["start"] != start
        or scope["project"] != project
        or not _day(before) == _day(captured) == start
        or not before <= captured <= dispatched
    ):
        raise EvidenceUnavailable("Pre-dispatch billing snapshot is out of scope")
    organization = scope["organization"]
    rows = {}
    for label in ("usage", "costs"):
        raw = prior["responses"][label].encode("utf-8")
        if _hash(raw) != prior["sources"][label]["sha256"]:
            raise EvidenceUnavailable("Pre-dispatch billing response hash changed")
        rows[label] = _admin_rows(raw, label, start, project, organization)
    old_usage = _usage(rows["usage"], project)
    if old_usage != _usage(others, None):
        raise EvidenceUnavailable("Pre-dispatch Usage does not match the settled cohort")
    old_costs = _itemized(rows["costs"], old_usage)
    current, usage, costs, current_ref = _snapshot(path.parent, start, organization, project)
    if any(
        current["sources"][k]["query"] != prior["sources"][k]["query"]
        or current["sources"][k]["source"] != prior["sources"][k]["source"]
        for k in rows
    ):
        raise EvidenceUnavailable("Billing filters changed between snapshots")
    actual = _usage(usage, project)
    if actual != _usage([target, *others], None):
        raise EvidenceUnavailable(
            "Usage does not match the sole expected new request",
            "USAGE_INCOMPLETE_OR_DIFFERENT_SCOPE"
            if actual == old_usage
            else "ATTRIBUTION_UNCERTAIN",
        )
    current_costs = _itemized(costs, actual)
    usd = _delta(old_costs, current_costs, target["model"])
    return (
        usd,
        sum((amount for _, amount in old_costs.values()), Decimal(0)),
        {
            **current["sources"],
            "snapshot": current_ref,
            "scope": scope,
        },
        {**prior["sources"], "snapshot": ref, "scope": scope},
    )
