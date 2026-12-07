"""Disposable, offline reconciliation of the one RESEARCH slot and ledger call."""

import sqlite3
from decimal import Decimal, localcontext
from fractions import Fraction
from multiprocessing import get_context

import pytest
from pydantic import SecretStr

from tests.coordinator import test_research_biphasic
from tests.coordinator.test_real_admission import Fixture, wire
from tests.coordinator.test_research_biphasic import approval, count, finance, reopen
from trading_lab_agents.openai_researcher import OfflineResponsesTransport
from trading_lab_catalog.verification import parse, sha
from trading_lab_orchestration.agent_coordinator import AgentCoordinator
from trading_lab_orchestration.agent_store import SimulationWorkspace
from trading_lab_orchestration.billing import EvidenceUnavailable
from trading_lab_orchestration.billing_snapshots import (
    _delta,
    _itemized,
    _scaled_amount,
    attribute_offline_fixture,
)


@pytest.fixture(name="circuit")
def billing_circuit(setup, tmp_path):
    return test_research_biphasic.circuit.__wrapped__(setup, tmp_path)


def generation(case, transport=None):
    outcome = count(case)
    permit, bound = approval(case, outcome)
    case.host.approve(permit, actor="operator", bound=bound)
    fake = transport or OfflineResponsesTransport()
    result = case.controller.generate_research_offline(case.req, "generate", bound, fake)
    with case.work.ledger.connection() as conn:
        call = conn.execute("SELECT call_id FROM api_calls").fetchone()[0]
    return result, fake, bound, call


def ro_rows(case, table):
    path = case.work.queue.path if table.startswith("agent_") else case.work.ledger.path
    with sqlite3.connect(path.as_uri() + "?mode=ro", uri=True) as conn:
        conn.execute("PRAGMA query_only=ON")
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
        return conn.execute(f"SELECT * FROM {table}").fetchall()


def billing_pair(prior_count, posterior_count, prior_cost, posterior_cost):
    def snapshot(requests, count, input_cost, output_cost):
        return {
            "usage": {
                "requests": requests,
                "input_tokens": count,
                "output_tokens": requests,
                "cached_input_tokens": 0,
                "cache_write_tokens": 0,
            },
            "costs": [
                {
                    "category": "input_tokens",
                    "quantity": count,
                    "amount_usd": input_cost,
                    "currency": "USD",
                },
                {
                    "category": "output_tokens",
                    "quantity": requests,
                    "amount_usd": output_cost,
                    "currency": "USD",
                },
            ],
        }

    return (
        snapshot(1, prior_count, prior_cost, "0.000001"),
        snapshot(2, posterior_count, posterior_cost, "0.000002"),
    )


def circuit_with_prior_billing(setup, tmp_path, monkeypatch):
    original = Fixture.evidence

    def evidence(self, key, value):
        if key == "billing_baseline_ref":
            snapshot = value["billing_baseline"]["snapshot"]
            snapshot["usage"].update(requests=1, input_tokens=100, output_tokens=200)
            snapshot["costs"] = [
                dict(category="input_tokens", quantity=100, amount_usd="0.049", currency="USD"),
                dict(category="output_tokens", quantity=200, amount_usd="0.000001", currency="USD"),
            ]
        return original(self, key, value)

    monkeypatch.setattr(Fixture, "evidence", evidence)
    return test_research_biphasic.circuit.__wrapped__(setup, tmp_path)


@pytest.mark.parametrize("precision", [1, 2, 9, 28, 50])
@pytest.mark.parametrize(
    "old_count,new_count,old_cost,new_cost",
    [
        (1000000, 2000000, "1." + "0" * 28, "2." + "0" * 27 + "1"),
        (100, 200, "0.049", "0.0985"),
    ],
    ids=["b2_default_precision", "b2_five_cent_boundary"],
)
def test_b2_rate_mismatch_rejected_independent_of_decimal_context(
    precision, old_count, new_count, old_cost, new_cost
):
    assert Fraction(old_cost) * new_count != Fraction(new_cost) * old_count
    before, after = billing_pair(old_count, new_count, old_cost, new_cost)
    with localcontext() as context:
        context.prec = precision
        with pytest.raises(EvidenceUnavailable, match="rate or coverage"):
            attribute_offline_fixture(before, after, model="gpt-5.4-mini-2026-03-17")


