"""P01-P22: bridge regression groups, disposable catalogues/stores/repos only."""

import shutil
import time
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from pathlib import Path
from threading import Barrier
from types import SimpleNamespace

import pandas as pd
import pytest

from tests.coordinator import conftest as coordination
from trading_lab_agents.designer_capabilities import DesignCapabilities
from trading_lab_agents.designer_models import StrategySpecification, strict_json
from trading_lab_catalog.verification import sha
from trading_lab_orchestration.agent_effects import (
    SimulatedCodex,
    implement,
)
from trading_lab_orchestration.agent_store import SimulationWorkspace
from trading_lab_orchestration.contracts import HypothesisManifest, canonical
from trading_lab_orchestration.implementation import Coordinator, review_spec
from trading_lab_orchestration.protocol_compatibility import (
    ProtocolCompatibility,
    issue,
    load,
    permission_binding,
    projection,
    validate,
    verify_dataset,
)
from trading_lab_orchestration.workspaces import git

ROOT = Path(__file__).parents[2]


@pytest.fixture
def bridge(tmp_path, monkeypatch, record_property):
    idx = pd.date_range("2023-12-01", "2024-07-01", freq="h", inclusive="left", tz="UTC")
    frame = pd.DataFrame(
        {"open": 100.0, "high": 102.0, "low": 98.0, "close": 101.0, "volume": 10.0},
        index=idx,
    )
    stream = BytesIO()
    frame.to_parquet(stream, compression="zstd")
    raw = stream.getvalue()
    cap = DesignCapabilities(
        ROOT,
        dataset_id="synthetic_data",
        dataset_bytes=raw,
        asset="BTCUSDT",
        market_type="spot",
        timeframe="1h",
        coverage_start_utc="2023-12-01T00:00:00Z",
        coverage_end_utc="2024-07-01T00:00:00Z",
    )
    monkeypatch.setattr(
        coordination, "design_capabilities", SimpleNamespace(__wrapped__=lambda: cap)
    )
    d = coordination.setup.__wrapped__(tmp_path, monkeypatch)
    monkeypatch.syspath_prepend(str(ROOT / "tests/integration"))
    from tests.integration.test_codex_orchestration import setup as old_setup

    root = d["work"].root / "implementation-fixture"
    root.mkdir()
    _, repo, artifacts, plan, _, _ = old_setup.__wrapped__(root)
    (repo / "docs").mkdir(exist_ok=True)
    shutil.copyfile(ROOT / "docs/lab-workflow.md", repo / "docs/lab-workflow.md")
    git(repo, "add", "docs/lab-workflow.md")
    git(
        repo,
        "-c",
        "user.name=Fixture",
        "-c",
        "user.email=fixture@example.invalid",
        "commit",
        "-m",
        "pin documentation in disposable fixture",
    )
    start = time.perf_counter()
    result, *_ = coordination.design(d)
    assert result["result"]["status"] == "COMPLETE", result
    owner, req = d["controller"], d["request_id"]
    spec = owner.specification(req)
    ref = issue(owner, req, plan, repo, cap, raw)
    record, _ = load(d["work"].queue, ref)
    permit = owner.journal.approve(
        req, "IMPLEMENTATION", permission_binding(record), actor="fixture_operator"
    )
    fake = SimulatedCodex(d["work"].root / "fake-cli")
    d.update(
        repo=repo,
        artifacts=artifacts,
        plan=plan,
        raw=raw,
        spec=spec,
        ref=ref,
        permit=permit,
        fake=fake,
        frame=frame,
    )
    record_property("compatibility_bytes", len(record.model_dump_json().encode()))
    record_property("synthetic_parquet_bytes", len(raw))
    record_property("fixture_rows", len(frame))
    record_property("preparation_seconds", time.perf_counter() - start)
    # Reading the bridge must never change the scientific catalogue.
    before = {
        p.name: sha(p.read_bytes()) for p in d["catalog"][0].path.parent.iterdir() if p.is_file()
    }
    try:
        yield d
    finally:
        # Run before the caller releases its resources, including exceptional exits.
        # If both the consumer and this guard fail, Python retains the consumer in
        # __context__; neither the integrity failure nor its original cause is hidden.
        assert before == {
            p.name: sha(p.read_bytes())
            for p in d["catalog"][0].path.parent.iterdir()
            if p.is_file()
        }


