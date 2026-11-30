"""M03: real disposable factories restore capabilities on every lifetime path."""

import os
import sys
from contextlib import contextmanager
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.coordinator import conftest as coordination
from tests.evidence_projection import conftest as projection
from trading_lab_agents.validator_provider import FakeValidatorProvider
from trading_lab_catalog.verification import parse, sha
from trading_lab_orchestration.agent_coordinator import binding
from trading_lab_orchestration.agent_evidence_projection import projection_request
from trading_lab_orchestration.contracts import canonical


class SetupRejected(RuntimeError):
    pass


class ConsumerRejected(RuntimeError):
    pass


def baseline():
    factory = coordination.design_capabilities
    payload = deepcopy(factory.__wrapped__().payload())
    return factory, payload, list(sys.path), os.getcwd()


def restored(before):
    factory, payload, path, cwd = before
    actual = coordination.design_capabilities.__wrapped__().payload()
    assert coordination.design_capabilities is factory
    assert actual == payload and actual["dataset"]["sha256"] == payload["dataset"]["sha256"]
    assert sys.path == path and os.getcwd() == cwd


def observe_bridge(monkeypatch, *, reject=False):
    original = projection.bridge.__wrapped__
    managers, data = [], []

    @contextmanager
    def tracked(*args, **kwargs):
        manager = contextmanager(original)(*args, **kwargs)
        managers.append(manager)
        with manager as value:
            data.append(value)
            if reject:
                raise SetupRejected("M03 bridge rejected before its first outward yield")
            yield value

    monkeypatch.setattr(projection, "bridge", SimpleNamespace(__wrapped__=tracked.__wrapped__))
    return managers, data


def closed(managers):
    assert managers and all(manager.gen.gi_frame is None for manager in managers)


@pytest.mark.parametrize(
    "point", ["bridge", "implementation", "execution", "primary", "primary_interrupt"]
)
def test_m03_setup_rejection_restores_real_capabilities(
    tmp_path_factory, monkeypatch, point, record_property
):
    before = baseline()
    managers, captured = observe_bridge(monkeypatch, reject=point == "bridge")
    if point != "bridge":
        name = {"implementation": "implemented", "execution": "executed"}.get(point, "primary")
        original = getattr(projection, name)

        def reject(*args, **kwargs):
            # Earlier stages use real host gates. Never forge a successful source.
            if name != "primary":
                original.__wrapped__(*args, **kwargs)
            if point == "primary_interrupt":
                raise KeyboardInterrupt("M03 controlled interruption before primary")
            raise SetupRejected("M03 controlled rejection during " + point)

        monkeypatch.setattr(
            projection, name, reject if name == "primary" else SimpleNamespace(__wrapped__=reject)
        )
    expected = KeyboardInterrupt if point == "primary_interrupt" else SetupRejected
    with pytest.raises(expected, match="M03"):
        with projection.coherent_case(tmp_path_factory):
            raise AssertionError("Rejected setup yielded a coherent source")
    closed(managers)
    restored(before)
    assert captured[0]["cap"].payload()["dataset"]["sha256"] != before[1]["dataset"]["sha256"]
    record_property("original_dataset_sha256", before[1]["dataset"]["sha256"])
    record_property(
        "restored_dataset_sha256",
        coordination.design_capabilities.__wrapped__().payload()["dataset"]["sha256"],
    )


@pytest.mark.parametrize("exit_mode", ["context", "consumer_error", "exhaust", "close", "throw"])
def test_m03_all_consumer_exit_paths_close_owned_generators(
    tmp_path_factory, monkeypatch, exit_mode
):
    before = baseline()
    managers, _ = observe_bridge(monkeypatch)
    if exit_mode in {"context", "consumer_error"}:
        if exit_mode == "consumer_error":
            with pytest.raises(ConsumerRejected, match="consumer"):
                with projection.coherent_case(tmp_path_factory):
                    raise ConsumerRejected("consumer failure after yield")
        else:
            with projection.coherent_case(tmp_path_factory) as d:
                assert d["primary_result"]["result"]["status"] == "COMPLETE"
    else:
        gen = projection.coherent.__wrapped__(tmp_path_factory)
        try:
            d = next(gen)
            assert d["primary_result"]["result"]["status"] == "COMPLETE"
            if exit_mode == "exhaust":
                with pytest.raises(StopIteration):
                    next(gen)
                with pytest.raises(StopIteration):
                    next(gen)
            elif exit_mode == "throw":
                with pytest.raises(ConsumerRejected, match="abandoned"):
                    gen.throw(ConsumerRejected("abandoned consumer"))
            else:
                gen.close()
                gen.close()  # Repeated close is not another stage invocation.
        finally:
            gen.close()
        assert gen.gi_frame is None
    closed(managers)
    restored(before)


def test_m03_unstarted_generator_close_does_not_install_patches(tmp_path_factory, monkeypatch):
    before = baseline()
    managers, _ = observe_bridge(monkeypatch)
    gen = projection.coherent.__wrapped__(tmp_path_factory)
    gen.close()
    assert gen.gi_frame is None and managers == []
    restored(before)


def test_m03_legacy_entry_initialization_failure_is_already_clean(tmp_path_factory, monkeypatch):
    before = baseline()
    managers, _ = observe_bridge(monkeypatch, reject=True)
    gen = projection.coherent.__wrapped__(tmp_path_factory)
    with pytest.raises(SetupRejected):
        next(gen)
    assert gen.gi_frame is None
    gen.close()
    closed(managers)
    restored(before)