def test_b2_legacy_snapshot_delta_rejects_repricing_exactly():
    old = {("model", "input"): (Decimal(100), Decimal("0.049"))}
    new = {("model", "input"): (Decimal(200), Decimal("0.0985"))}
    with localcontext() as context:
        context.prec = 1
        with pytest.raises(EvidenceUnavailable, match="rate or coverage"):
            _delta(old, new, "model")
    assert _delta(old, {("model", "input"): (Decimal(200), Decimal("0.098"))}, "model") == Decimal(
        "0.049"
    )


def legacy_amount(amount):
    usage = {
        (("model", "default"), "num_model_requests"): 1,
        (("model", "default"), "input_tokens"): 1,
        (("model", "default"), "output_tokens"): 1,
    }
    rows = [
        {
            "line_item": f"model, {direction}",
            "quantity_unit": "tokens",
            "quantity": 1,
            "amount_value": amount if direction == "input" else "0.01",
            "amount_currency": "usd",
        }
        for direction in ("input", "output")
    ]
    return _itemized(rows, usage)


@pytest.mark.parametrize("digits", [50_000, 100_000, 200_000])
def test_b2r_legacy_long_decimal_rejected_before_integer_construction(digits):
    amount = "0." + "1" * digits
    with pytest.raises(EvidenceUnavailable, match="representation exceeds limit"):
        legacy_amount(amount)
    with pytest.raises(EvidenceUnavailable, match="representation exceeds limit"):
        _scaled_amount(Decimal(amount), 2)


def test_b2r_legacy_decimal_digit_and_text_boundaries():
    within = "0." + "1" * 64
    assert legacy_amount(within)[("model", "input")][1] == Decimal(within)
    with pytest.raises(EvidenceUnavailable, match="representation exceeds limit"):
        legacy_amount("0." + "1" * 65)
    with pytest.raises(EvidenceUnavailable, match="representation exceeds limit"):
        legacy_amount("0." + "0" * 79)


def test_b2r_legacy_compact_exponent_boundaries():
    assert _scaled_amount(Decimal("1E-64"), 2) == (2, -64)
    for amount in (Decimal("1E-65"), Decimal("1E-999999"), Decimal("1E+65")):
        with pytest.raises(EvidenceUnavailable, match="representation exceeds limit"):
            _scaled_amount(amount, 2)
    with pytest.raises(EvidenceUnavailable, match="representation exceeds limit"):
        legacy_amount("1E-65")


def test_b2_nonempty_baseline_proportional_bill_settles_and_recovers(setup, tmp_path, monkeypatch):
    case = circuit_with_prior_billing(setup, tmp_path, monkeypatch)
    result, fake, bound, call = generation(case)
    assert result["status"] == "COMPLETE"
    invoice = parse(case.invoice(call))
    invoice["posterior"]["usage"].update(requests=2, input_tokens=200, output_tokens=400)
    invoice["posterior"]["costs"] = [
        dict(category="input_tokens", quantity=200, amount_usd="0.098", currency="USD"),
        dict(category="output_tokens", quantity=400, amount_usd="0.000002", currency="USD"),
    ]
    assert Fraction("0.049") * 200 == Fraction("0.098") * 100
    raw = wire(invoice)

    def interrupt(point):
        if point == "BILLING_AFTER_LEDGER_COMMIT":
            raise KeyboardInterrupt

    with localcontext() as context:
        context.prec = 1
        with pytest.raises(KeyboardInterrupt):
            case.controller.reconcile_research_offline(
                case.req, raw, sha(raw), checkpoint=interrupt
            )
    assert finance(case) == [("SETTLED", 5, 5)]
    with case.work.queue.connection() as conn:
        assert (
            conn.execute(
                "SELECT count(*) FROM agent_events WHERE event_kind='BILLING_SETTLED'"
            ).fetchone()[0]
            == 0
        )
    reopened = reopen(case)
    settled = reopened.reconcile_research_offline(case.req, raw, sha(raw))
    assert settled["status"] == "SETTLED" and settled["receipt"]["actual_cents"] == 5
    assert finance(case) == [("SETTLED", 5, 5)]
    assert reopened.reconcile_research_offline(case.req, raw, sha(raw)) == settled
    assert reopened.generate_research_offline(case.req, "generate", bound, fake) == result
    assert fake.calls == 1 and len(ro_rows(case, "api_calls")) == 1
    assert len(ro_rows(case, "agent_operations")) == 1