def check(d, **changes):
    return validate(
        d["work"].queue,
        changes.get("ref", d["ref"]),
        changes.get("permit", d["permit"]),
        changes.get("repo", d["repo"]),
        changes.get("plan", d["plan"]),
        changes.get("manifest", d["spec"].manifest),
    )


def prepare(d, **changes):
    task = d["work"].queue.register(d["spec"].manifest)["task_id"]
    return Coordinator(d["work"].queue).prepare_with_compatibility(
        task,
        d["repo"],
        d["artifacts"],
        d["plan"],
        changes.get("ref", d["ref"]),
        changes.get("permit", d["permit"]),
        repair=changes.get("repair", False),
    )


def run(d, **kwargs):
    return implement(
        d["controller"],
        d["request_id"],
        d["permit"],
        d["plan"],
        d["repo"],
        d["artifacts"],
        d["fake"],
        compatibility_reference=d["ref"],
        **kwargs,
    )


def changed(spec, section, field, value):
    raw = spec.model_dump(mode="json")
    raw["manifest"][section][field] = value
    return strict_json(canonical(raw).encode(), StrategySpecification)


def test_p01_identity_preserved_preparation(bridge):
    d = bridge
    original = d["spec"].manifest.snapshot()
    attempt = prepare(d)
    assert attempt["status"] == "PREPARED", attempt
    request = Coordinator(d["work"].queue)._request(attempt)
    assert request.hypothesis_manifest.snapshot() == original
    assert (
        request.hypothesis_manifest.execution_assumptions.runner_protocol
        == "ohlcv_design_subset_v1"
    )
    with pytest.raises(ValueError, match="ordinary StudyBackend"):
        review_spec(request.hypothesis_manifest, d["plan"])
    assert not d["fake"].script.with_suffix(".calls").exists()


def test_p02_incompatible_protocol(bridge):
    spec = changed(bridge["spec"], "execution_assumptions", "runner_protocol", "StudyBackend v1")
    with pytest.raises(ValueError, match="PROTOCOL_INCOMPATIBLE"):
        projection(spec, bridge["cap"].payload())


def test_p03_fingerprint_and_manifest_substitution(bridge):
    m = bridge["spec"].manifest
    raw = m.model_dump(mode="json")
    raw["parameter_space"]["parameters"]["window"]["values"] = [21]
    other = HypothesisManifest.model_validate_json(canonical(raw))
    assert other.fingerprint() != m.fingerprint()
    with pytest.raises(ValueError, match="MANIFEST_CHANGED"):
        check(bridge, manifest=other)


def test_p04_unimplemented_capability(bridge):
    cap = bridge["cap"].payload()
    cap["protocol"]["sizing_methods"].append("volatility_target")
    with pytest.raises(ValueError, match="UNVERIFIED_CAPABILITY"):
        projection(bridge["spec"], cap)


def test_p05_missing_evidence_reference(bridge):
    with pytest.raises(ValueError, match="REFERENCE_REQUIRED"):
        check(bridge, ref="f" * 64)


@pytest.mark.parametrize("permission", ["forged", "CONSUMED_HISTORICAL_ISSUE_3"])
def test_p06_false_or_historical_authorization(bridge, permission):
    with pytest.raises(ValueError, match="EXTERNAL_REVIEW_REQUIRED"):
        prepare(bridge, permit=permission)
    with bridge["work"].queue.connection() as c:
        assert c.execute("SELECT count(*) FROM attempts").fetchone()[0] == 0


def test_p07_executor_code_and_version_pin(bridge):
    file = bridge["repo"] / "src/quant_lab/study_backend.py"
    file.write_bytes(file.read_bytes() + b"\n# different executor")
    with pytest.raises(ValueError, match="EXECUTOR_SOURCE_CHANGED"):
        check(bridge)


