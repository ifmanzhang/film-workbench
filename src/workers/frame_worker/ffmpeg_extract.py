"""通过 FFmpeg 抽取单帧（含降噪 / 编码器预览路径）。"""
from __future__ import annotations

import os
import re as _re
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

from .error_messages import friendly_ffmpeg_error
from .process_runner import CommandCancelled, run_command
from .subtitle import safe_subtitle_filter

_NO_WINDOW = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0


def _expand_bm3d_final(vf: str) -> str:
    from src.processors.denoise.ffmpeg import bm3d_final_fc

    values = dict(part.split("=", 1) for part in vf.split(":")[1:] if "=" in part)
    return bm3d_final_fc(
        sigma=float(values.get("sigma", 3)),
        block=int(values.get("block", 8)),
        bstep=int(values.get("bstep", 4)),
    )


def extract_single_frame(
    ffmpeg: str,
    video: str,
    time_sec: float,
    out: str,
    vf: str = "",
    tmp_dir: str = "",
    cancel_cb: Callable[[], bool] | None = None,
) -> tuple[bool, str]:
    """抽取目标时间点的一帧到 ``out``。

    根据 ``vf`` 的种类自动选择不同的 seek 策略：
    - 无 vf：单 seek 直接抽帧
    - ``_BM3D_FINAL_`` / ``_OPENCL_NLMEANS_``：使用 sentinel 展开真实命令
    - 字幕滤镜：单 seek + ``-copyts`` 保留 PTS
    - 其他滤镜：双 seek 给 temporal filter 留出 warmup 时间
    """
    if vf.startswith("_BM3D_FINAL_"):
        vf = _expand_bm3d_final(vf)

    if vf.startswith("_OPENCL_NLMEANS_"):
        _parts = vf[len("_OPENCL_NLMEANS_"):].lstrip(":")
        nl_params = f"{_parts}" if _parts else "s=1.0:p=7:pc=7:r=15:rc=15"
        cmd = [ffmpeg, "-y",
               "-init_hw_device", "opencl=ocl:0.0",
               "-filter_hw_device", "ocl",
               "-ss", str(time_sec),
               "-i", video,
               "-vf", f"format=yuv420p,hwupload,nlmeans_opencl={nl_params},"
                      "hwdownload,format=yuv420p",
               "-vframes", "1", "-f", "image2", out]
    elif vf:
        is_sub = "subtitles=" in vf or vf.lstrip().startswith("ass=")

        if is_sub:
            vf = safe_subtitle_filter(vf, tmp_dir)
            cmd = [ffmpeg, "-y",
                   "-ss", str(time_sec), "-copyts",
                   "-i", video,
                   "-vf", vf,
                   "-vframes", "1", "-f", "image2", out]
        else:
            WARMUP = 0.5
            fast_t  = max(0.0, time_sec - WARMUP)
            exact_t = time_sec - fast_t

            if "[" in vf or "split" in vf:
                fc = vf if vf.rstrip().endswith("]") else vf + "[_out]"
                out_label = fc[fc.rfind("["):].strip("[]")
                cmd = [ffmpeg, "-y",
                       "-ss", str(fast_t), "-i", video,
                       "-ss", str(exact_t),
                       "-filter_complex", fc,
                       "-map", f"[{out_label}]",
                       "-vframes", "1", "-f", "image2", out]
            else:
                cmd = [ffmpeg, "-y",
                       "-ss", str(fast_t), "-i", video,
                       "-ss", str(exact_t),
                       "-vf", vf,
                       "-vframes", "1", "-f", "image2", out]
    else:
        cmd = [ffmpeg, "-y",
               "-ss", str(time_sec), "-i", video,
               "-vframes", "1", "-f", "image2", out]

    try:
        r = run_command(
            cmd, timeout=180, creationflags=_NO_WINDOW, cancel_cb=cancel_cb
        )
    except subprocess.TimeoutExpired:
        return False, (
            "抽取原始帧超时（180 秒）。\n\n"
            "可能原因：\n"
            "  · 视频文件特别大（蓝光原盘 m2ts / 4K HDR mkv）\n"
            "  · 文件位于慢速盘（网络驱动器 / 机械盘）\n"
            "  · 视频文件损坏或编码异常\n\n"
            f"FFmpeg 命令：\n{' '.join(cmd[:8])} ..."
        )
    stderr = r.stderr.decode("utf-8", errors="replace") if r.stderr else ""
    ok = r.returncode == 0 and Path(out).exists()
    if not ok:
        return False, friendly_ffmpeg_error(vf, stderr)
    return True, ""


