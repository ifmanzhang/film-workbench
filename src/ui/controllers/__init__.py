"""主窗口的 controller 层。

把过去糅在 :class:`MainWindow` 里的"做事逻辑"（任务分发、预设管理、扫描调度）
抽到独立对象。窗口本身只负责组装控件、转发信号给 controllers。
"""
from .job_dispatcher import JobDispatcher
from .preset_controller import PresetController

__all__ = ["JobDispatcher", "PresetController"]