@pytest.mark.parametrize("field,value", [("warmup_bars", 10001), ("assets", ["HYPEUSDT"])])
def test_p08_market_warmup_no_adaptation(bridge, field, value):
    spec = changed(bridge["spec"], "data_requirements", field, value)
    with pytest.raises(ValueError):
        projection(spec, bridge["cap"].payload())


def test_p09_uncertain_operation_no_retry(bridge):
    d = bridge

    def stop(point):
        if point == "BEFORE_SIMULATED_CODEX":
            raise KeyboardInterrupt()

    d["controller"].fault = stop
    with pytest.raises(KeyboardInterrupt):
        run(d)
    d["controller"].fault = lambda p: None
    assert run(d)["result"] is None
    assert not d["fake"].script.with_suffix(".calls").exists()
    with d["work"].queue.connection() as c:
        assert c.execute("SELECT count(*) FROM attempts").fetchone()[0] == 1


def test_p10_no_alternate_budget_or_reservation(bridge):
    d = bridge
    before = d["work"].ledger.path.read_bytes()
    check(d)
    prepare(d)
    assert d["work"].ledger.path.read_bytes() == before


def test_p11_no_reuse_permission_or_scopes(bridge):
    d = bridge
    other = d["controller"].journal.approve(
        d["request_id"],
        "BACKTEST",
        permission_binding(load(d["work"].queue, d["ref"])[0]),
        actor="fixture_operator",
    )
    with pytest.raises(ValueError, match="EXTERNAL_REVIEW_REQUIRED"):
        check(d, permit=other)


def test_p12_c09_directed_delivery_and_idempotence(bridge):
    d = bridge
    ledger_before = d["work"].ledger.path.read_bytes()
    first = run(d)
    assert first["result"]["implementation_status"] == "SUCCEEDED", first
    assert run(d)["result"] == first["result"]
    assert len(d["fake"].script.with_suffix(".calls").read_text().splitlines()) == 1
    record, _ = load(d["work"].queue, d["ref"])
    assert first["result"]["attempt_number"] == 1
    assert record.facts.scientific_fingerprint == d["spec"].manifest.fingerprint()
    assert d["work"].ledger.path.read_bytes() == ledger_before
    attempt = Coordinator(d["work"].queue).attempt(first["result"]["attempt_id"])
    saved = Coordinator(d["work"].queue)._request(attempt)
    assert saved.hypothesis_manifest.snapshot() == d["spec"].manifest.snapshot()
    assert list(Path(attempt["root"]).rglob("receipt.json"))


def test_p13_legacy_rejection_unchanged(bridge):
    d = bridge
    task = d["work"].queue.register(d["spec"].manifest)["task_id"]
    with pytest.raises(ValueError, match="ordinary StudyBackend"):
        Coordinator(d["work"].queue).prepare(task, d["repo"], d["artifacts"], d["plan"])


def test_p14_review_survives_before_attempt_and_explicit_resume(bridge):
    d = bridge

    def stop(point):
        if point == "BEFORE_COMPATIBILITY_PREPARE":
            raise KeyboardInterrupt()

    d["controller"].fault = stop
    with pytest.raises(KeyboardInterrupt):
        run(d)
    with d["work"].queue.connection() as c:
        assert c.execute("SELECT count(*) FROM attempts").fetchone()[0] == 0
    before = load(d["work"].queue, d["ref"])[0]
    d["controller"].fault = lambda p: None
    assert run(d)["result"] is None  # No automatic retry.
    result = run(d, resume_preparation=True)
    assert result["result"]["attempt_number"] == 1, result
    assert load(d["work"].queue, d["ref"])[0] == before


def test_p15_full_snapshot_not_just_fingerprint(bridge):
    m = bridge["spec"].manifest
    raw = m.model_dump(mode="json")
    raw["novelty"]["known_searches"] = 123
    other = HypothesisManifest.model_validate_json(canonical(raw))
    assert other.fingerprint() == m.fingerprint()
    with pytest.raises(ValueError, match="MANIFEST_CHANGED"):
        check(bridge, manifest=other)


@pytest.mark.parametrize("raw", [None, b"not OHLCV", b"PAR1invalid"])
def test_p16_dataset_not_bytes_only(bridge, raw):
    cap = bridge["cap"].payload()
    if raw is not None:
        cap["dataset"]["sha256"] = sha(raw)
    with pytest.raises((ValueError, TypeError)):
        verify_dataset(raw, bridge["spec"], cap)


