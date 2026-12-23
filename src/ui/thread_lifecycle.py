"""Small helpers for stopping UI-owned QThread workers cooperatively."""
from __future__ import annotations

from typing import Any


def request_worker_stop(worker: Any) -> None:
    """Request cancellation from either a custom worker or a plain QThread."""
    if worker is None or not worker.isRunning():
        return

    cancel = getattr(worker, "cancel", None)
    if callable(cancel):
        cancel()
    else:
        worker.requestInterruption()


def stop_worker(worker: Any, timeout_ms: int = 5000) -> bool:
    """Request cancellation and wait for a worker without force termination."""
    if worker is None or not worker.isRunning():
        return True

    request_worker_stop(worker)
    return bool(worker.wait(max(0, timeout_ms)))
