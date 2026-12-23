"""Frame preview helpers with a lazily loaded Qt worker class."""
from __future__ import annotations

from typing import TYPE_CHECKING, Any


if TYPE_CHECKING:
    from .worker import FrameWorker

__all__ = ["FrameWorker"]


def __getattr__(name: str) -> Any:
    if name != "FrameWorker":
        raise AttributeError(name)

    from .worker import FrameWorker

    globals()[name] = FrameWorker
    return FrameWorker
