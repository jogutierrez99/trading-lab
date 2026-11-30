"""Permanent B01/B02 regressions; all mutations target disposable copies."""

import json
from pathlib import Path

import pytest

from tests.protocol_bridge.test_protocol_bridge import bridge as bridge
from tests.protocol_bridge.test_protocol_bridge import prepare, run
from trading_lab_catalog.verification import sha
from trading_lab_orchestration import implementation, protocol_compatibility
from trading_lab_orchestration.agent_coordinator import AgentCoordinator
from trading_lab_orchestration.agent_store import SimulationWorkspace
from trading_lab_orchestration.compatibility_boundary import CompatibilityBoundary
from trading_lab_orchestration.contracts import canonical
from trading_lab_orchestration.implementation import Coordinator
from trading_lab_orchestration.workspaces import git


def count_attempts(d):
    with d["work"].queue.connection() as c:
        return c.execute("SELECT count(*) FROM attempts").fetchone()[0]


def direct(d, artifacts=None):
    task = d["work"].queue.register(d["spec"].manifest)["task_id"]
    return Coordinator(d["work"].queue).prepare_with_compatibility(
        task,
        d["repo"],
        artifacts or d["artifacts"],
        d["plan"],
        d["ref"],
        d["permit"],
    )


@pytest.mark.parametrize(
    "kind",
    ["sibling", "prefix_sibling", "dotdot", "internal_dotdot", "trailing_dot", "trailing_space"],
)
def test_b01_direct_public_invalid_paths_before_effects(bridge, kind, monkeypatch):
    d = bridge
    paths = {
        "sibling": d["work"].root.parent / "outside",
        "prefix_sibling": d["work"].root.with_name(d["work"].root.name + "-other"),
        "dotdot": d["work"].root / ".." / "outside",
        "internal_dotdot": d["work"].root / "nested" / ".." / "artifacts",
        "trailing_dot": d["work"].root / "artifacts.",
        "trailing_space": d["work"].root / "artifacts ",
    }
    observed = []
    original = implementation.run_process

    def tracked(*args, **kwargs):
        observed.append(args[0])
        return original(*args, **kwargs)

    monkeypatch.setattr(implementation, "run_process", tracked)
    with pytest.raises(ValueError):
        direct(d, paths[kind])
    assert count_attempts(d) == 0
    assert not observed
    assert not paths[kind].exists()
    assert not d["artifacts"].exists()
    assert not d["fake"].script.with_suffix(".calls").exists()


@pytest.mark.parametrize("link", ["symlink", "junction", "reparse"])
def test_b01_link_metadata_rejected_without_native_link_privilege(bridge, monkeypatch, link):
    """Simulated link metadata, explicitly not a real symlink/junction test."""
    d = bridge
    target = d["work"].root / "linked"
    target.mkdir()
    if link == "reparse":
        from types import SimpleNamespace

        original = Path.lstat

        def lstat(path, *args, **kwargs):
            if path == target:
                return SimpleNamespace(
                    st_mode=original(path, *args, **kwargs).st_mode,
                    st_file_attributes=0x400,
                    st_nlink=1,
                )
            return original(path, *args, **kwargs)

        monkeypatch.setattr(Path, "lstat", lstat)
    else:
        name = "is_symlink" if link == "symlink" else "is_junction"
        original = getattr(Path, name)
        monkeypatch.setattr(
            Path,
            name,
            lambda path: True if path == target else original(path),
        )
    with pytest.raises(ValueError, match="LINKED_PATH"):
        direct(d, target)
    assert count_attempts(d) == 0
    assert not list(target.iterdir())


def test_b01_unavailable_native_anchor_fails_closed(bridge, monkeypatch):
    from trading_lab_orchestration import study_storage_windows as native

    original = native._open_no_reparse

    def denied(path, *args, **kwargs):
        if Path(path) == bridge["work"].root:
            raise PermissionError("Synthetic unavailable ordinary read handle")
        return original(path, *args, **kwargs)

    monkeypatch.setattr(native, "_open_no_reparse", denied)
    with pytest.raises(ValueError, match="CONFINEMENT_UNAVAILABLE"):
        direct(bridge)
    assert count_attempts(bridge) == 0
    assert not bridge["artifacts"].exists()