def test_p17_checkpoints_and_source_review_binding(bridge):
    d = bridge
    # A newly minted bridge review cannot silently change an existing permission.
    ref = issue(
        d["controller"], d["request_id"], d["plan"], d["repo"], d["cap"], d["raw"], revision=2
    )
    assert ref != d["ref"]
    with pytest.raises(ValueError, match="EXTERNAL_REVIEW_REQUIRED"):
        check(d, ref=ref)


def test_p18_missing_sidecar_and_forbidden_real_launch(bridge):
    d = bridge
    attempt = prepare(d)
    coordinator = Coordinator(d["work"].queue)
    with pytest.raises(ValueError, match="SIMULATED_LAUNCH"):
        coordinator.run(attempt["attempt_id"], "codex")
    (Path(attempt["root"]) / "compatibility.json").unlink()
    with pytest.raises(ValueError, match="Control artifacts"):
        coordinator._request(attempt)


@pytest.mark.parametrize(
    "field,value",
    [
        ("intrabar_policy", "TARGET_FIRST"),
        ("entry_timing", "SAME_CLOSE"),
    ],
)
def test_p19_fill_semantics_not_adapted(bridge, field, value):
    with pytest.raises(ValueError):
        spec = changed(bridge["spec"], "execution_assumptions", field, value)
        projection(spec, bridge["cap"].payload())


def test_p20_scientific_cost_change_not_external_metadata(bridge):
    spec = bridge["spec"].model_dump(mode="json")
    spec["cost_scenarios"][1]["trading_fee_pct"] = 0.9
    with pytest.raises(ValueError, match="COST_BINDING_CHANGED"):
        projection(
            strict_json(canonical(spec).encode(), StrategySpecification), bridge["cap"].payload()
        )


@pytest.mark.parametrize(
    "raw",
    [
        b'{"namespace":"TLAgents","namespace":"other"}',
        b'{"value":NaN}',
        b'{"value":Infinity}',
        b'{"value":' + b"[" * 30 + b"0" + b"]" * 30 + b"}",
    ],
)
def test_p21_strict_json_contract_limits(raw):
    with pytest.raises(ValueError):
        strict_json(raw, ProtocolCompatibility)


def test_p22_commit_interruption_never_false_complete(bridge):
    d = bridge

    def stop(point):
        if point == "AFTER_COMPATIBILITY_PREPARE":
            raise KeyboardInterrupt()

    d["controller"].fault = stop
    with pytest.raises(KeyboardInterrupt):
        run(d)
    d["controller"].fault = lambda p: None
    with pytest.raises(ValueError, match="RECONCILIATION_REQUIRED"):
        run(d, resume_preparation=True)
    assert run(d)["result"] is None
    with d["work"].queue.connection() as c:
        assert c.execute("SELECT count(*) FROM attempts").fetchone()[0] == 1
    assert not d["fake"].script.with_suffix(".calls").exists()


def test_p02_duplicate_concurrent_preparation(bridge):
    d = bridge
    barrier = Barrier(2)

    def worker():
        barrier.wait()
        try:
            return prepare(d)["status"]
        except ValueError:
            return "BLOCKED"

    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(lambda _: worker(), range(2)))
    assert sorted(results) == ["BLOCKED", "PREPARED"]
    with d["work"].queue.connection() as c:
        assert c.execute("SELECT count(*) FROM attempts").fetchone()[0] == 1


def test_p14_revision_two_with_no_prior_attempt(bridge):
    d = bridge
    ref = issue(
        d["controller"], d["request_id"], d["plan"], d["repo"], d["cap"], d["raw"], revision=2
    )
    record, _ = load(d["work"].queue, ref)
    permit = d["controller"].journal.approve(
        d["request_id"], "IMPLEMENTATION", permission_binding(record), actor="fixture_operator"
    )
    d.update(ref=ref, permit=permit)
    result = run(d, revision=2)
    assert result["result"]["attempt_number"] == 1, result


