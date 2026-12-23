"""字幕路径整形 + 单帧字幕叠加。"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

from .error_messages import friendly_ffmpeg_error
from .process_runner import run_command

_NO_WINDOW = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0


def safe_subtitle_filter(vf: str, tmp_dir: str) -> str:
    """把 ``subtitles=filename='...'`` 改写为 FFmpeg 能稳妥解析的形式。

    FFmpeg 的 filtergraph av_get_token 在 process_options 之前就会剥掉单引号，
    所以 ``filename='C:/...'`` 的写法无法保护 Windows 盘符里的冒号。改用双反
    斜杠转义（``\\\\:`` 源码 → ``\\:`` 字符串 → 经一次 filtergraph 转义 →
    process_options 看到 ``:``）。同时把字幕文件复制到临时目录里一个无特殊
    字符的路径，避免空格 / 方括号触发其他问题。
    """
    m = re.search(r"subtitles=(?:filename=)?'([^']+)'", vf)
    if not m:
        return vf
    orig = m.group(1)
    if not Path(orig).is_file():
        return vf
    ext = Path(orig).suffix.lower() or ".ass"
    safe = os.path.join(tmp_dir, "sub_prev" + ext)
    try:
        shutil.copy2(orig, safe)
    except Exception:
        return vf
    safe_esc = safe.replace("\\", "/").replace(":", r"\\:")
    new_filter = f"subtitles=filename={safe_esc}"
    return vf[: m.start()] + new_filter + vf[m.end() :]


def overlay_subtitle_on_image(
    ffmpeg: str, src_img: str, sub_vf: str, dst_img: str,
    tmp_dir: str, time_sec: float,
    cancel_cb: Callable[[], bool] | None = None,
) -> tuple[bool, str]:
    """把字幕叠加到已经渲染好的 PNG 上（用于 VapourSynth 后处理）。

    把单张 PNG 当作 1 帧视频（``-loop 1``），通过 ``setpts={time_sec}/TB``
    伪造时间戳，让 subtitles 滤镜查到目标时刻的字幕行。
    """
    sub_vf = safe_subtitle_filter(sub_vf, tmp_dir)
    vf = f"setpts={time_sec}/TB,{sub_vf}"
    tmp_out = dst_img + ".sub.png"
    cmd = [ffmpeg, "-y",
           "-loop", "1", "-framerate", "25",
           "-i", src_img,
           "-vf", vf,
           "-vframes", "1", "-f", "image2", tmp_out]
    r = run_command(
        cmd, timeout=30, creationflags=_NO_WINDOW, cancel_cb=cancel_cb
    )
    stderr = r.stderr.decode("utf-8", errors="replace") if r.stderr else ""
    if r.returncode != 0 or not Path(tmp_out).exists():
        return False, friendly_ffmpeg_error(vf, stderr)
    try:
        Path(tmp_out).replace(dst_img)
    except Exception as e:
        return False, f"替换字幕叠加结果失败: {e}"
    return True, ""
