"""通过 vspipe → ffmpeg 管道抽取 VapourSynth 处理后的预览帧。"""
from __future__ import annotations

import os
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

from .error_messages import friendly_vs_error
from .probe import probe_video_info
from .process_runner import (
    CommandCancelled,
    terminate_and_wait,
    wait_for_process,
)

_NO_WINDOW = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0


def vspipe_range_to_frame(
    ffmpeg: str,
    vspipe: str,
    vpy_path: str,
    start_frame: int,
    end_frame: int,
    target_idx: int,
    out: str,
    log_path: str,
    cancel_cb: Callable[[], bool] | None = None,
) -> tuple[bool, str]:
    """让 vspipe 输出 [start_frame, end_frame] 区间，ffmpeg 从中挑 target_idx 帧。"""
    vspipe_cmd = [vspipe, "-c", "y4m",
                  "--start", str(start_frame), "--end", str(end_frame),
                  vpy_path, "-"]
    if target_idx > 0:
        ffmpeg_cmd = [ffmpeg, "-y", "-f", "yuv4mpegpipe", "-i", "pipe:0",
                      "-vf", f"select=eq(n\\,{target_idx})",
                      "-vsync", "0", "-vframes", "1", "-f", "image2", out]
    else:
        ffmpeg_cmd = [ffmpeg, "-y", "-f", "yuv4mpegpipe", "-i", "pipe:0",
                      "-vframes", "1", "-f", "image2", out]

    if cancel_cb and cancel_cb():
        raise CommandCancelled("预览已取消")

    log = open(log_path, "w", encoding="utf-8", errors="replace")
    vsp: subprocess.Popen | None = None
    ffp: subprocess.Popen | None = None
    try:
        vsp = subprocess.Popen(
            vspipe_cmd,
            stdout=subprocess.PIPE,
            stderr=log,
            creationflags=_NO_WINDOW,
        )
        if cancel_cb and cancel_cb():
            raise CommandCancelled("预览已取消")
        ffp = subprocess.Popen(
            ffmpeg_cmd,
            stdin=vsp.stdout,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=_NO_WINDOW,
        )
        if cancel_cb and cancel_cb():
            raise CommandCancelled("预览已取消")
        vsp.stdout.close()
        wait_for_process(ffp, timeout=120, cancel_cb=cancel_cb)
        wait_for_process(vsp, timeout=15, cancel_cb=cancel_cb)
    finally:
        terminate_and_wait(ffp)
        if vsp is not None and vsp.stdout is not None:
            try:
                vsp.stdout.close()
            except OSError:
                pass
        terminate_and_wait(vsp)
        log.close()

    if ffp is None or ffp.returncode != 0 or not Path(out).exists():
        try:
            err_tail = Path(log_path).read_text(encoding="utf-8", errors="replace")
        except Exception:
            err_tail = ""
        return False, err_tail
    return True, ""