def test_c09_one_plus_two_and_external_permissions(bridge):
    d = bridge
    ledger_before = d["work"].ledger.path.read_bytes()
    for revision in (1, 2, 3):
        ref = issue(
            d["controller"],
            d["request_id"],
            d["plan"],
            d["repo"],
            d["cap"],
            d["raw"],
            revision=revision,
        )
        record, _ = load(d["work"].queue, ref)
        permit = d["controller"].journal.approve(
            d["request_id"], "IMPLEMENTATION", permission_binding(record), actor="fixture_operator"
        )
        fake = SimulatedCodex(d["work"].root / f"failure-{revision}", scenario="fail")
        d.update(ref=ref, permit=permit, fake=fake)
        result = run(d, revision=revision)
        assert result["result"]["attempt_number"] == revision, result
        assert result["result"]["implementation_status"] == "FAILED", result
        assert run(d, revision=revision)["result"] == result["result"]
        assert len(fake.script.with_suffix(".calls").read_text().splitlines()) == 1
    with pytest.raises(ValueError):
        issue(
            d["controller"], d["request_id"], d["plan"], d["repo"], d["cap"], d["raw"], revision=4
        )
    assert d["work"].ledger.path.read_bytes() == ledger_before
    # A new review cannot reset the existing attempt counter.
    with pytest.raises(ValueError, match="Maximum three attempts"):
        prepare(d, repair=True)


@pytest.mark.parametrize(
    "boundary,expected",
    [
        ("BEFORE_ATTEMPT_COMMIT", 0),
        ("AFTER_ATTEMPT_COMMIT", 1),
    ],
)
def test_p22_real_process_crash_atomic_attempt_and_link(bridge, boundary, expected):
    """Hard process exit on both sides of SQLite commit, not an exception mock."""
    import os
    import subprocess
    import sys

    d = bridge
    task = d["work"].queue.register(d["spec"].manifest)["task_id"]
    script = """
import os,sys
from pathlib import Path
from trading_lab_orchestration.agent_store import SimulationWorkspace
from trading_lab_orchestration.protocol_compatibility import load
from trading_lab_orchestration.implementation import Coordinator
from trading_lab_orchestration.implementation_contracts import ImplementationPlan
w=SimulationWorkspace(Path(sys.argv[1]))
record,e=load(w.queue,sys.argv[2])
plan=ImplementationPlan.model_validate_json(sys.argv[3])
c=Coordinator(w.queue)
def fault(point):
    if point == sys.argv[8]: os._exit(81)
c._preparation_checkpoint=fault
c.prepare_with_compatibility(
    sys.argv[4],Path(sys.argv[5]),Path(sys.argv[6]),plan,sys.argv[2],sys.argv[7])
"""
    env = dict(os.environ)
    env["PYTHONPATH"] = str(ROOT / "src")
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    result = subprocess.run(
        [
            sys.executable,
            "-B",
            "-c",
            script,
            str(d["work"].root),
            d["ref"],
            d["plan"].model_dump_json(),
            task,
            str(d["repo"]),
            str(d["artifacts"]),
            d["permit"],
            boundary,
        ],
        env=env,
        cwd=ROOT,
        timeout=30,
        capture_output=True,
    )
    assert result.returncode == 81, result.stderr.decode(errors="replace")
    reopened = SimulationWorkspace(d["work"].root)
    with reopened.queue.connection() as c:
        assert c.execute("SELECT count(*) FROM attempts").fetchone()[0] == expected
        assert (
            c.execute("SELECT count(*) FROM agent_compatibility_attempts").fetchone()[0] == expected
        )
        assert c.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert not c.execute("PRAGMA foreign_key_check").fetchall()
    if expected:
        with pytest.raises(ValueError, match="repairable"):
            prepare(d)
    else:
        assert prepare(d)["number"] == 1
    assert not d["fake"].script.with_suffix(".calls").exists()