@pytest.mark.parametrize(
    "point",
    ["BEFORE_COMPATIBILITY_RESERVATION", "AFTER_ATTEMPT_COMMIT", "BEFORE_COMPATIBILITY_SCAFFOLD"],
)
def test_b01_real_ntfs_handles_prevent_directory_replacement(bridge, monkeypatch, point):
    d = bridge
    observed = []

    def inject(self, name):
        if name != point:
            return
        parent = d["artifacts"].parent
        with pytest.raises(OSError):
            parent.rename(parent.with_name("redirected-parent"))
        from trading_lab_orchestration import study_storage_windows as native

        with pytest.raises(OSError):
            handle = native._open_no_reparse(
                parent,
                native.READ | native.WRITE,
                native.SHARE_READ | native.SHARE_WRITE,
                1,
                is_directory=True,
            )
            native.close_handle(handle)
        observed.append(name)

    monkeypatch.setattr(Coordinator, "_preparation_checkpoint", inject)
    attempt = direct(d)
    assert observed == [point]
    assert attempt["status"] == "PREPARED", attempt
    assert Path(attempt["root"]).is_relative_to(d["work"].root)
    assert count_attempts(d) == 1


def test_b01_guard_released_on_pre_reservation_error(bridge, monkeypatch):
    d = bridge

    def interrupt(self, point):
        if point == "BEFORE_COMPATIBILITY_RESERVATION":
            raise ValueError("SYNTHETIC_BEFORE_RESERVATION")

    monkeypatch.setattr(Coordinator, "_preparation_checkpoint", interrupt)
    with pytest.raises(ValueError, match="SYNTHETIC"):
        direct(d)
    assert count_attempts(d) == 0
    parent = d["artifacts"].parent
    temporary = parent.with_name("temporarily-renamed")
    parent.rename(temporary)
    temporary.rename(parent)
    assert not d["artifacts"].exists()


def test_b01_post_reservation_path_failure_is_unknown_no_second_reservation(bridge, monkeypatch):
    d = bridge
    original = CompatibilityBoundary.create_attempt

    def failed(self, root):
        raise ValueError("SIMULATION_LINKED_PATH")

    monkeypatch.setattr(CompatibilityBoundary, "create_attempt", failed)
    first = direct(d)
    assert first["status"] == "UNKNOWN", first
    assert first["request_sha256"] is None
    assert count_attempts(d) == 1
    assert not d["artifacts"].exists()
    monkeypatch.setattr(CompatibilityBoundary, "create_attempt", original)
    with pytest.raises(ValueError, match="repairable"):
        prepare(d, repair=True)
    assert count_attempts(d) == 1


def test_b02_original_head_race_rejected_before_reservation(bridge, monkeypatch):
    d = bridge
    accredited = git(d["repo"], "rev-parse", "HEAD")
    source = d["repo"] / "src/quant_lab/study_backend.py"
    source.write_bytes(source.read_bytes() + b"\n# Disposable unaccredited identity\n")
    git(d["repo"], "add", "src/quant_lab/study_backend.py")
    git(
        d["repo"],
        "-c",
        "user.name=Fixture",
        "-c",
        "user.email=fixture@example.invalid",
        "commit",
        "-m",
        "disposable changed code identity",
    )
    other = git(d["repo"], "rev-parse", "HEAD")
    original = implementation.git
    once = []

    def race(repo, *args):
        result = original(repo, *args)
        if Path(repo) == d["repo"] and args == ("rev-parse", "HEAD") and not once:
            once.append(True)
            assert result == other
            git(d["repo"], "switch", "--detach", accredited)
        return result

    monkeypatch.setattr(implementation, "git", race)
    with pytest.raises(ValueError, match="PREPARATION_BASE_CHANGED"):
        direct(d)
    assert count_attempts(d) == 0
    assert not d["artifacts"].exists()


def test_b02_head_changed_since_accreditation_has_no_auto_review(bridge):
    d = bridge
    git(
        d["repo"],
        "-c",
        "user.name=Fixture",
        "-c",
        "user.email=fixture@example.invalid",
        "commit",
        "--allow-empty",
        "-m",
        "new disposable base",
    )
    with pytest.raises(ValueError, match="PREPARATION_BASE_CHANGED|EXECUTOR_BASE_CHANGED"):
        direct(d)
    assert count_attempts(d) == 0


def test_b02_head_change_between_validation_and_reservation(bridge, monkeypatch):
    d = bridge

    def change(self, point):
        if point == "BEFORE_COMPATIBILITY_RESERVATION":
            git(
                d["repo"],
                "-c",
                "user.name=Fixture",
                "-c",
                "user.email=fixture@example.invalid",
                "commit",
                "--allow-empty",
                "-m",
                "concurrent disposable HEAD change",
            )

    monkeypatch.setattr(Coordinator, "_preparation_checkpoint", change)
    with pytest.raises(ValueError, match="HEAD_CHANGED_BEFORE_RESERVATION"):
        direct(d)
    assert count_attempts(d) == 0
    assert not d["artifacts"].exists()


