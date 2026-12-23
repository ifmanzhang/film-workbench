"""处理器子包。导入此包即会执行所有 @register 装饰器，使 registry 可用。"""
from __future__ import annotations

# 注册所有处理器到 registry。顺序无关，只要导入即触发装饰器。
from . import remux_mkv         # noqa: F401
from . import transcode         # noqa: F401
from . import subtitle          # noqa: F401
from . import downsample        # noqa: F401
from . import denoise           # noqa: F401  (subpackage; its __init__ triggers @register)
from . import remux_bluray      # noqa: F401
from . import default_tracks    # noqa: F401

from .registry import build_processor, BuildContext, registered_ops

__all__ = ["build_processor", "BuildContext", "registered_ops"]
