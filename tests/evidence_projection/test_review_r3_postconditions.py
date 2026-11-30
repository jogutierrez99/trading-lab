"""R3: catalogue postconditions and input restoration are independent obligations."""

from contextlib import contextmanager

import pytest

from tests.evidence_projection import conftest as projection
from tests.evidence_projection.test_factory_isolation import baseline, restored
from tests.protocol_bridge.test_protocol_bridge import bridge
from trading_lab_catalog.models import Bundle, Strategy
from trading_lab_catalog.store import Store
from trading_lab_catalog.verification import sha


class ConsumerFailure(RuntimeError):
    pass


def change_owned_catalogue(d):
    path = d["catalog"][0].path
    before = sha(path.read_bytes())
    Store(path).ingest(
        Bundle(
            strategies=[
                Strategy(
                    id="r3_postcondition_probe",
                    name="R3_SYNTHETIC_ONLY",
                    description="Disposable integrity postcondition probe",
                    source="Synthetic test fixture",
                )
            ]
        ),
        source="R3 disposable postcondition regression",
    )
    assert sha(path.read_bytes()) != before


def exceptions(error):
    seen = set()
    while error is not None and id(error) not in seen:
        seen.add(id(error))
        yield error
        error = error.__context__


def test_r3_coherent_context_checks_catalogue_even_when_consumer_raises(tmp_path_factory):
    before = baseline()
    with pytest.raises(AssertionError) as caught:
        with projection.coherent_case(tmp_path_factory) as d:
            change_owned_catalogue(d)
            raise ConsumerFailure("R3 original consumer failure")
    assert any(isinstance(error, ConsumerFailure) for error in exceptions(caught.value))
    restored(before)


@pytest.mark.parametrize("exit_mode", ["normal", "consumer", "interrupt", "close", "throw"])
def test_r3_bridge_integrity_check_runs_on_all_started_exit_paths(tmp_path_factory, exit_mode):
    before = baseline()
    with pytest.MonkeyPatch.context() as patch:
        gen = bridge.__wrapped__(
            tmp_path_factory.mktemp("r3-postcondition"), patch, lambda *a: None
        )
        try:
            if exit_mode in {"consumer", "interrupt"}:
                expected = ConsumerFailure if exit_mode == "consumer" else KeyboardInterrupt
                with pytest.raises(AssertionError) as caught:
                    with contextmanager(lambda: gen)() as d:
                        change_owned_catalogue(d)
                        raise expected("R3 exceptional consumer")
                assert any(isinstance(error, expected) for error in exceptions(caught.value))
            else:
                d = next(gen)
                change_owned_catalogue(d)
                with pytest.raises(AssertionError):
                    if exit_mode == "normal":
                        next(gen)
                    elif exit_mode == "throw":
                        gen.throw(ConsumerFailure("R3 explicit throw"))
                    else:
                        gen.close()
            assert gen.gi_frame is None
        finally:
            gen.close()
    restored(before)


@pytest.mark.parametrize("exceptional", [False, True])
def test_r3_unchanged_catalogue_exits_without_false_integrity_failure(
    tmp_path_factory, exceptional
):
    before = baseline()
    with pytest.MonkeyPatch.context() as patch:
        manager = contextmanager(bridge.__wrapped__)(
            tmp_path_factory.mktemp("r3-unchanged"), patch, lambda *a: None
        )
        if exceptional:
            with pytest.raises(ConsumerFailure, match="unchanged"):
                with manager:
                    raise ConsumerFailure("R3 unchanged catalogue")
        else:
            with manager as d:
                assert d["spec"].manifest.fingerprint()
        assert manager.gen.gi_frame is None
    restored(before)


@pytest.mark.parametrize("close_order", [(0, 1), (1, 0)])
def test_r3_non_lifo_coherent_cases_keep_separate_integrity_guards(tmp_path_factory, close_order):
    before = baseline()
    generators = [projection.coherent.__wrapped__(tmp_path_factory) for _ in range(2)]
    try:
        data = [next(gen) for gen in generators]
        restored(before)
        assert data[0]["catalog"][0].path != data[1]["catalog"][0].path
        # Each catalogue has its own obligation, regardless of generator destruction order.
        for d in data:
            change_owned_catalogue(d)
        for index in close_order:
            with pytest.raises(AssertionError):
                generators[index].close()
            assert generators[index].gi_frame is None
            restored(before)
    finally:
        for gen in generators:
            gen.close()
    restored(before)


def test_r3_setup_rejection_keeps_catalogue_guard_and_original_error(tmp_path_factory, monkeypatch):
    before = baseline()

    def reject(d, *args, **kwargs):
        change_owned_catalogue(d)
        raise ConsumerFailure("R3 primary rejected before outward yield")

    monkeypatch.setattr(projection, "primary", reject)
    manager = projection.coherent_case(tmp_path_factory)
    with pytest.raises(AssertionError) as caught:
        with manager:
            raise AssertionError("Rejected setup yielded")
    assert manager.gen.gi_frame is None
    assert any(isinstance(error, ConsumerFailure) for error in exceptions(caught.value))
    restored(before)