def extract_with_encoder(
    ffmpeg: str,
    video: str,
    time_sec: float,
    tmp_dir: str,
    render_seq: int,
    encoder: dict,
    out: str,
    vf: str = "",
    cancel_cb: Callable[[], bool] | None = None,
) -> tuple[bool, str]:
    """编码 ±5s 上下文并从中提取目标帧，用于 NVENC / x265 编码效果预览。"""
    has_sub = bool(vf and "subtitles=" in vf)
    if has_sub:
        vf = safe_subtitle_filter(vf, tmp_dir)

    CONTEXT = 5.0
    start        = max(0.0, time_sec - CONTEXT)
    duration     = CONTEXT * 2
    frame_offset = time_sec - start

    codec = encoder.get("codec", "hevc_nvenc")
    cq    = encoder.get("cq", 26)
    from src.services.processing_plan import quality_args as encoder_quality_args
    quality_args = encoder_quality_args(codec, cq, quick=True)

    # 字幕烧录时通过 setpts 让滤镜看到正确的绝对时间，
    # 同时让编码器/muxer 看到从 0 开始的 PTS，方便 stage 2 用相对偏移 seek。
    seek_opts = ["-ss", str(start), "-t", str(duration)]
    extract_seek = frame_offset
    if has_sub and vf:
        vf = f"setpts=PTS-STARTPTS+{start}/TB,{vf},setpts=PTS-STARTPTS"

    tmp_enc = os.path.join(tmp_dir, f"enc_{render_seq}.mkv")
    try:
        if vf and vf.startswith("_OPENCL_NLMEANS_"):
            _parts   = vf[len("_OPENCL_NLMEANS_"):].lstrip(":")
            nl_p     = _parts if _parts else "s=1.0:p=7:pc=7:r=15:rc=15"
            cmd = [ffmpeg, "-y",
                   "-init_hw_device", "opencl=ocl:0.0",
                   "-filter_hw_device", "ocl",
                   *seek_opts,
                   "-i", video,
                   "-vf", (f"format=yuv420p,hwupload,"
                           f"nlmeans_opencl={nl_p},"
                           "hwdownload,format=yuv420p"),
                   "-map", "0:v:0", "-c:v", codec, *quality_args, "-an", tmp_enc]
        elif vf.startswith("_BM3D_FINAL_"):
            cmd = [ffmpeg, "-y", *seek_opts, "-i", video,
                   "-filter_complex", _expand_bm3d_final(vf), "-map", "[_vout]",
                   "-c:v", codec, *quality_args, "-an", tmp_enc]
        else:
            cmd = [ffmpeg, "-y",
                   *seek_opts,
                   "-i", video]
            if vf:
                cmd += ["-vf", vf]
            cmd += ["-map", "0:v:0", "-c:v", codec, *quality_args, "-an", tmp_enc]

        try:
            r = run_command(
                cmd, timeout=600, creationflags=_NO_WINDOW, cancel_cb=cancel_cb
            )
        except subprocess.TimeoutExpired:
            return False, (
                "编码预览超时（600 秒）。\n"
                "可能原因：视频文件过大、源是 4K HDR 且 NVENC 加速未生效、\n"
                "或编码器选择与硬件不匹配。"
            )
        stderr = r.stderr.decode("utf-8", errors="replace") if r.stderr else ""

        if r.returncode != 0 or not Path(tmp_enc).exists():
            return False, f"编码预览失败：\n{stderr[-800:]}"

        try:
            r2 = run_command(
                [ffmpeg, "-y",
                 "-ss", str(extract_seek), "-i", tmp_enc,
                 "-vframes", "1", "-f", "image2", out],
                timeout=60, creationflags=_NO_WINDOW, cancel_cb=cancel_cb,
            )
        except subprocess.TimeoutExpired:
            return False, "从编码片段提取目标帧超时（60 秒）。"
        if r2.returncode != 0 or not Path(out).exists():
            s2 = r2.stderr.decode("utf-8", errors="replace") if r2.stderr else ""
            return False, f"提取编码帧失败：\n{s2[-400:]}"

        return True, ""
    finally:
        try:
            Path(tmp_enc).unlink(missing_ok=True)
        except Exception:
            pass


def make_diff(
    ffmpeg: str,
    orig: str,
    proc: str,
    diff: str,
    cancel_cb: Callable[[], bool] | None = None,
) -> None:
    """生成 25× 放大的差异图（orig vs proc）。"""
    try:
        run_command(
            [ffmpeg, "-y", "-loop", "1", "-i", orig, "-loop", "1", "-i", proc,
             "-filter_complex",
             "[1:v][0:v]scale2ref=flags=lanczos[processed][original];"
             "[original][processed]blend=all_mode=difference,"
             "curves=all='0/0 0.04/1'[d]",
             "-map", "[d]", "-frames:v", "1", diff],
            timeout=20, creationflags=_NO_WINDOW, cancel_cb=cancel_cb,
        )
    except CommandCancelled:
        raise
    except Exception:
        pass
