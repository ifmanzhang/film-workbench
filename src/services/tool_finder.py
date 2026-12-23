from __future__ import annotations
import shutil
import subprocess
import sys
import tempfile
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

_NO_WINDOW = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0


@dataclass
class ToolStatus:
    ffmpeg: str = ""
    mkvmerge: str = ""
    mkvpropedit: str = ""
    ffmpeg_ok: bool = False
    mkvmerge_ok: bool = False
    mkvpropedit_ok: bool = False
    av1_nvenc_available: bool = False
    av1_nvenc_tested: bool = False
    # FFmpeg OpenCL (nlmeans_opencl)
    nlmeans_opencl_ok: bool = False
    nlmeans_opencl_tested: bool = False
    # VapourSynth
    vspipe_path: str = ""
    vspipe_ok: bool = False
    vs_source_filter: str = ""   # "lsmas.LWLibavSource" | "ffms2.Source" | ""
    vs_bm3d_ok: bool = False
    vs_bm3dcuda_ok: bool = False
    vs_knlm_ok: bool = False
    vs_mv_ok: bool = False
    errors: list[str] = field(default_factory=list)


def _find_tool(name: str, hint: str = "") -> str:
    if hint and Path(hint).is_file():
        return hint
    found = shutil.which(name)
    return found or ""


def _check_tool_version(path: str, flag: str = "-version") -> bool:
    if not path:
        return False
    try:
        result = subprocess.run(
            [path, flag],
            capture_output=True,
            timeout=10,
            creationflags=_NO_WINDOW,
        )
        return result.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def probe_av1_nvenc(ffmpeg_path: str) -> bool:
    if not ffmpeg_path:
        return False
    try:
        result = subprocess.run(
            [ffmpeg_path,
             "-f", "lavfi", "-i", "testsrc2=size=256x256:rate=24",
             "-t", "1", "-vf", "format=yuv420p",
             "-c:v", "av1_nvenc", "-rc", "vbr", "-cq", "28",
             "-f", "null", "-"],
            capture_output=True, timeout=30,
            creationflags=_NO_WINDOW,
        )
        return result.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def probe_nlmeans_opencl(ffmpeg_path: str) -> bool:
    """Test if OpenCL is available and nlmeans_opencl filter works."""
    if not ffmpeg_path:
        return False
    try:
        result = subprocess.run(
            [ffmpeg_path,
             "-init_hw_device", "opencl=ocl:0.0",
             "-filter_hw_device", "ocl",
             "-f", "lavfi", "-i", "testsrc2=size=64x64:rate=1",
             "-t", "1",
             "-vf", "format=yuv420p,hwupload,nlmeans_opencl,hwdownload,format=yuv420p",
             "-f", "null", "-"],
            capture_output=True, timeout=20,
            creationflags=_NO_WINDOW,
        )
        return result.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


# Minimal .vpy scripts to test each VS plugin.
# Each script must call set_output() — vspipe --info requires an output node.
# Use std.BlankClip() to avoid loading any video file.
_B = "import vapoursynth as vs\ncore = vs.core\n"
_OUT = "\ncore.std.BlankClip().set_output()\n"
_PLUGIN_PROBES: dict[str, str] = {
    "lsmas":    _B + "_ = core.lsmas.LWLibavSource"    + _OUT,
    "ffms2":    _B + "_ = core.ffms2.Source"            + _OUT,
    "bm3d":     _B + "_ = core.bm3d.Basic"              + _OUT,
    "bm3dcuda": _B + "_ = core.bm3dcuda.BM3D"            + _OUT,
    "knlm":     _B + "_ = core.knlm.KNLMeansCL"         + _OUT,
    "mv":       _B + "_ = core.mv.Super"                 + _OUT,
}