@pytest.mark.parametrize("mutation", ["gap", "nan", "bad_ohlc", "missing_volume"])
def test_p16_invalid_ohlcv_content(bridge, mutation):
    d = bridge
    frame = d["frame"].copy()
    if mutation == "gap":
        frame = frame.drop(frame.index[5])
    if mutation == "nan":
        frame.iloc[0, 0] = float("nan")
    if mutation == "bad_ohlc":
        frame.iloc[0, 0] = 999.0
    if mutation == "missing_volume":
        frame = frame.drop(columns="volume")
    stream = BytesIO()
    frame.to_parquet(stream, compression="zstd")
    raw = stream.getvalue()
    cap = d["cap"].payload()
    cap["dataset"]["sha256"] = sha(raw)
    with pytest.raises(ValueError):
        verify_dataset(raw, d["spec"], cap)


def test_p09_unknown_prior_blocks_another_admission(bridge):
    d = bridge
    attempt = prepare(d)
    with d["work"].queue.transaction() as c:
        c.execute(
            "UPDATE attempts SET status='UNKNOWN' WHERE attempt_id=?", (attempt["attempt_id"],)
        )
    with pytest.raises(ValueError, match="repairable"):
        prepare(d, repair=True)
    with d["work"].queue.connection() as c:
        assert c.execute("SELECT count(*) FROM attempts").fetchone()[0] == 1
    assert not d["fake"].script.with_suffix(".calls").exists()


def test_p17_reopen_record_identity_stable_and_no_permission_inferred(bridge):
    d = bridge
    reopened = SimulationWorkspace(d["work"].root)
    original, _ = load(d["work"].queue, d["ref"])
    assert load(reopened.queue, d["ref"])[0] == original
    assert (
        issue(d["controller"], d["request_id"], d["plan"], d["repo"], d["cap"], d["raw"])
        == d["ref"]
    )
    with pytest.raises(ValueError, match="EXTERNAL_REVIEW_REQUIRED"):
        check(d, permit=original.facts.design_review_reference)


def test_p21_bounded_record_no_silent_truncation(bridge):
    record, _ = load(bridge["work"].queue, bridge["ref"])
    raw = record.model_dump(mode="json")
    raw["facts"]["limitations"] = ["x" * 4000] * 20
    with pytest.raises(ValueError):
        strict_json(canonical(raw).encode(), ProtocolCompatibility)


def test_p06_permission_single_use_per_reserved_attempt(bridge):
    d = bridge
    d["fake"] = SimulatedCodex(d["work"].root / "single-use-failure", scenario="fail")
    assert run(d)["result"]["implementation_status"] == "FAILED"
    with pytest.raises(ValueError, match="AUTHORIZATION_ALREADY_RESERVED"):
        prepare(d, repair=True)
    with d["work"].queue.connection() as c:
        assert c.execute("SELECT count(*) FROM attempts").fetchone()[0] == 1


def test_p17_checkpoint_change_requires_new_review(bridge, monkeypatch):
    import trading_lab_orchestration.protocol_compatibility as module

    monkeypatch.setattr(module, "_checkpoint", lambda *args: "f" * 64)
    with pytest.raises(ValueError, match="REVIEW_CHECKPOINT_CHANGED"):
        prepare(bridge)
    with bridge["work"].queue.connection() as c:
        assert c.execute("SELECT count(*) FROM attempts").fetchone()[0] == 0


def test_p21_json_contains_no_host_path_or_execution_authority(bridge):
    record, evidence = load(bridge["work"].queue, bridge["ref"])
    raw = record.model_dump_json()
    assert str(bridge["work"].root) not in raw
    assert record.scope == "IMPLEMENTATION_PREPARATION_ONLY"
    assert record.mode == "SIMULATED_ONLY"
    assert record.status == "PREPARATION_COMPATIBLE"
    assert (
        evidence["projection"]["readiness"] == "PROPOSED_NEW_IMPLEMENTATION_NOT_FIDELITY_CERTIFIED"
    )
    altered = record.model_dump(mode="json")
    altered["authorized"] = True
    with pytest.raises(ValueError):
        strict_json(canonical(altered).encode(), ProtocolCompatibility)


