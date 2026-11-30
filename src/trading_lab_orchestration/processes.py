"""Bounded argv-only processes and an OS-owned coordinator lock; never read credentials."""

import errno
import os
import signal
import subprocess
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path

from .process_identity import capture


def safe_environment(workspace: Path, *, omit: tuple[str, ...] = ()) -> dict[str, str]:
    # Drop inherited secret variables by NAME only. Authentication stays with Codex CLI.
    env = {
        key: value
        for key, value in os.environ.items()
        if key.upper() != "OPENAI_ADMIN_KEY"
        and key.upper() not in omit
        and not any(
            word in key.upper()
            for word in (
                "TOKEN",
                "SECRET",
                "PASSWORD",
                "PASSPHRASE",
                "API_KEY",
                "COOKIE",
                "CREDENTIAL",
                "PRIVATE_KEY",
                "OKX_",
            )
        )
    }
    env["PYTHONPATH"] = str(workspace / "src")
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return env


@contextmanager
def _windows_coordinator_lock(descriptor: int) -> Iterator[None]:
    import ctypes
    import msvcrt
    from ctypes import wintypes as w

    class Overlapped(ctypes.Structure):
        _fields_ = [
            ("Internal", ctypes.c_size_t),
            ("InternalHigh", ctypes.c_size_t),
            ("Offset", w.DWORD),
            ("OffsetHigh", w.DWORD),
            ("hEvent", w.HANDLE),
        ]

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.LockFileEx.argtypes = [
        w.HANDLE,
        w.DWORD,
        w.DWORD,
        w.DWORD,
        w.DWORD,
        ctypes.POINTER(Overlapped),
    ]
    kernel.LockFileEx.restype = w.BOOL
    kernel.UnlockFileEx.argtypes = [w.HANDLE, w.DWORD, w.DWORD, w.DWORD, ctypes.POINTER(Overlapped)]
    kernel.UnlockFileEx.restype = w.BOOL
    native = msvcrt.get_osfhandle(descriptor)
    offset = Overlapped()  # The same [0, 1) range used by the legacy CRT lock.
    # LockFileEx can lock beyond EOF: no competing initialization writes or flushes.
    if not kernel.LockFileEx(native, 0x3, 0, 1, 0, ctypes.byref(offset)):
        error = ctypes.WinError(ctypes.get_last_error())
        if error.winerror == 33:  # ERROR_LOCK_VIOLATION, not generic access denial.
            raise ValueError("Another implementation coordinator owns the OS lock") from error
        raise error
    try:
        yield
    finally:
        if not kernel.UnlockFileEx(native, 0, 1, 0, ctypes.byref(offset)):
            raise ctypes.WinError(ctypes.get_last_error())


@contextmanager
def coordinator_lock(path: Path) -> Iterator[None]:
    path.parent.mkdir(parents=True, exist_ok=True)
    # Contents are opaque. Existing files remain intact; a new empty file is sufficient.
    with path.open("a+b") as handle:
        if os.name == "nt":
            with _windows_coordinator_lock(handle.fileno()):
                yield
            return
        import fcntl

        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            if exc.errno not in {errno.EAGAIN, errno.EWOULDBLOCK}:
                raise
            raise ValueError("Another implementation coordinator owns the OS lock") from exc
        try:
            yield
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