def test_b2_nonempty_baseline_rate_change_keeps_unknown(setup, tmp_path, monkeypatch):
    case = circuit_with_prior_billing(setup, tmp_path, monkeypatch)
    result, fake, bound, call = generation(case)
    assert result["status"] == "COMPLETE"
    invoice = parse(case.invoice(call))
    invoice["posterior"]["usage"].update(requests=2, input_tokens=200, output_tokens=400)
    invoice["posterior"]["costs"] = [
        dict(category="input_tokens", quantity=200, amount_usd="0.0985", currency="USD"),
        dict(category="output_tokens", quantity=400, amount_usd="0.000002", currency="USD"),
    ]
    assert Fraction("0.049") * 200 != Fraction("0.0985") * 100
    raw = wire(invoice)
    with localcontext() as context:
        context.prec = 1
        blocked = case.controller.reconcile_research_offline(case.req, raw, sha(raw))
    assert blocked["status"] == "WAITING_BILLING"
    assert finance(case) == [("UNKNOWN", 5, None)]
    with case.work.queue.connection() as conn:
        kinds = [row[0] for row in conn.execute("SELECT event_kind FROM agent_events")]
        assert kinds.count("COUNT_INTENT") == kinds.count("GENERATE_INTENT") == 1
        assert "BILLING_SETTLED" not in kinds
        assert (
            conn.execute(
                "SELECT count(*) FROM agent_permissions WHERE mode='OPENAI_REAL_ONCE'"
            ).fetchone()[0]
            == 2
        )
    assert len(ro_rows(case, "api_calls")) == 1
    reopened = reopen(case)
    assert reopened.reconcile_research_offline(case.req, raw, sha(raw)) == blocked
    assert reopened.generate_research_offline(case.req, "generate", bound, fake) == result
    assert fake.calls == 1 and finance(case) == [("UNKNOWN", 5, None)]


def test_complete_science_then_independent_settlement_and_replay(circuit):
    result, fake, bound, call = generation(circuit)
    assert result["status"] == "COMPLETE"
    assert finance(circuit) == [("UNKNOWN", 5, None)]
    invoice = circuit.invoice(call, cents=3)
    settled = circuit.controller.reconcile_research_offline(circuit.req, invoice, sha(invoice))
    assert settled["status"] == "SETTLED"
    assert settled["receipt"]["actual_cents"] == 3
    assert settled["receipt"]["reserved_cents"] == 5
    assert finance(circuit) == [("SETTLED", 5, 3)]
    assert (
        circuit.controller.reconcile_research_offline(circuit.req, invoice, sha(invoice)) == settled
    )
    reopened = reopen(circuit)
    assert reopened.generate_research_offline(circuit.req, "generate", bound, fake) == result
    assert reopened.reconcile_research_offline(circuit.req, invoice, sha(invoice)) == settled
    assert fake.calls == 1
    assert len(ro_rows(circuit, "agent_operations")) == 1
    assert sum(row[5] == "OPENAI_REAL_ONCE" for row in ro_rows(circuit, "agent_permissions")) == 2
    assert len(ro_rows(circuit, "api_calls")) == 1
    with circuit.work.queue.connection() as conn:
        kinds = [
            r[0]
            for r in conn.execute(
                "SELECT event_kind FROM agent_events WHERE event_kind IS NOT NULL"
            )
        ]
    assert kinds.count("COUNT_INTENT") == kinds.count("GENERATE_INTENT") == 1
    assert kinds.count("BILLING_SETTLED") == 1
    with pytest.raises(ValueError, match="REVIEW_ONLY"):
        reopened.close(circuit.req)


