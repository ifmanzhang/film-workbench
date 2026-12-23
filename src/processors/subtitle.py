from __future__ import annotations
import os
import re
import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path

from src.processors.base import BaseProcessor
from src.processors.registry import register, BuildContext

_MKV_PROGRESS_RE = re.compile(r"#GUI#progress\s+(\d+)%")
_FFMPEG_TIME_RE = re.compile(r"out_time_ms=(\d+)")


@dataclass
class SubtitleTrack:
    path: str
    language: str = "und"        # BCP-47 / ISO 639-2, e.g. "chi", "eng"
    track_name: str = ""
    is_default: bool = False
    is_forced: bool = False


class SoftSubtitleMerge(BaseProcessor):
    """Add subtitle tracks to an MKV using mkvmerge (no re-encode, no quality loss)."""

    def __init__(
        self,
        input_path: str,
        subtitle_tracks: list[SubtitleTrack],
        output_path: str = "",
    ) -> None:
        super().__init__()
        self.input_path = input_path
        self.subtitle_tracks = subtitle_tracks
        self.output_path = output_path

    def build_cmd(self) -> list[str]:
        mkvmerge = self.find_tool("mkvmerge_path", "mkvmerge")
        cmd = [mkvmerge, "--gui-mode", "-o", self.output_path, self.input_path]
        for track in self.subtitle_tracks:
            cmd += ["--language", f"0:{track.language}"]
            if track.track_name:
                cmd += ["--track-name", f"0:{track.track_name}"]
            cmd += ["--default-track", f"0:{'yes' if track.is_default else 'no'}"]
            cmd += ["--forced-track", f"0:{'yes' if track.is_forced else 'no'}"]
            cmd.append(track.path)
        return cmd

    def _parse_progress(self, line: str) -> float | None:
        m = _MKV_PROGRESS_RE.search(line)
        return float(m.group(1)) if m else None


class HardSubtitleBurn(BaseProcessor):
    """Burn subtitle into video using FFmpeg subtitles filter (.srt or .ass only)."""

    video_reencode = True

    def __init__(
        self,
        input_path: str,
        subtitle_path: str,
        output_path: str = "",
        video_codec: str = "hevc_nvenc",
        cq: int = 26,
        extra_vf: str = "",
        duration_sec: float = 0.0,
    ) -> None:
        super().__init__()
        self.input_path = input_path
        self.subtitle_path = subtitle_path
        self.output_path = output_path
        self.video_codec = video_codec
        self.cq = cq
        self.extra_vf = extra_vf
        self.duration_sec = duration_sec
        self._duration_us = int(duration_sec * 1_000_000) if duration_sec > 0 else 0
        self._tmp_sub: str | None = None  # temp copy path, cleaned up after run

    def build_cmd(self) -> list[str]:
        ffmpeg = self.find_tool("ffmpeg_path", "ffmpeg")
        sub_path = self._tmp_sub or self.subtitle_path
        sub_filter = f"subtitles=filename={_escape_path(sub_path)}"
        vf = f"{self.extra_vf},{sub_filter}" if self.extra_vf else sub_filter
        # diagnostic for tests / logs — easy to grep
        self._last_vf = vf

        cmd = [
            ffmpeg, "-y",
            "-i", self.input_path,
            "-map", "0", "-map", "-0:d?", "-map_metadata", "0", "-map_chapters", "0",
            "-vf", vf,
            "-c:v:0", self.video_codec,
        ]
        from src.services.processing_plan import quality_args
        cmd += quality_args(self.video_codec, self.cq)
        cmd += ["-c:a", "copy", "-c:s", "copy", "-c:t", "copy",
                "-progress", "pipe:1",
                self.output_path]
        return cmd

    def run(self, progress_cb=None, log_cb=None) -> None:
        self._prepare_subtitle_copy()
        super().run(progress_cb=progress_cb, log_cb=log_cb)

    def _prepare_subtitle_copy(self) -> None:
        if self._tmp_sub:
            return
        from src.services.subtitle_timing import timing_for_track, retime_subtitle, TEXT_EXTENSIONS
        plan = getattr(self, "processing_plan", None)
        params = plan.parameters() if plan else {}
        timing = timing_for_track(params, (params.get("tracks") or [{}])[0])
        if timing.active or Path(self.subtitle_path).suffix.lower() in TEXT_EXTENSIONS:
            from src.services.file_fingerprint import ensure_auxiliary_sources_unchanged
            params = plan.parameters() if plan else {}
            ensure_auxiliary_sources_unchanged(params)
            fd, temporary = tempfile.mkstemp(prefix="film_sub_burn_", suffix=Path(self.subtitle_path).suffix.lower())
            os.close(fd)
            self._tmp_sub = temporary
            try:
                encoding = (params.get("tracks") or [{}])[0].get("encoding", "auto")
                prepared = retime_subtitle(self.subtitle_path, Path(temporary), timing, encoding)
                if prepared != temporary:
                    shutil.copy2(prepared, temporary)
            except Exception:
                self.cleanup()
                raise
            return
        sub_path = _safe_sub_path(self.subtitle_path)
        if sub_path != self.subtitle_path:
            self._tmp_sub = sub_path

    def cleanup(self) -> None:
        if self._tmp_sub:
            try:
                Path(self._tmp_sub).unlink(missing_ok=True)
            except Exception:
                pass
            self._tmp_sub = None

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


