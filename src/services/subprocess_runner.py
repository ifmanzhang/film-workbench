"""Small cancellable subprocess helpers shared by background operations."""
from __future__ import annotations

import subprocess
import sys
import time
from collections.abc import Callable, Sequence


_POLL_INTERVAL_SEC = 0.1
_TERMINATE_TIMEOUT_SEC = 2.0


class CommandCancelled(RuntimeError):
    """Raised after a cancelled child process has been reaped."""


def _wait_for_exit(proc: subprocess.Popen, timeout: float) -> None:
    handle = getattr(proc, "_handle", None)
    if sys.platform == "win32" and isinstance(handle, int):
        # Older CPython can cache an exit code before Windows releases pending I/O.
        # Wait on the owned process handle even when Popen.wait() would return early.
        import _winapi
        if _winapi.WaitForSingleObject(handle, max(0, int(timeout * 1000))) == _winapi.WAIT_TIMEOUT:
            raise subprocess.TimeoutExpired(proc.args, timeout)
    proc.wait(timeout=timeout)


def terminate_and_wait(
    proc: subprocess.Popen | None,
    timeout: float = _TERMINATE_TIMEOUT_SEC,
) -> None:
    """Best-effort termination for a process whose output is managed elsewhere."""
    if proc is None:
        return
    try:
        if proc.poll() is None:
            proc.terminate()
    except OSError:
        pass
    try:
        _wait_for_exit(proc, timeout)
    except subprocess.TimeoutExpired:
        try:
            proc.kill()
        except OSError:
            pass
        try:
            _wait_for_exit(proc, timeout)
        except (OSError, subprocess.TimeoutExpired):
            pass
    except OSError:
        pass


def wait_for_process(
    proc: subprocess.Popen,
    *,
    timeout: float,
    cancel_cb: Callable[[], bool] | None = None,
    cancel_message: str = "操作已取消",
) -> int | None:
    """Poll a process so cancellation can preempt a long wait."""
    deadline = time.monotonic() + timeout
    while True:
        if cancel_cb and cancel_cb():
            raise CommandCancelled(cancel_message)
        if proc.poll() is not None:
            return proc.returncode
        if time.monotonic() >= deadline:
            raise subprocess.TimeoutExpired(proc.args, timeout)
        time.sleep(_POLL_INTERVAL_SEC)


def _stop_process(proc: subprocess.Popen) -> tuple[object, object]:
    try:
        if proc.poll() is None:
            proc.terminate()
    except OSError:
        pass
    try:
        return proc.communicate(timeout=_TERMINATE_TIMEOUT_SEC)
    except subprocess.TimeoutExpired:
        try:
            proc.kill()
        except OSError:
            pass
        return proc.communicate()


def run_command(
    cmd: Sequence[str],
    *,
    timeout: float,
    creationflags: int = 0,
    text: bool = False,
    cancel_cb: Callable[[], bool] | None = None,
    cancel_message: str = "操作已取消",
) -> subprocess.CompletedProcess:
    """Run a captured command while polling for timeout and cancellation."""
    args = list(cmd)
    if cancel_cb and cancel_cb():
        raise CommandCancelled(cancel_message)
    proc = subprocess.Popen(
        args,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=text,
        creationflags=creationflags,
    )
    deadline = time.monotonic() + timeout
    try:
        while True:
            if cancel_cb and cancel_cb():
                _stop_process(proc)
                raise CommandCancelled(cancel_message)

            remaining = deadline - time.monotonic()
            if remaining <= 0:
                stdout, stderr = _stop_process(proc)
                raise subprocess.TimeoutExpired(
                    args, timeout, output=stdout, stderr=stderr
                )
            try:
                stdout, stderr = proc.communicate(
                    timeout=min(_POLL_INTERVAL_SEC, remaining)
                )
            except subprocess.TimeoutExpired:
                continue
            return subprocess.CompletedProcess(
                args, proc.returncode, stdout=stdout, stderr=stderr
            )
    except BaseException:
        if proc.poll() is None:
            _stop_process(proc)
        raise
