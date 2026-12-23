from __future__ import annotations
import re
from contextlib import contextmanager
from pathlib import Path

from src.processors.base import BaseProcessor, ProcessorCancelled
from src.processors.registry import register, BuildContext
from src.services.bluray_source import resolve_playlist_path
from src.services.mpls_parser import MplsInfo

_MKV_PROGRESS_RE = re.compile(r"#GUI#progress\s+(\d+)%")


class RemuxBluray(BaseProcessor):
    """Remux a Blu-ray playlist (BDMV folder or mounted ISO) to MKV.

    Uses mkvmerge with:
    - The .mpls playlist as the source so in/out times and track maps are honored
    - Chapters imported by mkvmerge's native Blu-ray playlist reader
    - --no-global-tags to skip disc-level metadata noise

    Only unencrypted sources are supported.
    """

    def __init__(
        self,
        bdmv_dir: str,
        playlist: MplsInfo,
        output_path: str = "",
        iso_path: str = "",      # if set, will auto-mount/unmount
    ) -> None:
        super().__init__()
        self.bdmv_dir = bdmv_dir
        self.playlist = playlist
        self.output_path = output_path
        self.iso_path = iso_path
        self._mounted_drive: str = ""

    def build_cmd(self) -> list[str]:
        mkvmerge = self.find_tool("mkvmerge_path", "mkvmerge")
        bdmv = Path(self.bdmv_dir)

        stream_dir = bdmv / "BDMV" / "STREAM"
        if not stream_dir.is_dir():
            stream_dir = bdmv / "STREAM"

        playlist_path = resolve_playlist_path(bdmv, self.playlist)
        if not playlist_path.is_file():
            raise RuntimeError(f"播放列表文件不存在：{playlist_path}")

        if not self.playlist.clip_items:
            raise RuntimeError(
                f"播放列表 {playlist_path.name} 未包含任何片段。"
            )

        clip_paths = [(clip, stream_dir / clip) for clip in self.playlist.clip_items]
        missing_clips = list(dict.fromkeys(
            clip for clip, path in clip_paths if not path.is_file()
        ))
        if missing_clips:
            raise RuntimeError(
                f"播放列表 {playlist_path.name} 缺少片段文件：\n"
                + "\n".join(missing_clips)
            )

        # Native MPLS input preserves PlayItem in/out times, seamless branching,
        # track mappings and chapters. Input-scoped options must precede it.
        return [
            mkvmerge,
            "--gui-mode",
            "-o",
            self.output_path,
            "--no-global-tags",
            str(playlist_path),
        ]

    def run(self, progress_cb=None, log_cb=None) -> None:
        self._raise_if_cancelled()
        if self.iso_path:
            from src.services.iso_mounter import IsoMountCancelled

            try:
                with self._mount_iso():
                    super().run(progress_cb, log_cb)
            except IsoMountCancelled as exc:
                raise ProcessorCancelled("已取消") from exc
        else:
            super().run(progress_cb, log_cb)
        from src.services.media_probe import probe_media, ffprobe_for
        info = probe_media(self.output_path, ffprobe_for(self.find_tool("ffmpeg_path", "ffmpeg")),
                           cancel_cb=lambda: self._cancelled, cached=False)
        duration = float(info.get("format", {}).get("duration") or 0)
        if abs(duration - self.playlist.duration_sec) > max(1.0, self.playlist.duration_sec * .01):
            raise ValueError("Blu-ray output duration does not match the selected playlist")
        if not any(s.get("codec_type") == "video" for s in info.get("streams", [])):
            raise ValueError("Blu-ray output contains no video")

    @contextmanager
    def _mount_iso(self):
        from src.services.iso_mounter import mounted_iso

        with mounted_iso(
            self.iso_path,
            cancel_cb=lambda: self._cancelled,
        ) as session:
            self._mounted_drive = session.drive_letter
            # Update bdmv_dir to point to the active mount, which may have a
            # different drive letter than it did during playlist selection.
            self.bdmv_dir = session.bdmv_root
            try:
                yield
            finally:
                self._mounted_drive = ""

    def _parse_progress(self, line: str) -> float | None:
        m = _MKV_PROGRESS_RE.search(line)
        return float(m.group(1)) if m else None


@register("remux_bluray")
def _build_remux_bluray(ctx: BuildContext) -> "RemuxBluray":
    """构造蓝光 Remux 处理器。

    要求 ``ctx.params`` 已包含：
    - ``bdmv_dir``: BDMV 根目录，或 ``iso_path``: 无加密 ISO 镜像
    - ``selected_playlist``: UI 选定的 MplsInfo，或任务快照中的对应字典

    Playlist 选择是 UI 交互，dispatch 层在调用 ``build_processor`` 之前完成。
    """
    p = ctx.params
    bdmv_dir = p.get("bdmv_dir", "")
    iso_path = p.get("iso_path", "")
    selected = p.get("selected_playlist")
    if isinstance(selected, dict):
        selected = MplsInfo(**selected)
    if not bdmv_dir and not iso_path:
        raise ValueError("请填入 BDMV 目录或 ISO 镜像路径。")
    if selected is None:
        raise ValueError("未选择播放列表。")
    return RemuxBluray(bdmv_dir=bdmv_dir, playlist=selected, iso_path=iso_path)