@pytest.mark.parametrize(
    "change,expected",
    [
        ("missing_costs", "WAITING_BILLING"),
        ("wrong_quantity", "WAITING_BILLING"),
        ("usage_mismatch", "WAITING_BILLING"),
        ("competitor", "WAITING_BILLING"),
        ("unknown_category", "INVALID_ADMISSION_DOCUMENT"),
        ("cache", "WAITING_BILLING"),
        ("currency", "INVALID_ADMISSION_DOCUMENT"),
        ("wrong_project", "BILLING_BINDING_MISMATCH"),
        ("wrong_model", "BILLING_BINDING_MISMATCH"),
        ("wrong_service", "BILLING_BINDING_MISMATCH"),
        ("wrong_call", "BILLING_BINDING_MISMATCH"),
        ("wrong_baseline", "BILLING_BINDING_MISMATCH"),
    ],
)
def test_incomplete_or_foreign_billing_keeps_unknown(circuit, change, expected):
    _, fake, _, call = generation(circuit)
    data = parse(circuit.invoice(call))
    post = data["posterior"]
    if change == "missing_costs":
        post["costs"] = []
    elif change == "wrong_quantity":
        post["costs"][0]["quantity"] = 101
    elif change == "usage_mismatch":
        post["usage"]["input_tokens"] = 101
        post["costs"][0]["quantity"] = 101
    elif change == "competitor":
        post["usage"]["requests"] = 2
    elif change == "unknown_category":
        post["costs"][0]["category"] = "tool_calls"
    elif change == "cache":
        post["usage"]["cached_input_tokens"] = 1
    elif change == "currency":
        post["costs"][0]["currency"] = "EUR"
    elif change == "wrong_project":
        data["scope"]["project_id"] = "another_project"
    elif change == "wrong_model":
        data["scope"]["model_snapshot"] = "other_snapshot"
    elif change == "wrong_service":
        data["scope"]["service_account_id"] = "other_service"
    elif change == "wrong_call":
        data["call_id"] = "call_elsewhere"
    elif change == "wrong_baseline":
        data["baseline_sha"] = "a" * 64
    raw = wire(data)
    if expected == "WAITING_BILLING":
        assert (
            circuit.controller.reconcile_research_offline(circuit.req, raw, sha(raw))["status"]
            == expected
        )
    else:
        with pytest.raises(ValueError, match=expected):
            circuit.controller.reconcile_research_offline(circuit.req, raw, sha(raw))
    assert finance(circuit) == [("UNKNOWN", 5, None)]
    assert fake.calls == 1
    assert not ro_rows(circuit, "admission_incidents")


def test_overrun_commits_six_and_blocks_new_ledger_writers(circuit, monkeypatch):
    from trading_lab_orchestration.audit_model import Budget

    result, fake, bound, call = generation(circuit)
    invoice = circuit.invoice(call, cents=6)
    outcome = circuit.controller.reconcile_research_offline(circuit.req, invoice, sha(invoice))
    assert outcome["status"] == "REAL_COST_BOUND_EXCEEDED"
    assert finance(circuit) == [("SETTLED", 5, 6)]
    with pytest.raises(sqlite3.IntegrityError, match="REAL_COST_BOUND_EXCEEDED"):
        Budget(circuit.work.ledger).reserve("other", "other-purpose", 1)
    monkeypatch.setattr(Budget, "month", staticmethod(lambda: "2099-12"))
    Budget(circuit.work.ledger).open_month(0, "future fixture month")
    with pytest.raises(sqlite3.IntegrityError, match="REAL_COST_BOUND_EXCEEDED"):
        Budget(circuit.work.ledger).reserve("other", "another-month", 1)
    restored = reopen(circuit)
    assert restored.generate_research_offline(circuit.req, "generate", bound, fake) == result
    assert restored.reconcile_research_offline(circuit.req, invoice, sha(invoice)) == outcome
    assert fake.calls == 1