@pytest.mark.parametrize("order", [("reject", "valid"), ("valid", "reject")])
def test_m03_consecutive_factories_do_not_share_implicit_inputs(
    tmp_path_factory, monkeypatch, order
):
    before = baseline()
    original_primary = projection.primary
    roots, permits = [], []
    for outcome in order:
        if outcome == "reject":

            def reject(*args, **kwargs):
                raise SetupRejected("M03 consecutive primary rejection")

            with monkeypatch.context() as failure:
                failure.setattr(projection, "primary", reject)
                with pytest.raises(SetupRejected):
                    with projection.coherent_case(tmp_path_factory):
                        raise AssertionError("Unexpected acceptance")
        else:
            assert projection.primary is original_primary
            with projection.coherent_case(tmp_path_factory) as d:
                roots.append(d["work"].identity)
                with d["work"].queue.connection() as c:
                    permits.append(
                        {r[0] for r in c.execute("SELECT reference FROM agent_permissions")}
                    )
        restored(before)
        # Exercise the actual next intake factory, not just a MonkeyPatch object.
        with pytest.MonkeyPatch.context() as patch:
            next_case = coordination.setup.__wrapped__(
                tmp_path_factory.mktemp("following-intake"), patch
            )
            assert next_case["cap"].payload() == before[1]
            assert next_case["controller"].budget.attributable(next_case["request_id"]) == []
    assert len(roots) == len(permits) == 1
    restored(before)


def test_m03_nested_instances_restore_outer_then_original(tmp_path_factory):
    before = baseline()
    with projection.coherent_case(tmp_path_factory) as first:
        outer = baseline()
        with projection.coherent_case(tmp_path_factory) as second:
            assert first["work"].identity != second["work"].identity
            assert first["coherent_catalogue"] != second["coherent_catalogue"]
            assert first["spec"].manifest.fingerprint() == second["spec"].manifest.fingerprint()
            with first["work"].queue.connection() as c:
                first_permits = {r[0] for r in c.execute("SELECT reference FROM agent_permissions")}
            with second["work"].queue.connection() as c:
                second_permits = {
                    r[0] for r in c.execute("SELECT reference FROM agent_permissions")
                }
            assert first_permits.isdisjoint(second_permits)
            with second["work"].queue.connection() as c:
                with pytest.raises(ValueError, match="EXTERNAL_REVIEW_REQUIRED"):
                    second["controller"].journal.permission(
                        c, first["permission"], second["request_id"], "RESEARCH", "0" * 64
                    )
        restored(outer)
    restored(before)


@pytest.mark.parametrize("close_order", [(0, 1), (1, 0)])
def test_m03_partially_consumed_instances_close_in_either_order(tmp_path_factory, close_order):
    before = baseline()
    generators = [projection.coherent.__wrapped__(tmp_path_factory) for _ in range(2)]
    try:
        data = [next(gen) for gen in generators]
        restored(before)  # Partially consumed fixtures expose no global input overrides.
        assert data[0]["work"].identity != data[1]["work"].identity
        assert data[0]["coherent_catalogue"] != data[1]["coherent_catalogue"]
        for index in close_order:
            generators[index].close()
        assert all(gen.gi_frame is None for gen in generators)
        restored(before)
    finally:
        for gen in generators:
            gen.close()


def test_m03_success_keeps_scientific_bytes_and_consultative_validation(tmp_path_factory):
    before = baseline()
    with projection.coherent_case(tmp_path_factory) as d:
        host, req = d["controller"], d["request_id"]
        manifest_bytes = d["spec"].manifest.snapshot().encode()
        fingerprint = d["spec"].manifest.fingerprint()
        expected = d["primary_result"]["result"]["verdict_sha256"]
        source = host.verified_audit_projection(req)
        original = source._raw
        assert sha(original) == expected and source.snapshot()["expected_sha256"] == expected
        # The native runtime contains every orchestration module, including the
        # new adapter seam. Verify the full sealed set, rather than a frozen count.
        references = parse(original)["references"]
        entries = parse(source._bundle)["index"]["entries"]
        assert source.projection().body.evidence_reference_count == len(references) == len(entries)
        assert {item["reference_key"] for item in entries} == set(references)
        adapter_reference = [
            key
            for key in references
            if key.endswith("/native-runtime/src/trading_lab_orchestration/research_openai.py")
        ]
        assert len(adapter_reference) == 1
        adapter_path = (
            Path(__file__).parents[2] / "src/trading_lab_orchestration/research_openai.py"
        )
        assert references[adapter_reference[0]]["sha256"] == sha(adapter_path.read_bytes())
        raw = projection_request(source)
        fake = FakeValidatorProvider()
        inputs = host.verified_validation_inputs(req, raw, (source,), provider=fake)
        permission = host.journal.approve(req, "AUDIT", binding(inputs), actor="fixture_operator")
        result = host.validate_verified_projection(req, permission, raw, (source,), provider=fake)
        assert result["result"]["status"] == "COMPLETE" and fake.calls == 1
        assessment = result["result"]["assessment"]
        assert assessment["status"] == "NEEDS_REVIEW"
        assert assessment["model_review"]["verdict"] == "NO_DECISION"
        assert assessment["model_review"]["demo_authorized"] is False
        assert source._raw == original and d["spec"].manifest.snapshot().encode() == manifest_bytes
        assert d["spec"].manifest.fingerprint() == fingerprint
        op = host.journal.operation(req, "AUDIT")
        assert parse(op["result_json"]) == result["result"]
        assert host.budget.attributable(req) == []  # This fixture does not claim billing coverage.
        assert (
            sha(canonical(source.projection().model_dump(mode="json")).encode())
            == source.snapshot()["projection_sha256"]
        )
    restored(before)
