"""Preview-specific facade for the shared cancellable process runner."""
from __future__ import annotations

import subprocess
from collections.abc import Callable, Sequence

from src.services.subprocess_runner import (
    CommandCancelled,
    run_command as _run_command,
    terminate_and_wait,
    wait_for_process as _wait_for_process,
)


def wait_for_process(
    proc: subprocess.Popen,
    *,
    timeout: float,
    cancel_cb: Callable[[], bool] | None = None,
) -> int | None:
    """Poll a process so a worker interruption can preempt a long wait."""
    return _wait_for_process(
        proc,
        timeout=timeout,
        cancel_cb=cancel_cb,
        cancel_message="预览已取消",
    )


def run_command(
    cmd: Sequence[str],
    *,
    timeout: float,
    creationflags: int = 0,
    text: bool = False,
    cancel_cb: Callable[[], bool] | None = None,
) -> subprocess.CompletedProcess:
    """Run a captured command while polling for timeout and cancellation."""
    return _run_command(
        cmd,
        timeout=timeout,
        creationflags=creationflags,
        text=text,
        cancel_cb=cancel_cb,
        cancel_message="预览已取消",
    )
