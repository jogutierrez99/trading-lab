"""Bounded private NTFS evidence snapshots. No portable/permissive fallback."""

from contextlib import ExitStack
from pathlib import Path

from . import study_storage_windows as native
from .agent_store import safe_path


class EvidenceFiles:
    """Keep directories and captured files pinned through verification/publication.

    Reuses the existing native no-reparse, no-hardlink and deny-write/delete
    boundaries. Requires a trusted host and a disposable local NTFS root.
    """

    def __init__(self, root):
        self.root = native.local_path(Path(root).absolute())
        self.stack, self.directories, self.files = ExitStack(), set(), {}

    def __enter__(self):
        try:
            self.stack.enter_context(native.pinned_root(self.root, existing=True))
            self.pin(self.root)
            return self
        except BaseException:
            self.stack.close()
            raise

    def __exit__(self, *args):
        return self.stack.__exit__(*args)

    def pin(self, path, *, create=False):
        path = safe_path(self.root, native.local_path(Path(path).absolute()))
        for directory in [*reversed(path.parents), path]:
            if directory != self.root and not directory.is_relative_to(self.root):
                continue
            key = str(directory).casefold()
            if key not in self.directories:
                if len(self.directories) >= 2048:
                    raise ValueError("PRIVATE_DIRECTORY_LIMIT")
                self.stack.enter_context(native.directory(directory, create=create))
                self.directories.add(key)
        return path

    def read(self, path, maximum):
        path = safe_path(self.root, native.local_path(Path(path).absolute()))
        self.pin(path.parent)
        key = str(path).casefold()
        if key in self.files:
            raw = self.files[key]
        else:
            if len(self.files) >= 1024:
                raise ValueError("PRIVATE_HANDLE_LIMIT")
            handle = native._open_no_reparse(path, native.READ, native.SHARE_READ, 1)
            try:
                info = native._info(handle)
                size = (info.size_high << 32) | info.size_low
                if size > maximum:
                    raise ValueError("PRIVATE_EVIDENCE_RESOURCE_LIMIT")
                stream = native._stream(handle, "rb")
                handle = None  # stream owns the handle until ExitStack closes it
                self.stack.enter_context(stream)
                raw = stream.read(maximum + 1)
                if len(raw) != size:
                    raise ValueError("PRIVATE_EVIDENCE_CHANGED")
                self.files[key] = raw
            finally:
                if handle is not None:
                    native.close_handle(handle)
        if len(raw) > maximum:
            raise ValueError("PRIVATE_EVIDENCE_RESOURCE_LIMIT")
        return raw

    def publish(self, path, raw):
        path = safe_path(self.root, native.local_path(Path(path).absolute()))
        self.pin(path.parent, create=True)
        # Only our new private destination receives an anchor. Original evidence
        # directories are never initialized or written during verification.
        self.stack.enter_context(native.directory(path.parent, occupy=True))
        if path.exists():
            if self.read(path, len(raw)) != raw:
                raise ValueError("PRIVATE_BUNDLE_CHANGED")
        else:
            native.publish(path, raw, len(raw) + 1)
            if self.read(path, len(raw)) != raw:
                raise ValueError("PRIVATE_BUNDLE_CHANGED")
