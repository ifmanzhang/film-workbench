"""Derive UI operations using the same composition rules as execution."""
from __future__ import annotations

from typing import Any

from src.services.processing_plan import compile_plan


FEATURE_SECTION_ATTRS = (
    "_sec_bluray", "_sec_remux", "_sec_encoder", "_sec_denoise",
    "_sec_downsample", "_sec_subtitle",
)


def is_section_active(ui: Any, attr: str) -> bool:
    section = getattr(ui, attr, None)
    return bool(section is not None and section.is_active())


def is_default_tracks_only(ui: Any) -> bool:
    return (is_section_active(ui, "_sec_default_tracks")
            and not any(is_section_active(ui, attr) for attr in FEATURE_SECTION_ATTRS))


def derive_operation(ui: Any) -> str:
    for attr, operation in (
        ("_sec_bluray", "remux_bluray"), ("_sec_denoise", "denoise"),
        ("_sec_downsample", "downsample"), ("_sec_subtitle", "subtitle"),
        ("_sec_encoder", "transcode"), ("_sec_remux", "remux"),
        ("_sec_default_tracks", "set_default_tracks"),
    ):
        if is_section_active(ui, attr):
            return operation
    return "transcode"


def process_configuration_error(ui: Any) -> str | None:
    if not any(is_section_active(ui, attr) for attr in (*FEATURE_SECTION_ATTRS, "_sec_default_tracks")):
        return "请至少启用一个处理区块。"
    if is_section_active(ui, "_sec_bluray") and any(is_section_active(ui, attr) for attr in (
            "_sec_encoder", "_sec_denoise", "_sec_downsample")):
        return "蓝光无损封装不能与画面编码同时启用；请先生成 MKV。"
    if is_section_active(ui, "_sec_subtitle"):
        mode = getattr(ui, "_sub_mode", None)
        hard = mode is not None and mode.currentData() == "hard"
        if hard and any(is_section_active(ui, attr) for attr in ("_sec_denoise", "_sec_downsample", "_sec_bluray")):
            return "此组合仅支持软字幕；硬字幕烧录需单独处理。"
    return None


def preset_params_error(operation: str, params: dict) -> str | None:
    try:
        compile_plan(operation, params)
    except (ValueError, TypeError) as exc:
        return str(exc)
    return None