def extract_via_vs(
    ffmpeg: str,
    video: str,
    time_sec: float,
    tmp_dir: str,
    vs_params: dict,
    orig_out: str,
    proc_out: str,
    cancel_cb: Callable[[], bool] | None = None,
) -> tuple[bool, str]:
    """在同一个 frame_n 上分别用降噪 vpy 和透传 vpy 各跑一次。

    这样确保前后两帧来自完全相同的源帧索引，避免 PTS 与 frame-number 不一致
    导致 diff 图边缘出现伪影。
    """
    from src.processors.denoise import (
        _VPY_BM3D, _VPY_VBMD, _VPY_KNLM, _knlm_call, _vpy_mvtools,
    )

    vspipe = vs_params["vspipe"]
    method = vs_params["method"]
    params = vs_params.get("method_params", {})
    src    = vs_params.get("source_filter") or "lsmas.LWLibavSource"
    path   = video.replace("\\", "/")

    if method == "bm3d":
        sigma_y = params.get("sigma_y", 10)
        sigma_uv_raw = params.get("sigma_uv", 0)
        sigma_uv = sigma_uv_raw if sigma_uv_raw > 0 else sigma_y
        content = _VPY_BM3D.format(
            src=src, path=path,
            sigma_y=sigma_y, sigma_uv=sigma_uv,
            profile=params.get("profile", "fast"),
            block_size=params.get("block_size", 8),
            block_step=params.get("block_step", 4),
            group_size=params.get("group_size", 16),
            bm_range=params.get("bm_range", 9),
        )
    elif method == "vbm3d":
        sigma_y  = params.get("sigma", 5)
        sigma_uv_raw = params.get("sigma_uv", 0)
        sigma_uv = sigma_uv_raw if sigma_uv_raw > 0 else sigma_y
        content = _VPY_VBMD.format(
            src=src, path=path,
            sigma_y=sigma_y,
            sigma_uv=sigma_uv,
            block_step=params.get("block_size", 4),
            bm_range=params.get("bm_range", 9),
            radius=params.get("radius", 0),
            ps_num=params.get("ps_num", 2),
            ps_range=params.get("ps_range", 4),
            chroma="True" if params.get("chroma", True) else "False",
            device_id=params.get("device_id", 0),
            fast="True" if params.get("fast", True) else "False",
        )
    elif method == "knlm_cl":
        content = _VPY_KNLM.format(
            src=src, path=path,
            knlm_call=_knlm_call(
                d=params.get("d", 2), a=params.get("a", 2),
                s=params.get("s", 4), h=params.get("h", 1.2),
                channels=params.get("channels", "YUV"),
                wmode=params.get("wmode", 0),
                wref=params.get("wref", 1.0),
                device_id=params.get("device_id", 0),
            ),
        )
    elif method == "mvtools":
        thsadc = params.get("thsadc", None)
        content = _vpy_mvtools(
            src, path,
            level=params.get("level", 2),
            thsad=params.get("thsad", 400),
            thsadc=thsadc,
            pel=params.get("pel", 2),
            overlap=params.get("overlap", 2),
            blksize=params.get("blksize", 8),
            search=params.get("search", 3),
            thscd1=params.get("thscd1", 400),
            thscd2=params.get("thscd2", 130),
        )
    else:
        return False, f"未知 VS 方法: {method}"

    vpy_path = os.path.join(tmp_dir, "preview.vpy")
    orig_vpy = os.path.join(tmp_dir, "preview_orig.vpy")
    with open(vpy_path, "w", encoding="utf-8") as f:
        f.write(content)
    passthru = (
        "import vapoursynth as vs\n"
        "core = vs.core\n"
        f"core.{src}(r\"{path}\").set_output()\n"
    )
    with open(orig_vpy, "w", encoding="utf-8") as f:
        f.write(passthru)

    fps, start_t, duration = probe_video_info(
        ffmpeg, video, cancel_cb=cancel_cb
    )
    frame_n = max(0, round((time_sec - start_t) * fps))
    if duration > 0:
        last_frame = max(0, int((duration - max(0.0, start_t)) * fps) - 1)
        frame_n = min(frame_n, last_frame)

    if method == "vbm3d":
        t_radius = params.get("radius", 0)
    elif method == "knlm_cl":
        t_radius = params.get("d", 0)
    elif method == "mvtools":
        t_radius = params.get("level", 2)
    else:
        t_radius = 0

    start_frame = max(0, frame_n - t_radius)
    end_frame   = frame_n + t_radius
    target_idx  = frame_n - start_frame

    # 抽取降噪后的帧
    log_proc = os.path.join(tmp_dir, "vs_proc.log")
    ok, err_tail = vspipe_range_to_frame(
        ffmpeg, vspipe, vpy_path, start_frame, end_frame, target_idx,
        proc_out, log_proc, cancel_cb=cancel_cb)
    if not ok:
        return False, friendly_vs_error(method, err_tail)

    # 同一个 frame_n 通过透传 vpy 再抽一次原始帧（与 proc 完全对齐）
    log_orig = os.path.join(tmp_dir, "vs_orig.log")
    ok, err_tail = vspipe_range_to_frame(
        ffmpeg, vspipe, orig_vpy, frame_n, frame_n, 0, orig_out, log_orig,
        cancel_cb=cancel_cb)
    if not ok:
        return False, friendly_vs_error(method, err_tail)

    return True, ""