def _run_vpy_probe(vspipe: str, script: str, tmp_dir: str) -> bool:
    """Write script to a temp .vpy, run vspipe to check for errors."""
    vpy = os.path.join(tmp_dir, "probe.vpy")
    try:
        with open(vpy, "w", encoding="utf-8") as f:
            f.write(script)
        # vspipe just attribute-access, no output — but needs at least one frame
        # Use --info flag to avoid actual output
        r = subprocess.run(
            [vspipe, "--info", vpy, "-"],
            capture_output=True, timeout=15,
            creationflags=_NO_WINDOW,
        )
        return r.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def probe_vspipe(
    vspipe_path: str,
    cancel_cb: Callable[[], bool] | None = None,
) -> tuple[bool, str, dict[str, bool]]:
    """Probe vspipe availability and VS plugins.

    Returns (vspipe_ok, vs_source_filter, plugin_results).
    plugin_results keys: bm3d, vbm3d, knlm, mv.
    """
    if not vspipe_path or not Path(vspipe_path).is_file():
        return False, "", {}
    if cancel_cb and cancel_cb():
        return False, "", {}

    # Quick sanity check
    try:
        r = subprocess.run([vspipe_path, "--version"], capture_output=True, timeout=10,
                           creationflags=_NO_WINDOW)
        if r.returncode != 0:
            return False, "", {}
    except (OSError, subprocess.TimeoutExpired):
        return False, "", {}

    tmp_dir = tempfile.mkdtemp(prefix="film_vsprobe_")
    try:
        if cancel_cb and cancel_cb():
            return True, "", {}
        # Probe source filters (lsmas preferred over ffms2)
        source_filter = ""
        if _run_vpy_probe(vspipe_path, _PLUGIN_PROBES["lsmas"], tmp_dir):
            source_filter = "lsmas.LWLibavSource"
        elif not (cancel_cb and cancel_cb()) and _run_vpy_probe(
            vspipe_path, _PLUGIN_PROBES["ffms2"], tmp_dir
        ):
            source_filter = "ffms2.Source"

        plugins: dict[str, bool] = {}
        for name in ("bm3d", "bm3dcuda", "knlm", "mv"):
            if cancel_cb and cancel_cb():
                break
            plugins[name] = _run_vpy_probe(
                vspipe_path, _PLUGIN_PROBES[name], tmp_dir
            )
        return True, source_filter, plugins
    finally:
        import shutil as _sh
        _sh.rmtree(tmp_dir, ignore_errors=True)


def detect_tools(
    ffmpeg_hint: str = "",
    mkvmerge_hint: str = "",
    mkvpropedit_hint: str = "",
    vspipe_hint: str = "",
    test_av1: bool = True,
    test_opencl: bool = True,
    test_vs: bool = True,
    cancel_cb: Callable[[], bool] | None = None,
) -> ToolStatus:
    status = ToolStatus()

    def stopped() -> bool:
        return bool(cancel_cb and cancel_cb())

    if stopped():
        return status

    status.ffmpeg = _find_tool("ffmpeg", ffmpeg_hint)
    status.mkvmerge = _find_tool("mkvmerge", mkvmerge_hint)
    status.mkvpropedit = _find_tool("mkvpropedit", mkvpropedit_hint)

    status.ffmpeg_ok = _check_tool_version(status.ffmpeg)
    if not status.ffmpeg_ok and status.ffmpeg:
        status.errors.append(f"ffmpeg 路径存在但无法运行：{status.ffmpeg}")
    elif not status.ffmpeg:
        status.errors.append("未找到 ffmpeg，请在设置中指定路径")
    if stopped():
        return status

    status.mkvmerge_ok = _check_tool_version(status.mkvmerge, "--version")
    if not status.mkvmerge_ok:
        status.errors.append("未找到 mkvmerge，请安装 MKVToolNix")
    if stopped():
        return status

    status.mkvpropedit_ok = _check_tool_version(status.mkvpropedit, "--version")
    if not status.mkvpropedit_ok:
        status.errors.append("未找到 mkvpropedit，请安装 MKVToolNix")
    if stopped():
        return status

    if status.ffmpeg_ok:
        if test_av1:
            status.av1_nvenc_available = probe_av1_nvenc(status.ffmpeg)
            status.av1_nvenc_tested = True
            if stopped():
                return status
        if test_opencl:
            status.nlmeans_opencl_ok = probe_nlmeans_opencl(status.ffmpeg)
            status.nlmeans_opencl_tested = True
            if stopped():
                return status

    # VapourSynth
    if test_vs:
        vspipe = _find_tool("vspipe", vspipe_hint)
        if vspipe:
            ok, src_filter, plugins = probe_vspipe(vspipe, cancel_cb=cancel_cb)
            if stopped():
                return status
            status.vspipe_path = vspipe
            status.vspipe_ok = ok
            status.vs_source_filter = src_filter
            status.vs_bm3d_ok     = plugins.get("bm3d",     False)
            status.vs_bm3dcuda_ok = plugins.get("bm3dcuda", False)
            status.vs_knlm_ok     = plugins.get("knlm",     False)
            status.vs_mv_ok    = plugins.get("mv",    False)

    return status


def status_label(status: ToolStatus) -> str:
    ok = "✓"
    ng = "✗"
    parts = [
        "FFmpeg " + (ok if status.ffmpeg_ok else ng),
        "MKVToolNix " + (ok if status.mkvmerge_ok else ng),
    ]
    if status.av1_nvenc_tested:
        parts.append("AV1 " + (ok if status.av1_nvenc_available else ng))
    if status.nlmeans_opencl_tested:
        parts.append("OpenCL " + (ok if status.nlmeans_opencl_ok else ng))
    if status.vspipe_ok:
        parts.append("VapourSynth " + ok)
    return "  |  ".join(parts)