def test_p19_existing_fill_and_percentage_semantics_without_backtest():
    from quant_lab.backtest import protective_fill
    from quant_lab.config import CostsConfig
    from quant_lab.risk import CostModel, SizedEntry

    costs = CostModel.from_config(
        CostsConfig(trading_fee_pct=0.05, slippage_pct=0.03, spread_pct=0.01)
    )
    assert costs.fee == pytest.approx(0.0005)
    assert costs.adverse == pytest.approx(0.00035)
    assert costs.price(100.0, 1) == pytest.approx(100.035)
    assert costs.price(100.0, -1) == pytest.approx(99.965)
    position = SizedEntry(100.0, 1.0, 98.0, 104.0, 0.05, 1.0, 1.0)
    assert protective_fill(pd.Series({"open": 97.0, "high": 106.0, "low": 96.0}), position, 1) == (
        97.0,
        "stop_gap",
        "open",
    )
    assert protective_fill(pd.Series({"open": 106.0, "high": 107.0, "low": 97.0}), position, 1) == (
        104.0,
        "target_gap",
        "open",
    )
    assert protective_fill(pd.Series({"open": 100.0, "high": 106.0, "low": 97.0}), position, 1) == (
        98.0,
        "stop",
        "intrabar",
    )


def test_p19_existing_sizing_caps_costs_and_rounding_without_backtest():
    from quant_lab.config import CostsConfig, RiskConfig
    from quant_lab.execution_config import ExecutionConfig
    from quant_lab.risk import CostModel, size_entry

    costs = CostModel.from_config(CostsConfig())
    risk = RiskConfig(risk_per_trade_pct=0.5, max_position_pct=25.0, max_exposure_pct=100.0)
    execution = ExecutionConfig(
        quantity_step=0.001, min_quantity=0.001, min_notional=10.0, filter_assumption="SYNTHETIC"
    )
    position = size_entry(10000.0, 100.0, 2.0, 1, risk, execution, costs)
    assert not isinstance(position, str)
    assert position.expected_stop_loss <= 50.0
    assert position.price * position.quantity + position.entry_fee <= 2500.0
    assert round(position.quantity / 0.001) == pytest.approx(position.quantity / 0.001)
    assert position.stop == position.price - 2.0
    assert position.target == position.price + 2.0 * risk.risk_reward


def test_c09_second_attempt_delivery_uses_fresh_permission_and_same_budget(bridge):
    d = bridge
    ledger_before = d["work"].ledger.path.read_bytes()
    d["fake"] = SimulatedCodex(d["work"].root / "first-failure", scenario="fail")
    first = run(d)
    assert first["result"]["implementation_status"] == "FAILED", first
    ref = issue(
        d["controller"], d["request_id"], d["plan"], d["repo"], d["cap"], d["raw"], revision=2
    )
    record, _ = load(d["work"].queue, ref)
    permit = d["controller"].journal.approve(
        d["request_id"], "IMPLEMENTATION", permission_binding(record), actor="fixture_operator"
    )
    d.update(ref=ref, permit=permit, fake=SimulatedCodex(d["work"].root / "second-delivery"))
    second = run(d, revision=2)
    assert second["result"]["implementation_status"] == "SUCCEEDED", second
    assert second["result"]["attempt_number"] == 2
    assert run(d, revision=2)["result"] == second["result"]
    assert d["work"].ledger.path.read_bytes() == ledger_before
    attempt = Coordinator(d["work"].queue).attempt(second["result"]["attempt_id"])
    assert Coordinator(d["work"].queue)._request(attempt).hypothesis_manifest == d["spec"].manifest
    assert list(Path(attempt["root"]).rglob("receipt.json"))
    assert len(d["fake"].script.with_suffix(".calls").read_text().splitlines()) == 1


def test_p05_alternate_store_cannot_resolve_compatibility(bridge):
    from trading_lab_orchestration.store import Store

    d = bridge
    alternate = d["work"].root / "control" / "alternate.sqlite3"
    shutil.copyfile(d["work"].queue.path, alternate)
    foreign = object.__new__(Store)
    foreign.path = alternate
    with pytest.raises(ValueError, match="CANONICAL_SIMULATION_QUEUE_REQUIRED"):
        validate(foreign, d["ref"], d["permit"], d["repo"], d["plan"], d["spec"].manifest)
    with d["work"].queue.connection() as c:
        assert c.execute("SELECT count(*) FROM attempts").fetchone()[0] == 0