def test_interrupted_receipt_recovers_without_second_charge(circuit):
    result, fake, bound, call = generation(circuit)
    invoice = circuit.invoice(call)

    def interrupt(point):
        if point == "BILLING_AFTER_LEDGER_COMMIT":
            raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        circuit.controller.reconcile_research_offline(
            circuit.req, invoice, sha(invoice), checkpoint=interrupt
        )
    assert finance(circuit) == [("SETTLED", 5, 3)]
    with circuit.work.queue.connection() as conn:
        assert (
            conn.execute(
                "SELECT count(*) FROM agent_events WHERE event_kind='BILLING_SETTLED'"
            ).fetchone()[0]
            == 0
        )
    reopened = reopen(circuit)
    outcome = reopened.reconcile_research_offline(circuit.req, invoice, sha(invoice))
    assert outcome["status"] == "SETTLED" and outcome["receipt"]["actual_cents"] == 3
    assert reopened.generate_research_offline(circuit.req, "generate", bound, fake) == result
    assert fake.calls == 1 and len(ro_rows(circuit, "api_calls")) == 1


def test_late_changed_evidence_is_durable_incident(circuit):
    _, _, _, call = generation(circuit)
    first = circuit.invoice(call, cents=3)
    assert (
        circuit.controller.reconcile_research_offline(circuit.req, first, sha(first))["status"]
        == "SETTLED"
    )
    changed = circuit.invoice(call, cents=4)
    assert (
        circuit.controller.reconcile_research_offline(circuit.req, changed, sha(changed))["status"]
        == "BILLING_ADJUSTMENT_INCIDENT"
    )
    assert finance(circuit) == [("SETTLED", 5, 3)]
    assert len(ro_rows(circuit, "admission_incidents")) == 1
    with pytest.raises(sqlite3.IntegrityError, match="REAL_COST_BOUND_EXCEEDED"):
        from trading_lab_orchestration.audit_model import Budget

        Budget(circuit.work.ledger).reserve("other", "after-adjustment", 1)


def test_billed_delta_uses_exact_cents_near_boundary(circuit):
    _, _, _, call = generation(circuit)
    invoice = parse(circuit.invoice(call))
    invoice["posterior"]["costs"][0]["amount_usd"] = "0.005"
    invoice["posterior"]["costs"][1]["amount_usd"] = "0.0050000000000000000000000001"
    raw = wire(invoice)
    outcome = circuit.controller.reconcile_research_offline(circuit.req, raw, sha(raw))
    assert outcome["status"] == "SETTLED"
    assert outcome["receipt"]["actual_cents"] == 2
    assert finance(circuit) == [("SETTLED", 5, 2)]


def test_known_credential_in_decoded_invoice_never_persists(circuit):
    _, fake, _, call = generation(circuit)
    canary = "b1c_private_fixture_canary"
    data = parse(circuit.invoice(call))
    data["source"] = canary
    raw = wire(data).replace(canary.encode(), rb"\u00621c_private_fixture_canary")
    assert canary.encode() not in raw
    with pytest.raises(ValueError, match="PRIVATE_ADMISSION_VALUE") as error:
        circuit.controller.reconcile_research_offline(
            circuit.req, raw, sha(raw), known_credentials=(SecretStr(canary),)
        )
    assert canary not in str(error.value)
    assert finance(circuit) == [("UNKNOWN", 5, None)] and fake.calls == 1
    for path in (circuit.work.queue.path, circuit.work.ledger.path):
        with sqlite3.connect(path.as_uri() + "?mode=ro", uri=True) as conn:
            conn.execute("PRAGMA query_only=ON")
            dump = "\n".join(conn.iterdump())
            assert canary not in dump and raw.hex() not in dump


@pytest.mark.parametrize(
    "transport,scientific",
    [
        (OfflineResponsesTransport(scenario="timeout"), "UNKNOWN"),
        (OfflineResponsesTransport(response=b"{}"), "BLOCKED"),
    ],
)
def test_science_and_final_charge_are_independent(circuit, transport, scientific):
    result, fake, bound, call = generation(circuit, transport)
    assert result["status"] == scientific
    assert finance(circuit) == [("UNKNOWN", 5, None)]
    invoice = circuit.invoice(call, cents=3)
    assert (
        circuit.controller.reconcile_research_offline(circuit.req, invoice, sha(invoice))["status"]
        == "SETTLED"
    )
    assert finance(circuit) == [("SETTLED", 5, 3)]
    assert reopen(circuit).generate_research_offline(circuit.req, "generate", bound, fake) == result
    assert fake.calls == 1


