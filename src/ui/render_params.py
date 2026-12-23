"""Convert saved process params into frame-preview render parameters."""
from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

from src.core.database import get_setting
from src.services.processing_plan import compile_plan, VS_ALGORITHMS

_VS_ALGOS = VS_ALGORITHMS


def _first_subtitle_track(params: dict[str, Any]) -> str:
    tracks = params.get("tracks") or []
    if not tracks:
        return ""
    first = tracks[0] or {}
    return (first.get("path") or "").strip()


def build_render_params_from_process_params(
    conn: sqlite3.Connection,
    operation: str,
    params: dict[str, Any],
) -> dict[str, Any]:
    """Build the parameter bundle consumed by workers.frame_worker.FrameWorker."""
    plan = compile_plan(operation, params)
    original_operation = operation
    operation = plan.picture_operation or operation
    filter_str = ""
    vs_params: dict[str, Any] | None = None
    encoder_params: dict[str, Any] | None = None
    subtitle_filter = ""
    tags: list[str] = []

    if operation == "denoise":
        algo = params.get("algo", "hqdn3d")
        mp = params.get("params", {}) or {}

        if algo in _VS_ALGOS:
            vspipe = get_setting(conn, "vspipe_path") or "vspipe"
            src = get_setting(conn, "vs_source_filter") or "lsmas.LWLibavSource"
            vs_params = {
                "vspipe": vspipe,
                "method": algo,
                "method_params": mp,
                "source_filter": src,
            }
            tags.append(algo)
        elif algo == "nlmeans":
            from src.processors.denoise.ffmpeg import NLMEANS_PRESET

            filter_str = NLMEANS_PRESET
            tags.append("nlmeans")
        elif algo == "nlmeans_opencl":
            from src.processors.denoise.ffmpeg import nlmeans_opencl_params

            filter_str = "_OPENCL_NLMEANS_:" + nlmeans_opencl_params(mp)
            tags.append("nlmeans OpenCL")
        elif algo == "bm3d_basic":
            from src.processors.denoise import bm3d_basic_filter

            filter_str = bm3d_basic_filter(
                sigma=mp.get("sigma", 3),
                block=mp.get("block", 8),
                bstep=mp.get("bstep", 4),
            )
            tags.append("BM3D 单阶段")
        elif algo == "bm3d_final":
            filter_str = (
                f"_BM3D_FINAL_:sigma={mp.get('sigma', 3)}"
                f":block={mp.get('block', 8)}:bstep={mp.get('bstep', 4)}"
            )
            tags.append("BM3D 双阶段")
        else:
            ls = mp.get("ls", 4.0)
            cs = mp.get("cs", 3.0)
            lt = mp.get("lt", 6.0)
            ct = mp.get("ct", 4.5)
            filter_str = f"hqdn3d={ls}:{cs}:{lt}:{ct}"
            tags.append("hqdn3d")

        if not vs_params:
            codec = params.get("codec", "hevc_nvenc")
            cq = params.get("cq", 26)
            encoder_params = {"codec": codec, "cq": cq}
            tags.append(f"{codec} CQ={cq}")

    elif operation == "transcode":
        codec = params.get("codec", "hevc_nvenc")
        cq = params.get("cq", 26)
        encoder_params = {"codec": codec, "cq": cq}
        tags.append(f"{codec} CQ={cq}")

    elif operation == "downsample":
        resolution = str(params.get("resolution", "1920:1080")).replace("x", ":")
        filter_str = f"scale={resolution}:flags=lanczos"
        codec = params.get("codec", "hevc_nvenc")
        cq = params.get("cq", 26)
        encoder_params = {"codec": codec, "cq": cq}
        tags.append(f"降采样 {resolution}")

    elif operation in ("remux", "remux_mkv", "remux_bluray"):
        tags.append("重封装：画面无变化")

    elif operation == "set_default_tracks":
        tags.append("默认轨道：画面无变化")

    elif operation == "subtitle" and params.get("mode", "soft") != "hard":
        tags.append("软字幕封装：画面无变化")

    if params.get("mode") == "hard":
        if operation == "subtitle":
            encoder_params = {"codec": params.get("codec", "hevc_nvenc"), "cq": params.get("cq", 26)}
        sub_path = _first_subtitle_track(params)
        if sub_path:
            sub_esc = sub_path.replace("\\", "/")
            subtitle_filter = f"subtitles=filename='{sub_esc}'"
            tags.append(f"字幕烧录({Path(sub_path).name})")
        else:
            tags.append("字幕烧录（未指定文件）")

    if subtitle_filter and not vs_params:
        filter_str = f"{filter_str},{subtitle_filter}" if filter_str else subtitle_filter
        subtitle_filter = ""

    return {
        "filter_str": filter_str,
        "vs_params": vs_params,
        "encoder_params": encoder_params,
        "subtitle_filter": subtitle_filter,
        "tags": tags,
        "processing_request": {"operation": original_operation, "params": plan.parameters()},
    }