class WindowsJob:
    """Kill-on-close job. Child starts suspended and is assigned before it can spawn."""

    def __init__(self):
        import ctypes
        from ctypes import wintypes as w

        class Basic(ctypes.Structure):
            _fields_ = [
                ("ProcessTime", ctypes.c_int64),
                ("JobTime", ctypes.c_int64),
                ("LimitFlags", w.DWORD),
                ("MinWorkingSet", ctypes.c_size_t),
                ("MaxWorkingSet", ctypes.c_size_t),
                ("ActiveProcessLimit", w.DWORD),
                ("Affinity", ctypes.c_size_t),
                ("PriorityClass", w.DWORD),
                ("SchedulingClass", w.DWORD),
            ]

        class IO(ctypes.Structure):
            _fields_ = [
                (name, ctypes.c_uint64)
                for name in (
                    "ReadOps",
                    "WriteOps",
                    "OtherOps",
                    "ReadBytes",
                    "WriteBytes",
                    "OtherBytes",
                )
            ]

        class Extended(ctypes.Structure):
            _fields_ = [
                ("Basic", Basic),
                ("IO", IO),
                ("ProcessMemory", ctypes.c_size_t),
                ("JobMemory", ctypes.c_size_t),
                ("PeakProcessMemory", ctypes.c_size_t),
                ("PeakJobMemory", ctypes.c_size_t),
            ]

        self.kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        self.kernel.CreateJobObjectW.argtypes = [w.LPVOID, w.LPCWSTR]
        self.kernel.CreateJobObjectW.restype = w.HANDLE
        self.kernel.SetInformationJobObject.argtypes = [w.HANDLE, ctypes.c_int, w.LPVOID, w.DWORD]
        self.kernel.AssignProcessToJobObject.argtypes = [w.HANDLE, w.HANDLE]
        self.kernel.CloseHandle.argtypes = [w.HANDLE]
        self.handle = self.kernel.CreateJobObjectW(None, None)
        if not self.handle:
            raise ctypes.WinError(ctypes.get_last_error())
        info = Extended()
        info.Basic.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not self.kernel.SetInformationJobObject(
            self.handle, 9, ctypes.byref(info), ctypes.sizeof(info)
        ):
            self.close()
            raise ctypes.WinError(ctypes.get_last_error())

    def assign(self, process: subprocess.Popen) -> None:
        import ctypes

        if not self.kernel.AssignProcessToJobObject(self.handle, int(process._handle)):
            raise ctypes.WinError(ctypes.get_last_error())

    @staticmethod
    def resume(process: subprocess.Popen) -> None:
        import ctypes
        from ctypes import wintypes as w

        ntdll = ctypes.WinDLL("ntdll")
        ntdll.NtResumeProcess.argtypes = [w.HANDLE]
        ntdll.NtResumeProcess.restype = ctypes.c_long
        if ntdll.NtResumeProcess(int(process._handle)) != 0:
            raise OSError("Unable to resume supervised child")

    def close(self) -> None:
        if self.handle:
            self.kernel.CloseHandle(self.handle)
            self.handle = None


