"""Operation 名称 → 处理器工厂 的注册表。

替代 ``MainWindow._build_processor`` 中又长又脏的 ``if/elif`` 分发链。
新加一种处理器只需在自己的模块里用 ``@register("xxx")`` 装饰一个工厂函数。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Optional

from .base import BaseProcessor


@dataclass
class BuildContext:
    """构造处理器需要的最小输入。

    保持纯数据，不引入任何 Qt / UI 依赖。需要弹窗交互的特殊处理器（蓝光选择
    playlist 等）由调用方在 dispatch 阶段先准备好结果，写进 ``params`` 后再
    交给注册的工厂。
    """
    input_path: str
    params: dict
    duration_sec: float = 0.0


Factory = Callable[[BuildContext], Optional[BaseProcessor]]

_REGISTRY: dict[str, Factory] = {}


def register(op: str) -> Callable[[Factory], Factory]:
    """工厂函数装饰器。"""
    def deco(fn: Factory) -> Factory:
        _REGISTRY[op] = fn
        return fn
    return deco


def build_processor(op: str, ctx: BuildContext) -> BaseProcessor | None:
    """根据 op 名查表构造处理器。

    工厂可以 ``raise ValueError(message)`` 表示参数有问题，调用方应捕获并把
    ``message`` 直接显示给用户（建议是中文）。返回 ``None`` 表示该 op 没有
    注册或工厂主动放弃构造。
    """
    factory = _REGISTRY.get(op)
    if factory is None:
        return None
    from src.services.processing_plan import compile_plan
    from src.services.subtitle_params import resolve_subtitle_folder_tracks
    plan = compile_plan(op, resolve_subtitle_folder_tracks(ctx.params, ctx.input_path))
    # Picture operation wins over the UI section used by older saved presets.
    picture_factory = _REGISTRY.get(plan.picture_operation) if plan.reencode else None
    processor = (picture_factory or factory)(BuildContext(ctx.input_path, plan.parameters(), ctx.duration_sec))
    if processor is not None:
        processor.processing_plan = plan
        from .composed import ComposedProcessor, needs_mux
        if plan.output_mode == "file" and needs_mux(plan):
            if not plan.reencode and op == "subtitle":
                processor = _REGISTRY["remux"](BuildContext(ctx.input_path, {}, ctx.duration_sec))
                processor.processing_plan = plan
            processor = ComposedProcessor(processor, plan, ctx.input_path)
    return processor


def registered_ops() -> list[str]:
    return sorted(_REGISTRY.keys())