def _safe_sub_path(path: str) -> str:
    """Return a copy of the subtitle file at a path with no special characters.

    FFmpeg's filtergraph parser misreads brackets (e.g. [ABR]) and spaces
    in subtitle paths even inside single-quoted strings.  Copying to a plain
    temp path eliminates the problem.
    """
    if not any(c in path for c in " []()"):
        return path
    src = Path(path)
    if not src.is_file():
        return path
    ext = src.suffix.lower() or ".ass"
    fd, temp_path = tempfile.mkstemp(prefix="film_sub_burn_", suffix=ext)
    os.close(fd)
    dst = Path(temp_path)
    try:
        shutil.copy2(src, dst)
        return str(dst)
    except Exception:
        try:
            dst.unlink(missing_ok=True)
        except OSError:
            pass
        return path


def _escape_path(path: str) -> str:
    """Escape a path for FFmpeg's subtitles=filename= option.

    Single quotes do NOT work — FFmpeg's filtergraph av_get_token strips them
    before the per-filter process_options layer parses ``key=value``, so the
    colon in a Windows drive letter ends up as an option separator.

    The colon must be escaped with ``\\\\:`` (Python raw ``r"\\\\:"`` → ``\\:``
    in the actual string → ``\\:`` after filtergraph unescape → ``:`` after
    process_options unescape).
    """
    fwd = path.replace("\\", "/")
    return fwd.replace(":", r"\\:")


@register("subtitle")
def _build_subtitle(ctx: BuildContext) -> BaseProcessor:
    p = ctx.params
    tracks = p.get("tracks", [])
    if not tracks:
        from src.services.embedded_subtitles import adjustments_for
        if p.get("mode", "soft") == "soft" and adjustments_for(p, ctx.input_path):
            from src.processors.remux_mkv import RemuxMkv
            return RemuxMkv(ctx.input_path)
        raise ValueError("请先添加字幕文件。")
    mode = p.get("mode", "soft")
    if mode == "soft":
        sub_tracks = [
            SubtitleTrack(
                path=t["path"],
                language=t.get("language", "und"),
                track_name=t.get("track_name", ""),
                is_default=bool(t.get("is_default", False)),
                is_forced=bool(t.get("is_forced", False)),
            )
            for t in tracks
        ]
        return SoftSubtitleMerge(ctx.input_path, sub_tracks)
    return HardSubtitleBurn(
        input_path=ctx.input_path,
        subtitle_path=tracks[0]["path"],
        video_codec=p.get("codec", "hevc_nvenc"),
        cq=int(p.get("cq", 26)),
        duration_sec=ctx.duration_sec,
    )
