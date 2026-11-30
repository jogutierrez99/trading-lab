"""Native confinement for the explicit compatibility path, never the legacy path.

No ACL changes or privileged link creation. Unsupported platforms fail closed.
Directory handles deny write/delete sharing while child creation remains possible.
"""

import hashlib
import os
from contextlib import ExitStack
from pathlib import Path

from .agent_store import SimulationWorkspace, safe_path
from .workspaces import git


class CompatibilityBoundary:
    def __init__(self, store, repo, artifacts):
        self.workspace = SimulationWorkspace(store.path.parent.parent)
        if store.path.absolute() != self.workspace.queue.path.absolute():
            raise ValueError("CANONICAL_SIMULATION_QUEUE_REQUIRED")
        self.root = self.workspace.root
        self.repo = safe_path(self.root, repo)
        self.artifacts = safe_path(self.root, artifacts)
        if self.artifacts == self.root:
            raise ValueError("COMPATIBILITY_DEDICATED_ARTIFACTS_REQUIRED")
        self.stack = ExitStack()
        self.directories = {}
        self.files = {}
        self.attempt_root = None
        self.active = False

    def __enter__(self):
        if os.name != "nt":
            raise ValueError("COMPATIBILITY_NATIVE_CONFINEMENT_UNAVAILABLE")
        from . import study_storage_windows as native

        self.native = native
        try:
            native.local_path(self.repo)
            native.local_path(self.artifacts)
            self.stack.enter_context(native.pinned_root(self.root, existing=True))
            self.pin_directory(self.root)
            self.pin_file(self.root / "simulation.json")
            self.pin_existing(self.workspace.queue.path.parent)
            self.pin_existing(self.workspace.ledger.path.parent)
            self.workspace.check()
            self.pin_existing(self.repo)
            self.pin_existing(self.artifacts)
            self.active = True
            return self
        except OSError as exc:
            self.stack.close()
            raise ValueError("COMPATIBILITY_NATIVE_CONFINEMENT_UNAVAILABLE") from exc
        except BaseException:
            self.stack.close()
            raise

    def __exit__(self, *exc):
        self.active = False
        self.stack.close()

    def check(self):
        if not self.active:
            raise ValueError("COMPATIBILITY_BOUNDARY_NOT_ACTIVE")
        self.workspace.check()
        for path in self.directories:
            safe_path(self.root, path)
        for handle in self.directories.values():
            self.native._info(handle, directory=True)

    def pin_directory(self, path, *, create=False, fresh=False):
        path = safe_path(self.root, self.native.local_path(path))
        if path in self.directories:
            if fresh:
                raise ValueError("COMPATIBILITY_DIRECTORY_ALREADY_EXISTS")
            return
        try:
            handle = self.native._open_no_reparse(
                path,
                self.native.READ,
                self.native.SHARE_READ,
                2 if fresh else 3 if create else 1,
                is_directory=True,
            )
            self.stack.callback(self.native.close_handle, handle)
            self.native._info(handle, directory=True)
            self.directories[path] = handle
        except OSError as exc:
            raise ValueError("COMPATIBILITY_PATH_UNAVAILABLE") from exc

    def pin_existing(self, path):
        path = safe_path(self.root, path)
        current = self.root
        for part in path.relative_to(self.root).parts:
            current = current / part
            if not current.exists():
                break
            self.pin_directory(current)

    def make_directories(self, path):
        path = safe_path(self.root, path)
        current = self.root
        for part in path.relative_to(self.root).parts:
            current = current / part
            self.pin_directory(current, create=True)

    def pin_file(self, path):
        path = safe_path(self.root, self.native.local_path(path))
        if path in self.files:
            return
        self.pin_existing(path.parent)
        try:
            handle = self.native._open_no_reparse(
                path,
                self.native.READ,
                self.native.SHARE_READ,
                1,
            )
            self.stack.callback(self.native.close_handle, handle)
            self.native._info(handle)
            self.files[path] = handle
        except OSError as exc:
            raise ValueError("COMPATIBILITY_FILE_UNAVAILABLE") from exc

    def create_attempt(self, root):
        root = safe_path(self.root, root)
        if root.parent != self.artifacts:
            raise ValueError("COMPATIBILITY_ARTIFACT_ROOT_CHANGED")
        self.check()
        self.make_directories(self.artifacts)
        self.pin_directory(root, fresh=True)
        self.attempt_root = root

    def prepare_workspace(self, workspace):
        workspace = safe_path(self.root, workspace)
        if workspace != self.attempt_root / "workspace":
            raise ValueError("COMPATIBILITY_WORKSPACE_CHANGED")
        self.pin_directory(workspace, fresh=True)

    def pin_targets(self, workspace, paths):
        for name in paths:
            self.make_directories(Path(workspace) / Path(name).parent)
        self.pin_file(Path(workspace) / ".git")
        head = Path(git(workspace, "rev-parse", "--git-path", "HEAD"))
        if not head.is_absolute():
            head = Path(workspace) / head
        self.pin_file(head.absolute())
        reference = git(workspace, "rev-parse", "--symbolic-full-name", "HEAD")
        if reference != "HEAD":
            # Holding HEAD alone does not prevent an update of its symbolic target.
            target = Path(git(workspace, "rev-parse", "--git-path", reference))
            if not target.is_absolute():
                target = Path(workspace) / target
            if not target.is_file():
                raise ValueError("COMPATIBILITY_SYMBOLIC_REF_UNAVAILABLE")
            self.pin_file(target.absolute())

    def adopt_attempt(self, attempt):
        root, workspace = Path(attempt["root"]), Path(attempt["workspace"])
        if root.parent != self.artifacts or workspace != root / "workspace":
            raise ValueError("COMPATIBILITY_WORKSPACE_CHANGED")
        self.pin_existing(root)
        self.pin_existing(workspace)
        if not root.is_dir() or not workspace.is_dir():
            raise ValueError("COMPATIBILITY_PREPARATION_INCOMPLETE")
        self.attempt_root = root
        self.pin_targets(workspace, [])

    def pin_controls(self, root):
        names = [
            "request.json",
            "prompt.txt",
            "delivery.schema.json",
            "baseline.json",
            "compatibility.json",
        ]
        if (root / "prepared-files.json").exists():
            names.append("prepared-files.json")
        for name in names:
            try:
                self.pin_file(root / name)
            except ValueError:
                message = (
                    "Request missing or changed"
                    if name == "request.json"
                    else ("Control artifacts changed")
                )
                raise ValueError(message + "; inspect without relaunching") from None

    def pin_base_files(self, workspace, commit):
        """Pin committed inputs, leaving the three new delivery paths writable."""
        entries = git(workspace, "ls-tree", "-r", "-z", "--full-tree", commit).split("\x00")
        for entry in entries:
            if not entry:
                continue
            meta, name = entry.split("\t", 1)
            mode, kind, blob = meta.split()
            if mode not in {"100644", "100755"} or kind != "blob":
                raise ValueError("COMPATIBILITY_LINKED_BASE_UNSUPPORTED")
            path = Path(workspace) / name
            self.pin_file(path)
            if path.suffix == ".py" or name.startswith("configs/"):
                raw = path.read_bytes().replace(b"\r\n", b"\n")
                actual = hashlib.sha1(
                    b"blob " + str(len(raw)).encode() + bytes([0]) + raw
                ).hexdigest()
                if actual != blob:
                    raise ValueError("COMPATIBILITY_WORKSPACE_SOURCE_CHANGED")
