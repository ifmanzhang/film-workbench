"""VapourSynth-based denoising: BM3D, V-BM3D, KNLMeansCL, MVTools MDegrain.

Two-process pipeline:
  vspipe denoise.vpy - --y4m  |  ffmpeg -f yuv4mpegpipe -i pipe:0 -i original ...

vspipe stderr is redirected to a temp log file to prevent buffer-full deadlock.
Cancellation terminates both processes.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
from fractions import Fraction
from pathlib import Path
from typing import Callable

from src.processors.base import BaseProcessor, ProcessorCancelled
from src.services.subprocess_runner import terminate_and_wait

_NO_WINDOW = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
_PROCESS_EXIT_TIMEOUT = 3.0

_FFMPEG_TIME_RE = re.compile(r"out_time_ms=(\d+)")

# ── .vpy templates ────────────────────────────────────────────────────────────

_VPY_BM3D = """\
import vapoursynth as vs
core = vs.core
clip = core.{src}(r"{path}")
orig_fmt = clip.format.id
clip = core.resize.Bicubic(clip, format=vs.YUV444PS)
_sigma = [{sigma_y}, {sigma_uv}, {sigma_uv}]
ref = core.bm3d.Basic(clip, sigma=_sigma, profile='{profile}',
    block_size={block_size}, block_step={block_step},
    group_size={group_size}, bm_range={bm_range})
clip = core.bm3d.Final(clip, ref=ref, sigma=_sigma, profile='{profile}',
    block_size={block_size}, block_step={block_step},
    group_size={group_size}, bm_range={bm_range})
clip = core.resize.Bicubic(clip, format=orig_fmt)
clip.set_output()
"""

_VPY_VBMD = """\
import vapoursynth as vs
core = vs.core
clip = core.{src}(r"{path}")
orig_fmt = clip.format.id
clip = core.resize.Bicubic(clip, format=vs.YUV444PS)
if {chroma}:
    # chroma=True: 亮色度联合处理，sigma 列表对应 [Y, U, V]
    _kw = dict(sigma=[{sigma_y}, {sigma_uv}, {sigma_uv}], block_step={block_step},
               bm_range={bm_range}, radius={radius},
               ps_num={ps_num}, ps_range={ps_range},
               chroma=True, device_id={device_id}, fast={fast})
    basic = core.bm3dcuda.BM3D(clip, **_kw)
    if {radius} > 0:
        ref = core.bm3dcuda.VAggregate(basic, clip, planes=[0, 1, 2])
        _kw_final = dict(**_kw); _kw_final['radius'] = 0
    else:
        ref = basic
        _kw_final = _kw
    clip = core.bm3dcuda.BM3D(clip, ref=ref, **_kw_final)
else:
    # chroma=False: 仅对 Y 平面单独处理，U/V 直接复制
    y = core.std.ShufflePlanes(clip, planes=0, colorfamily=vs.GRAY)
    _kw = dict(sigma={sigma_y}, block_step={block_step},
               bm_range={bm_range}, radius={radius},
               ps_num={ps_num}, ps_range={ps_range},
               chroma=False, device_id={device_id}, fast={fast})
    basic = core.bm3dcuda.BM3D(y, **_kw)
    if {radius} > 0:
        ref = core.bm3dcuda.VAggregate(basic, y, planes=0)
        _kw_final = dict(**_kw); _kw_final['radius'] = 0
    else:
        ref = basic
        _kw_final = _kw
    y_den = core.bm3dcuda.BM3D(y, ref=ref, **_kw_final)
    clip = core.std.ShufflePlanes([y_den, clip, clip], planes=[0, 1, 2], colorfamily=vs.YUV)