@pytest.mark.parametrize("change", ["head", "source"])
def test_b02_workspace_change_before_scaffold_never_admitted(bridge, monkeypatch, change):
    d = bridge
    original = implementation.create_workspace
    calls = []

    def changed(attempt, paths, **kwargs):
        original(attempt, paths, **kwargs)
        if change == "head":
            # The native HEAD handle must prevent replacing the ref after checkout.
            git(
                Path(attempt["workspace"]),
                "update-ref",
                "HEAD",
                git(d["repo"], "rev-parse", "HEAD^"),
            )
        else:
            # Actual source bytes must be checked even when HEAD remains correct.
            file = Path(attempt["workspace"]) / "src/quant_lab/study_backend.py"
            file.write_bytes(file.read_bytes() + b"\n# Changed disposable workspace identity\n")

    monkeypatch.setattr(implementation, "create_workspace", changed)
    original_run = implementation.run_process

    def tracked(*args, **kwargs):
        calls.append(args[0])
        return original_run(*args, **kwargs)

    monkeypatch.setattr(implementation, "run_process", tracked)
    attempt = direct(d)
    assert attempt["status"] == "UNKNOWN", attempt
    assert not calls
    assert attempt["request_sha256"] is None
    assert count_attempts(d) == 1


def test_b02_protected_inputs_held_after_verification(bridge, monkeypatch):
    observed = []

    def replace(self, point):
        if point != "AFTER_COMPATIBILITY_WORKSPACE_CHECK":
            return
        with bridge["work"].queue.connection() as c:
            workspace = Path(c.execute("SELECT workspace FROM attempts").fetchone()[0])
        with pytest.raises(OSError):
            file = workspace / "scripts/create_strategy.py"
            file.write_bytes(b"raise SystemExit(0)")
        with pytest.raises(OSError):
            file = workspace / "src/quant_lab/study_backend.py"
            file.write_bytes(b"unreviewed data")
        observed.append(True)

    monkeypatch.setattr(Coordinator, "_preparation_checkpoint", replace)
    assert direct(bridge)["status"] == "PREPARED"
    assert observed == [True]


@pytest.mark.parametrize("domain", ["attempt", "request", "workspace"])
def test_b02_request_reread_compares_every_base(bridge, domain):
    d = bridge
    attempt = direct(d)
    assert attempt["status"] == "PREPARED", attempt
    other = git(d["repo"], "rev-parse", "HEAD^")
    if domain == "attempt":
        attempt = dict(attempt, base_commit=other)
    elif domain == "request":
        path = Path(attempt["root"]) / "request.json"
        raw = json.loads(path.read_text())
        raw["base_commit"] = other
        path.write_text(canonical(raw), encoding="utf-8")
        # Independently test the relation gate beyond the first byte-hash gate.
        attempt = dict(attempt, request_sha256=sha(path.read_bytes()))
    else:
        git(Path(attempt["workspace"]), "update-ref", "HEAD", other)
    with pytest.raises(ValueError, match="BASE_CHANGED"):
        Coordinator(d["work"].queue)._request(attempt)


def test_b02_request_reread_compares_protected_workspace_sources(bridge):
    d = bridge
    attempt = direct(d)
    file = Path(attempt["workspace"]) / "src/quant_lab/study_backend.py"
    file.write_bytes(file.read_bytes() + b"\n# Changed after preparation\n")
    with pytest.raises(ValueError, match="SOURCE_CHANGED"):
        Coordinator(d["work"].queue)._request(attempt)


def test_b02_exact_base_and_manifest_positive(bridge):
    d = bridge
    snapshot = d["spec"].manifest.snapshot()
    attempt = direct(d)
    record, _ = protocol_compatibility.load(d["work"].queue, d["ref"])
    request = Coordinator(d["work"].queue)._request(attempt)
    assert attempt["base_commit"] == request.base_commit == record.facts.target_base
    assert git(Path(attempt["workspace"]), "rev-parse", "HEAD") == record.facts.target_base
    assert request.hypothesis_manifest.snapshot() == snapshot
    assert request.hypothesis_manifest.fingerprint() == record.facts.scientific_fingerprint


def test_b02_restart_unknown_keeps_single_attempt(bridge):
    d = bridge

    def interrupt(point):
        if point == "AFTER_COMPATIBILITY_PREPARE":
            raise KeyboardInterrupt()

    d["controller"].fault = interrupt
    with pytest.raises(KeyboardInterrupt):
        run(d)
    with d["work"].queue.connection() as c:
        identifier = c.execute("SELECT attempt_id FROM attempts").fetchone()[0]
    Coordinator(d["work"].queue)._finish(identifier, "UNKNOWN", "Synthetic uncertain boundary")
    d["controller"] = AgentCoordinator(SimulationWorkspace(d["work"].root), d["catalog"][0].path)
    assert run(d)["result"] is None
    with pytest.raises(ValueError, match="RECONCILIATION_REQUIRED"):
        run(d, resume_preparation=True)
    assert count_attempts(d) == 1
    assert not d["fake"].script.with_suffix(".calls").exists()


