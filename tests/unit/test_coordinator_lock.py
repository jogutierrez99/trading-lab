"""R3: ordinary-user native locks over disposable opaque files, never operational state."""

import ctypes
import json
import os
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import pytest

from trading_lab_orchestration.processes import coordinator_lock


def test_r3_lock_empty_file_needs_no_content_initialization(tmp_path):
    path = tmp_path / "coordinator.lock"
    with coordinator_lock(path):
        assert path.stat().st_size == 0
    assert path.read_bytes() == b""


@pytest.mark.parametrize("existing", [b"", b"0", b"00", b"opaque legacy token"])
def test_r3_lock_preserves_existing_bytes_and_reopens(tmp_path, existing):
    path = tmp_path / "coordinator.lock"
    path.write_bytes(existing)
    for _ in range(2):
        with coordinator_lock(path):
            assert path.stat().st_size == len(existing)
    assert path.read_bytes() == existing


@pytest.mark.parametrize("failure", ["write", "flush"])
def test_r3_lock_does_not_write_or_flush_before_exclusion(tmp_path, monkeypatch, failure):
    path = tmp_path / "coordinator.lock"
    original = Path.open
    handles, calls = [], []

    class ObservedFile:
        def __init__(self, handle):
            self.handle = handle

        def __getattr__(self, name):
            return getattr(self.handle, name)

        def __enter__(self):
            self.handle.__enter__()
            return self

        def __exit__(self, *args):
            return self.handle.__exit__(*args)

        def write(self, data):
            calls.append("write")
            if failure == "write":
                raise PermissionError("R3 injected initial write failure")
            return self.handle.write(data)

        def flush(self):
            calls.append("flush")
            raise PermissionError("R3 injected initial flush failure")

    def observed(target, *args, **kwargs):
        handle = original(target, *args, **kwargs)
        if target == path:
            handles.append(handle)
            return ObservedFile(handle)
        return handle

    monkeypatch.setattr(Path, "open", observed)
    with coordinator_lock(path):
        assert not handles[0].closed
    assert handles[0].closed and calls == []


def test_r3_lock_exception_releases_owned_handle(tmp_path):
    path = tmp_path / "coordinator.lock"
    with pytest.raises(RuntimeError, match="consumer"):
        with coordinator_lock(path):
            raise RuntimeError("R3 consumer failure")
    with coordinator_lock(path):
        pass
    path.unlink()  # An owned Windows file handle must no longer be open.


@pytest.mark.parametrize("operation,code", [("acquire", 5), ("acquire", 6), ("release", 5)])
def test_r3_native_infrastructure_failure_is_not_busy(tmp_path, monkeypatch, operation, code):
    if os.name != "nt":
        pytest.skip("Win32 error-domain check")
    original = ctypes.WinDLL
    real = original("kernel32", use_last_error=True)
    path = tmp_path / "coordinator.lock"
    opened = []
    original_open = Path.open

    def observe(target, *args, **kwargs):
        handle = original_open(target, *args, **kwargs)
        if target == path:
            opened.append(handle)
        return handle

    def fail(*args):
        ctypes.set_last_error(code)
        return 0

    api = SimpleNamespace(
        LockFileEx=fail if operation == "acquire" else real.LockFileEx,
        UnlockFileEx=fail if operation == "release" else real.UnlockFileEx,
    )
    monkeypatch.setattr(ctypes, "WinDLL", lambda *args, **kwargs: api)
    monkeypatch.setattr(Path, "open", observe)
    with pytest.raises(OSError) as caught:
        with coordinator_lock(path):
            if operation == "release":
                raise RuntimeError("R3 original consumer failure")
    assert caught.value.winerror == code
    assert all(handle.closed for handle in opened)
    if operation == "release":
        assert isinstance(caught.value.__context__, RuntimeError)
    monkeypatch.undo()
    with coordinator_lock(path):
        pass


def test_r3_lock_inaccessible_file_is_not_contention(tmp_path):
    path = tmp_path / "directory-is-not-a-lock"
    path.mkdir()
    with pytest.raises(OSError):
        with coordinator_lock(path):
            raise AssertionError("Invalid lock path was admitted")