clip = core.resize.Bicubic(clip, format=orig_fmt)
clip.set_output()
"""

_VPY_KNLM = """\
import vapoursynth as vs
core = vs.core
clip = core.{src}(r"{path}")
{knlm_call}
clip.set_output()
"""


def _knlm_call(d: int, a: int, s: float, h: float,
               channels: str, wmode: int, wref: float,
               device_id: int) -> str:
    """Build KNLMeansCL call string.

    channels='YUV' splits into two calls (Y then UV) because some versions
    of the plugin crash when channels='YUV' is passed directly.
    """
    kw = (f"d={d}, a={a}, s={s}, h={h}, "
          f"wmode={wmode}, wref={wref}, "
          f"device_type='gpu', device_id={device_id}")
    if channels == "YUV":
        return (f"clip = core.knlm.KNLMeansCL(clip, {kw}, channels='Y')\n"
                f"clip = core.knlm.KNLMeansCL(clip, {kw}, channels='UV')")
    return f"clip = core.knlm.KNLMeansCL(clip, {kw}, channels='{channels}')"


def _vpy_mvtools(src: str, path: str, level: int, thsad: int,
                 thsadc: int | None = None,
                 pel: int = 2, overlap: int = 2,
                 blksize: int = 8, search: int = 3,
                 thscd1: int = 400, thscd2: int = 130) -> str:
    """Generate MVTools MDegrain{level} .vpy (level 1–3)."""
    thsadc_eff = thsadc if thsadc is not None else thsad
    lines = [
        "import vapoursynth as vs",
        "core = vs.core",
        f'clip = core.{src}(r"{path}")',
        f"sup = core.mv.Super(clip, pel={pel})",
    ]
    for i in range(1, level + 1):
        lines += [
            f"bv{i} = core.mv.Analyse(sup, isb=True,  delta={i},"
            f" blksize={blksize}, overlap={overlap}, search={search})",
            f"fv{i} = core.mv.Analyse(sup, isb=False, delta={i},"
            f" blksize={blksize}, overlap={overlap}, search={search})",
        ]
    vec_args = ", ".join(f"bv{i}, fv{i}" for i in range(1, level + 1))
    lines += [
        f"clip = core.mv.Degrain{level}(clip, sup, {vec_args},"
        f" thsad={thsad}, thsadc={thsadc_eff},"
        f" thscd1={thscd1}, thscd2={thscd2})",
        "clip.set_output()",
    ]
    return "\n".join(lines) + "\n"


# ── processor ─────────────────────────────────────────────────────────────────

class DenoiseVapourSynth(BaseProcessor):
    """Denoise with VapourSynth then encode with FFmpeg.

    build_cmd() returns the FFmpeg-portion command (for job logging only).
    The actual execution overrides run() with a two-process pipe.
    """

    def __init__(
        self,
        input_path: str,
        method: str = "bm3d",           # bm3d | vbm3d | knlm_cl | mvtools
        method_params: dict | None = None,
        codec: str = "hevc_nvenc",
        cq: int = 26,
        duration_sec: float = 0.0,
        output_path: str = "",
    ) -> None:
        super().__init__()
        self.input_path = input_path
        self.method = method
        self.method_params = method_params or {}
        self.codec = codec
        self.cq = cq
        self.duration_sec = duration_sec
        self.output_path = output_path
        self._duration_us = int(duration_sec * 1_000_000) if duration_sec > 0 else 0
        self._vspipe_proc: subprocess.Popen | None = None

    # ── helpers ───────────────────────────────────────────────────────────────

    def _source_filter(self) -> str:
        from src.core.database import get_connection, get_setting
        try:
            conn = get_connection()
            sf = get_setting(conn, "vs_source_filter") or ""
            conn.close()
        except Exception:
            sf = ""
        return sf or "lsmas.LWLibavSource"

    def _generate_vpy(self, tmp_dir: str) -> str:
        src = self._source_filter()
        # VapourSynth on Windows needs forward slashes inside raw string
        path = self.input_path.replace("\\", "/")
        p = self.method_params

        if self.method == "bm3d":
            sigma_y  = p.get("sigma_y", 10)
            sigma_uv_raw = p.get("sigma_uv", 0)
            sigma_uv = sigma_uv_raw if sigma_uv_raw > 0 else sigma_y
            content = _VPY_BM3D.format(
                src=src, path=path,
                sigma_y=sigma_y, sigma_uv=sigma_uv,
                profile=p.get("profile", "fast"),
                block_size=p.get("block_size", 8),
                block_step=p.get("block_step", 4),
                group_size=p.get("group_size", 16),
                bm_range=p.get("bm_range", 9),
            )
        elif self.method == "vbm3d":
            sigma_y  = p.get("sigma", 5)
            sigma_uv_raw = p.get("sigma_uv", 0)
            sigma_uv = sigma_uv_raw if sigma_uv_raw > 0 else sigma_y
            content = _VPY_VBMD.format(
                src=src, path=path,
                sigma_y=sigma_y,
                sigma_uv=sigma_uv,
                block_step=p.get("block_size", 4),
                bm_range=p.get("bm_range", 9),
                radius=p.get("radius", 0),
                ps_num=p.get("ps_num", 2),
                ps_range=p.get("ps_range", 4),
                chroma="True" if p.get("chroma", True) else "False",
                device_id=p.get("device_id", 0),
                fast="True" if p.get("fast", True) else "False",
            )
        elif self.method == "knlm_cl":
            content = _VPY_KNLM.format(
                src=src, path=path,
                knlm_call=_knlm_call(
                    d=p.get("d", 2), a=p.get("a", 2),
                    s=p.get("s", 4), h=p.get("h", 1.2),
                    channels=p.get("channels", "YUV"),
                    wmode=p.get("wmode", 0),
                    wref=p.get("wref", 1.0),
                    device_id=p.get("device_id", 0),
                ),
            )
        elif self.method == "mvtools":
            thsadc = p.get("thsadc", None)
            content = _vpy_mvtools(
                src, path,
                level=p.get("level", 2),
                thsad=p.get("thsad", 400),
                thsadc=thsadc,
                pel=p.get("pel", 2),
                overlap=p.get("overlap", 2),
                blksize=p.get("blksize", 8),
                search=p.get("search", 3),
                thscd1=p.get("thscd1", 400),
                thscd2=p.get("thscd2", 130),
            )
        else:
            raise ValueError(f"未知 VapourSynth 方法：{self.method}")

        vpy_path = os.path.join(tmp_dir, "denoise.vpy")
        with open(vpy_path, "w", encoding="utf-8") as f:
            f.write(content)
        return vpy_path

    def _quality_args(self) -> list[str]:
        from src.services.processing_plan import quality_args
        return quality_args(self.codec, self.cq)

    def _get_fps(self) -> float:
        """Probe video FPS via ffprobe for --start/--end frame calculation."""
        ffmpeg_path = self.find_tool("ffmpeg_path", "ffmpeg")
        ffprobe = str(Path(ffmpeg_path).parent / "ffprobe.exe")
        if not Path(ffprobe).exists():
            ffprobe = "ffprobe"
        try:
            r = subprocess.run(
                [ffprobe, "-v", "quiet", "-select_streams", "v:0",
                 "-show_entries", "stream=avg_frame_rate",
                 "-of", "csv=p=0", self.input_path],
                capture_output=True, text=True, timeout=10,
                creationflags=_NO_WINDOW,
            )
            s = r.stdout.strip()
            if s and s != "0/0":
                return float(Fraction(s))
        except Exception:
            pass
        return 24.0

    @staticmethod
    def _terminate_and_wait(proc: subprocess.Popen | None) -> None:
        """Best-effort process cleanup that also reaps the child."""
        terminate_and_wait(proc, timeout=_PROCESS_EXIT_TIMEOUT)

    def _stop_pipeline(self) -> None:
        """Close pipe handles, stop both children, and clear process references."""
        ffmpeg_proc = self._proc
        vspipe_proc = self._vspipe_proc
        self._proc = None
        self._vspipe_proc = None

        self._terminate_and_wait(ffmpeg_proc)
        if vspipe_proc is not None and vspipe_proc.stdout is not None:
            try:
                vspipe_proc.stdout.close()
            except OSError:
                pass
        self._terminate_and_wait(vspipe_proc)

    # ── command building (for logging) ────────────────────────────────────────

    def build_cmd(self) -> list[str]:
        ffmpeg = self.find_tool("ffmpeg_path", "ffmpeg")
        return [
            ffmpeg, "-y",
            "-f", "yuv4mpegpipe", "-i", "pipe:0",
            "-i", self.input_path,
            "-map", "0:v:0",
            "-map", "1:a?", "-map", "1:s?", "-map", "1:t?",
            "-map_metadata", "1", "-map_chapters", "1",
            "-c:v:0", self.codec,
            *self._quality_args(),
            "-c:a", "copy", "-c:s", "copy", "-c:t", "copy",
            "-progress", "pipe:1",
            self.output_path,
        ]

    # ── execution ─────────────────────────────────────────────────────────────

    def run(
        self,
        progress_cb: Callable[[float], None] | None = None,
        log_cb: Callable[[str], None] | None = None,
    ) -> None:
        self._raise_if_cancelled()
        from src.processors.planned import prepare
        prepare(self)
        from src.processors.dolby_vision import reject_unmanaged_vision
        reject_unmanaged_vision(self)
        tmp_dir = tempfile.mkdtemp(prefix="film_vs_")
        log_file = None
        try:
            vpy_path = self._generate_vpy(tmp_dir)
            vspipe = self.find_tool("vspipe_path", "vspipe")
            from src.processors.planned import colour_command, track_flags_command
            ffmpeg_cmd = track_flags_command(self, colour_command(self, self.build_cmd()))

            vspipe_cmd = [vspipe, "-c", "y4m", vpy_path, "-"]
            if self.preview_start >= 0:
                fps = self._get_fps()
                if fps > 0:
                    start_f = int(self.preview_start * fps)
                    end_f = max(start_f, int((self.preview_start + self.preview_duration) * fps) - 1)
                    vspipe_cmd += ["--start", str(start_f), "--end", str(end_f)]
                    source_index = ffmpeg_cmd.index(self.input_path) - 1
                    ffmpeg_cmd[source_index:source_index] = ["-ss", str(start_f / fps)]
                    # Discard copied audio preroll instead of shifting the zero-based Y4M video.
                    ffmpeg_cmd[-1:-1] = ["-ss", "0", "-t", str((end_f - start_f + 1) / fps)]

            if log_cb:
                log_cb("VSPIPE: " + " ".join(vspipe_cmd))
                log_cb("FFMPEG: " + " ".join(ffmpeg_cmd))

            log_path = os.path.join(tmp_dir, "vspipe.log")
            log_file = open(log_path, "w", encoding="utf-8", errors="replace")

            self._raise_if_cancelled()
            self._vspipe_proc = subprocess.Popen(
                vspipe_cmd,
                stdout=subprocess.PIPE,
                stderr=log_file,
                creationflags=_NO_WINDOW,
            )
            self._raise_if_cancelled()
            self._proc = subprocess.Popen(
                ffmpeg_cmd,
                stdin=self._vspipe_proc.stdout,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                creationflags=_NO_WINDOW,
            )
            self._raise_if_cancelled()
            # Let ffmpeg manage reading; close our copy so ffmpeg gets EOF on vspipe exit
            self._vspipe_proc.stdout.close()

            for line in self._proc.stdout:
                line = line.rstrip("\n")
                if log_cb:
                    log_cb(line)
                if progress_cb:
                    pct = self._parse_progress(line)
                    if pct is not None:
                        progress_cb(pct)
                if self._cancelled:
                    self._proc.terminate()
                    self._vspipe_proc.terminate()
                    break

            self._proc.wait()
            self._vspipe_proc.wait()
            rc = self._proc.returncode
            vs_rc = self._vspipe_proc.returncode
            self._proc = None
            self._vspipe_proc = None

            if self._cancelled:
                raise ProcessorCancelled("已取消")
            if vs_rc not in (0, None):
                log_file.flush()
                detail = Path(log_path).read_text(encoding="utf-8", errors="replace")[-3000:]
                raise RuntimeError(f"VapourSynth 退出码 {vs_rc}：\n{detail}")
            if rc not in (0, None):
                raise RuntimeError(f"FFmpeg 退出码 {rc}")

        finally:
            self._stop_pipeline()
            if log_file:
                log_file.close()
            shutil.rmtree(tmp_dir, ignore_errors=True)
        from src.processors.planned import finalize_clip
        finalize_clip(self)

    def cancel(self) -> None:
        self._cancelled = True
        if self._proc and self._proc.poll() is None:
            self._proc.terminate()
        if self._vspipe_proc and self._vspipe_proc.poll() is None:
            self._vspipe_proc.terminate()

    def _parse_progress(self, line: str) -> float | None:
        m = _FFMPEG_TIME_RE.search(line)
        if m:
            dur_us = (
                self.preview_duration * 1_000_000
                if self.preview_start >= 0
                else self._duration_us
            )
            if dur_us > 0:
                return min(int(m.group(1)) / dur_us * 100, 100.0)
        return None