@pytest.mark.parametrize("fake_boundary", [None, object()])
def test_b01_internal_compatibility_cannot_omit_native_boundary(bridge, fake_boundary):
    d = bridge
    task = d["work"].queue.register(d["spec"].manifest)["task_id"]
    with pytest.raises(ValueError, match="EXPLICIT_COMPATIBILITY_BOUNDARY_REQUIRED"):
        Coordinator(d["work"].queue)._prepare(
            task,
            d["repo"],
            d["artifacts"],
            d["plan"],
            compatibility=(d["ref"], d["permit"]),
            boundary=fake_boundary,
        )
    assert count_attempts(d) == 0
    assert not d["artifacts"].exists()


def test_b02_unverified_executor_change_before_compatibility_issue(bridge):
    d = bridge
    source = d["repo"] / "src/quant_lab/study_backend.py"
    source.write_bytes(source.read_bytes() + b"\n# Unaccredited disposable source version\n")
    git(d["repo"], "add", "src/quant_lab/study_backend.py")
    git(
        d["repo"],
        "-c",
        "user.name=Fixture",
        "-c",
        "user.email=fixture@example.invalid",
        "commit",
        "-m",
        "unverified source version",
    )
    with pytest.raises(ValueError, match="EXECUTOR_SOURCE_CHANGED"):
        protocol_compatibility.issue(
            d["controller"],
            d["request_id"],
            d["plan"],
            d["repo"],
            d["cap"],
            d["raw"],
        )
    assert count_attempts(d) == 0
    with d["work"].queue.connection() as c:
        assert c.execute("SELECT count(*) FROM agent_compatibility").fetchone()[0] == 1


def test_b02_repair_cannot_adopt_newly_reviewed_different_base(bridge):
    from trading_lab_orchestration.agent_effects import SimulatedCodex
    from trading_lab_orchestration.protocol_compatibility import permission_binding

    d = bridge
    d["fake"] = SimulatedCodex(d["work"].root / "boundary-first-failure", scenario="fail")
    assert run(d)["result"]["implementation_status"] == "FAILED"
    git(
        d["repo"],
        "-c",
        "user.name=Fixture",
        "-c",
        "user.email=fixture@example.invalid",
        "commit",
        "--allow-empty",
        "-m",
        "different base for repair rejection",
    )
    reference = protocol_compatibility.issue(
        d["controller"],
        d["request_id"],
        d["plan"],
        d["repo"],
        d["cap"],
        d["raw"],
        revision=2,
    )
    record, _ = protocol_compatibility.load(d["work"].queue, reference)
    permission = d["controller"].journal.approve(
        d["request_id"],
        "IMPLEMENTATION",
        permission_binding(record),
        actor="fixture_operator",
    )
    task = d["work"].queue.register(d["spec"].manifest)["task_id"]
    with pytest.raises(ValueError, match="REPAIR_BASE_CHANGED"):
        Coordinator(d["work"].queue).prepare_with_compatibility(
            task,
            d["repo"],
            d["artifacts"],
            d["plan"],
            reference,
            permission,
            repair=True,
        )
    assert count_attempts(d) == 1
    assert len(d["fake"].script.with_suffix(".calls").read_text().splitlines()) == 1


def test_b02_reread_holds_workspace_head_identity(bridge, monkeypatch):
    d = bridge
    attempt = direct(d)
    workspace = Path(attempt["workspace"])
    other = git(d["repo"], "rev-parse", "HEAD^")
    original = protocol_compatibility.git
    observed = []

    def race(repo, *args):
        result = original(repo, *args)
        if Path(repo) == workspace and args == ("rev-parse", "HEAD") and not observed:
            reference = git(workspace, "rev-parse", "--symbolic-full-name", "HEAD")
            target = Path(git(workspace, "rev-parse", "--git-path", reference))
            if not target.is_absolute():
                target = workspace / target
            with pytest.raises(OSError):
                target.write_text(other + "\n", encoding="utf-8")
            with pytest.raises(ValueError, match="git failed"):
                git(workspace, "update-ref", "HEAD", other)
            observed.append(True)
        return result

    monkeypatch.setattr(protocol_compatibility, "git", race)
    request = Coordinator(d["work"].queue)._request(attempt)
    assert observed == [True]
    assert request.base_commit == git(workspace, "rev-parse", "HEAD")