def run_process(
    argv: list[str],
    cwd: Path,
    timeout: float,
    stdout: Path,
    stderr: Path,
    input_text: str | None = None,
    on_start: Callable[[dict], None] | None = None,
    *,
    omit_env: tuple[str, ...] = (),
    output_limit: int | None = None,
    stdout_capture_limit: int | None = None,
) -> dict:
    """Exclusive logs, external wall limit and full process-tree termination."""
    if stdout_capture_limit is not None and (stdout_capture_limit <= 0 or output_limit is None):
        raise ValueError("Direct stdout capture requires positive limits and bounded pipes")
    started = time.monotonic()
    if os.name != "nt" and not (hasattr(os, "pidfd_open") and Path("/proc/self/stat").exists()):
        raise ValueError("Safe supervision requires Windows handles or Linux pidfd/procfs")
    job = WindowsJob() if os.name == "nt" else None
    process = None
    timed_out = False
    identity = None
    pidfd = None
    readers = []
    truncated = threading.Event()
    capture_overflow = threading.Event()
    stdout_bytes = bytearray()
    reader_errors: list[Exception] = []

    def drain(pipe, destination, capture_stdout):
        remaining = output_limit
        with pipe:
            while chunk := pipe.read1(65536):
                if capture_stdout:
                    capacity = stdout_capture_limit - 1 - len(stdout_bytes)
                    stdout_bytes.extend(chunk[:capacity])
                    if len(chunk) > capacity:
                        capture_overflow.set()
                destination.write(chunk[:remaining])
                if len(chunk) > remaining:
                    truncated.set()
                remaining = max(0, remaining - len(chunk))

    def feed():
        try:
            if input_text is not None:
                process.stdin.write(input_text.encode("utf-8"))
            process.stdin.close()
        except (BrokenPipeError, OSError):
            pass

    try:
        with stdout.open("xb") as out, stderr.open("xb") as err:
            process = subprocess.Popen(
                argv,
                cwd=cwd,
                env=safe_environment(cwd, omit=omit_env),
                stdin=subprocess.PIPE,
                stdout=out if output_limit is None else subprocess.PIPE,
                stderr=err if output_limit is None else subprocess.PIPE,
                shell=False,
                creationflags=(0x00000004 | 0x08000000) if os.name == "nt" else 0,
                start_new_session=os.name != "nt",
            )
            if job:
                job.assign(process)
            elif hasattr(os, "pidfd_open"):
                pidfd = os.pidfd_open(process.pid)
            identity = capture(process.pid, int(process._handle) if os.name == "nt" else None)
            if on_start:
                on_start(identity)
            try:
                if output_limit is not None:
                    for pipe, log in ((process.stdout, out), (process.stderr, err)):
                        # Duplicate the acquired object. Never reopen a diagnostic by name.
                        writer = os.fdopen(os.dup(log.fileno()), "wb")
                        capture_stdout = stdout_capture_limit is not None and pipe is process.stdout

                        def copy_output(pipe=pipe, writer=writer, capture_stdout=capture_stdout):
                            try:
                                with writer:
                                    drain(pipe, writer, capture_stdout)
                            except Exception as exc:
                                reader_errors.append(exc)

                        reader = threading.Thread(target=copy_output, daemon=True)
                        readers.append(reader)
                        reader.start()
                if job:
                    job.resume(process)
                if job and output_limit is None:
                    process.communicate(
                        input=input_text.encode("utf-8") if input_text is not None else None,
                        timeout=max(0.001, timeout),
                    )
                elif job:
                    threading.Thread(target=feed, daemon=True).start()
                    process.wait(timeout=max(0.001, timeout))
                else:
                    import select

                    # Do not reap the group leader until group cleanup: its retained
                    # PID prevents a foreign process group from acquiring the same ID.
                    threading.Thread(target=feed, daemon=True).start()
                    if not select.select([pidfd], [], [], max(0.001, timeout))[0]:
                        raise subprocess.TimeoutExpired(argv, timeout)
            except subprocess.TimeoutExpired:
                timed_out = True
    finally:
        if job:
            job.close()  # Also kills descendants when the leader has already exited.
        elif process and process.returncode is None:
            # This Popen child has not been reaped: its PID/group cannot be
            # reassigned while we check birth and signal, with no intervening wait.
            try:
                if identity is not None and capture(process.pid) == identity:
                    os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        if process:
            if process.returncode is None:
                if os.name == "nt":
                    # Popen owns the original kernel handle, never a reopened PID.
                    # Also covers assignment/capture failure while still suspended.
                    process.kill()
                elif pidfd is not None:
                    signal.pidfd_send_signal(pidfd, signal.SIGKILL)
                else:
                    raise ValueError(
                        "Cannot safely terminate child without a pinned process handle"
                    )
            process.wait(timeout=10)
            if os.name == "nt":
                from .process_identity import windows_kernel

                if windows_kernel().WaitForSingleObject(int(process._handle), 10000) != 0:
                    raise ValueError("Original process termination is not confirmed")
        if pidfd is not None:
            os.close(pidfd)
        for reader in readers:
            reader.join(timeout=2)
            if reader.is_alive():
                raise ValueError("Bounded output pipe did not close")
    if reader_errors:
        raise OSError("Bounded output pipe could not be drained") from reader_errors[0]
    return {
        "argv": argv,
        "pid": process.pid,
        "process_identity": identity,
        "exit_code": process.returncode,
        "timed_out": timed_out,
        "duration_seconds": time.monotonic() - started,
        "stdout": str(stdout),
        "stderr": str(stderr),
        **(
            {"output_truncated": truncated.is_set() or capture_overflow.is_set()}
            if output_limit is not None
            else {}
        ),
        **(
            {"stdout_bytes": None if capture_overflow.is_set() else bytes(stdout_bytes)}
            if stdout_capture_limit is not None
            else {}
        ),
    }