WORKER = """
import json,sys,time
from pathlib import Path
from trading_lab_orchestration.processes import coordinator_lock
root=Path(sys.argv[1]); key=sys.argv[2]
(root/('ready-'+key)).write_text('ready')
deadline=time.monotonic()+30
while not (root/'go').exists():
    if time.monotonic()>deadline:raise TimeoutError('start barrier')
    time.sleep(.01)
try:
    with coordinator_lock(root/'shared.lock'):
        print(json.dumps({'result':'OWNER'}),flush=True)
        while not (root/'release').exists():
            if time.monotonic()>deadline:raise TimeoutError('release barrier')
            time.sleep(.01)
except ValueError as exc:
    print(json.dumps({'result':'BUSY','cause':getattr(exc.__cause__,'winerror',None)}),flush=True)
"""


def test_r3_two_processes_initialize_atomically_without_content_writes(tmp_path):
    children = [
        subprocess.Popen(
            [sys.executable, "-c", WORKER, str(tmp_path), str(index)],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        for index in range(4)
    ]
    try:
        deadline = time.monotonic() + 30
        while len(list(tmp_path.glob("ready-*"))) != 4:
            assert time.monotonic() < deadline, "Disposable children missed start barrier"
            time.sleep(0.01)
        (tmp_path / "go").write_text("go")
        with ThreadPoolExecutor(max_workers=4) as pool:
            futures = [pool.submit(child.stdout.readline) for child in children]
            rows = [json.loads(future.result(timeout=35)) for future in futures]
        assert [row["result"] for row in rows].count("OWNER") == 1
        assert [row["result"] for row in rows].count("BUSY") == 3
        if os.name == "nt":
            assert all(row["cause"] == 33 for row in rows if row["result"] == "BUSY")
        assert (tmp_path / "shared.lock").stat().st_size == 0
    finally:
        (tmp_path / "release").write_text("release")
        for child in children:
            try:
                child.wait(timeout=35)
            except subprocess.TimeoutExpired:
                child.kill()  # Only this test's newly created disposable child.
                child.wait(timeout=10)
        errors = [child.stderr.read() for child in children]
        for child in children:
            child.stdout.close()
            child.stderr.close()
    assert all(child.returncode == 0 for child in children), errors
    assert (tmp_path / "shared.lock").read_bytes() == b""
    with coordinator_lock(tmp_path / "shared.lock"):
        pass


@pytest.mark.parametrize("point", ["opened", "locked"])
def test_r3_restart_after_interrupted_initialization_or_owner(tmp_path, point):
    path = tmp_path / "coordinator.lock"
    source = (
        "import os,sys;from pathlib import Path;"
        "from trading_lab_orchestration.processes import coordinator_lock;"
        "p=Path(sys.argv[1]);"
    )
    if point == "opened":
        source += "f=p.open('a+b');os._exit(17)"
    else:
        source += "manager=coordinator_lock(p);manager.__enter__();os._exit(17)"
    child = subprocess.run([sys.executable, "-c", source, str(path)], timeout=30)
    assert child.returncode == 17
    with coordinator_lock(path):
        assert path.stat().st_size == 0
    assert path.read_bytes() == b""


@pytest.mark.parametrize("holder", ["native", "crt"])
def test_r3_windows_crt_and_native_exclusion_are_interoperable(tmp_path, holder):
    if os.name != "nt":
        pytest.skip("Native Windows/CRT interoperability")
    import msvcrt

    path = tmp_path / "coordinator.lock"
    contender = """
import json,msvcrt,sys
from pathlib import Path
from trading_lab_orchestration.processes import coordinator_lock
try:
    if sys.argv[2]=='crt':
        with Path(sys.argv[1]).open('a+b') as f:
            msvcrt.locking(f.fileno(),msvcrt.LK_NBLCK,1)
            msvcrt.locking(f.fileno(),msvcrt.LK_UNLCK,1)
    else:
        with coordinator_lock(Path(sys.argv[1])):pass
except (OSError,ValueError) as exc:
    print(json.dumps({'busy':True,'winerror':getattr(exc.__cause__,'winerror',None)}));sys.exit(2)
raise AssertionError('Simultaneous owners')
"""
    if holder == "native":
        with coordinator_lock(path):
            result = subprocess.run(
                [sys.executable, "-c", contender, str(path), "crt"],
                capture_output=True,
                text=True,
                timeout=30,
            )
    else:
        with path.open("a+b") as handle:
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            try:
                result = subprocess.run(
                    [sys.executable, "-c", contender, str(path), "native"],
                    capture_output=True,
                    text=True,
                    timeout=30,
                )
            finally:
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
    assert result.returncode == 2, (result.stdout, result.stderr)
    if holder == "crt":
        assert json.loads(result.stdout)["winerror"] == 33