def test_orphan_reservation_recovers_exact_binding_without_dispatch(circuit):
    outcome = count(circuit)
    permit, bound = approval(circuit, outcome)
    circuit.host.approve(permit, actor="operator", bound=bound)

    def interrupt(point):
        if point == "GENERATE_AFTER_LEDGER_RESERVATION":
            raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        circuit.host.reserve("generate", bound, checkpoint=interrupt)
    assert finance(circuit) == [("RESERVED", 5, None)]
    with circuit.work.queue.connection() as conn:
        assert (
            conn.execute(
                "SELECT count(*) FROM agent_events WHERE event_kind='GENERATE_INTENT'"
            ).fetchone()[0]
            == 0
        )
    restored = reopen(circuit)
    linked = restored.recover_research_reservation_offline(circuit.req)
    assert linked["status"] == "RESERVATION_LINKED_NO_DISPATCH"
    assert restored.recover_research_reservation_offline(circuit.req) == linked
    fake = OfflineResponsesTransport()
    assert (
        restored.generate_research_offline(circuit.req, "generate", bound, fake)["status"]
        == "RECONCILIATION_REQUIRED"
    )
    assert fake.calls == 0 and finance(circuit) == [("RESERVED", 5, None)]
    assert len(ro_rows(circuit, "api_calls")) == 1


def test_plan_without_ledger_does_not_invent_reservation(circuit, monkeypatch):
    from trading_lab_orchestration import admission_phases

    outcome = count(circuit)
    permit, bound = approval(circuit, outcome)
    circuit.host.approve(permit, actor="operator", bound=bound)

    def interrupt(*args):
        raise KeyboardInterrupt

    monkeypatch.setattr(admission_phases, "reserve_offline", interrupt)
    with pytest.raises(KeyboardInterrupt):
        circuit.host.reserve("generate", bound)
    assert finance(circuit) == []
    with pytest.raises(ValueError, match="UNRESOLVED_RESERVATION"):
        reopen(circuit).recover_research_reservation_offline(circuit.req)
    assert finance(circuit) == []


def compete_billing(root, catalogue, request_id, raw, barrier, writer):
    controller = AgentCoordinator(SimulationWorkspace(root, admission_copy=True), catalogue)
    barrier.wait(timeout=45)
    try:
        outcome = controller.reconcile_research_offline(request_id, raw, sha(raw))
        writer.send(outcome["status"])
    except Exception as exc:
        writer.send(f"{type(exc).__name__}: {exc}")


def test_concurrent_reconciliation_one_settlement(circuit):
    _, fake, _, call = generation(circuit)
    invoice = circuit.invoice(call)
    ctx = get_context("spawn")
    barrier = ctx.Barrier(2)
    workers = []
    for _ in range(2):
        reader, writer = ctx.Pipe(duplex=False)
        process = ctx.Process(
            target=compete_billing,
            args=(
                circuit.work.root,
                circuit.controller.catalogue,
                circuit.req,
                invoice,
                barrier,
                writer,
            ),
        )
        process.start()
        writer.close()
        workers.append((process, reader))
    results = []
    try:
        for process, reader in workers:
            assert reader.poll(90)
            results.append(reader.recv())
            process.join(20)
            assert process.exitcode == 0
    finally:
        for process, reader in workers:
            reader.close()
            if process.is_alive():
                process.terminate()
                process.join(20)
    assert results.count("SETTLED") >= 1
    assert all(
        value == "SETTLED"
        or value == "ValueError: Another implementation coordinator owns the OS lock"
        for value in results
    )
    assert (
        reopen(circuit).reconcile_research_offline(circuit.req, invoice, sha(invoice))["status"]
        == "SETTLED"
    )
    assert finance(circuit) == [("SETTLED", 5, 3)]
    assert len(ro_rows(circuit, "api_calls")) == 1
    with circuit.work.queue.connection() as conn:
        assert (
            conn.execute(
                "SELECT count(*) FROM agent_events WHERE event_kind='BILLING_SETTLED'"
            ).fetchone()[0]
            == 1
        )
    assert fake.calls == 1
