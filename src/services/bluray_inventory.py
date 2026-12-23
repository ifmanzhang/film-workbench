"""Read-only playlist inventory in the canonical order of the resulting MKV."""
from __future__ import annotations

import copy
import json
import subprocess
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace

from src.services.bluray_source import resolve_playlist_path
from src.services.file_fingerprint import fingerprint
from src.services.media_probe import probe_media
from src.services.mpls_parser import MplsInfo, parse_mpls
from src.services.subprocess_runner import run_command


def inspect_playlist(params, ffprobe, mkvmerge, *, cancel_cb=None):
    selected = params.get("selected_playlist")
    if isinstance(selected, dict):
        selected = MplsInfo(**selected)
    if not selected:
        raise ValueError("请先选择蓝光播放列表")
    iso = params.get("iso_path")
    if iso:
        from src.services.iso_mounter import mounted_iso
        mount = mounted_iso(iso, cancel_cb=cancel_cb)
    else:
        mount = nullcontext(SimpleNamespace(bdmv_root=params.get("bdmv_dir", "")))
    with mount as session:
        root = Path(session.bdmv_root).resolve()
        playlist_path = resolve_playlist_path(root, selected).resolve()
        if not playlist_path.is_relative_to(root):
            raise ValueError("播放列表不属于当前蓝光来源")
        current = parse_mpls(playlist_path)
        if not current or current.clip_items != selected.clip_items or abs(current.duration_sec - selected.duration_sec) > .001:
            raise ValueError("播放列表已改变，请重新选择")
        stream_dir = playlist_path.parent.parent / "STREAM"
        files = [stream_dir / clip for clip in dict.fromkeys(current.clip_items)]
        if not files or any(not path.is_file() or not path.resolve().is_relative_to(root) for path in files):
            raise ValueError("蓝光播放列表缺少片段文件")
        result = run_command([mkvmerge, "-J", str(playlist_path)], timeout=60,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), cancel_cb=cancel_cb)
        if result.returncode not in (0, 1):
            raise ValueError("无法读取蓝光轨道；请确认来源未加密")
        identified = json.loads(result.stdout)
        if identified.get("errors"):
            raise ValueError("; ".join(identified["errors"]))
        if not identified.get("container", {}).get("recognized") or not identified.get("container", {}).get("supported"):
            raise ValueError("蓝光结构无法识别，请保留完整的索引与播放列表结构")
        first = probe_media(str(files[0]), ffprobe, cancel_cb=cancel_cb)
        source_tracks = first.get("streams", [])
        positions, tracks = {}, []
        for track in identified.get("tracks", []):
            kind, properties = track["type"], track.get("properties", {})
            candidates = [s for s in source_tracks if s.get("codec_type") == kind]
            ordinal = positions.get(kind, 0)
            positions[kind] = ordinal + 1
            stream_id = properties.get("stream_id")
            matched = next((s for s in candidates if stream_id is not None and int(str(s.get("id", "-1")), 0) == stream_id), None)
            if matched is None:
                if ordinal >= len(candidates):
                    raise ValueError("无法确认播放列表轨道映射")
                matched = candidates[ordinal]
            item = copy.deepcopy(matched)
            item["index"] = len(tracks)
            tags = item.setdefault("tags", {})
            if properties.get("language"):
                tags["language"] = properties["language"]
            if properties.get("track_name"):
                tags["title"] = properties["track_name"]
            tracks.append(item)
        if not any(track["codec_type"] == "video" for track in tracks):
            raise ValueError("播放列表没有可识别的视频轨道")
        metadata = [playlist_path.parent.parent / name for name in ("index.bdmv", "MovieObject.bdmv")]
        metadata += [playlist_path.parent.parent / "CLIPINF" / (path.stem + ".clpi") for path in files]
        signatures = {str(path): fingerprint(str(path)) for path in (
            [Path(iso)] if iso else [playlist_path, *files, *(p for p in metadata if p.is_file())])}
        info = {"streams": tracks, "format": {"duration": str(current.duration_sec)},
                "chapters": [{} for _ in range(sum(c.get("num_entries", 0) for c in identified.get("chapters", [])))]}
        return info, signatures, sum(path.stat().st_size for path in files)
