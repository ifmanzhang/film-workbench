"""Read-only per-file preflight; no database or destination writes."""
from __future__ import annotations

import copy
import shutil
from dataclasses import dataclass, field
from pathlib import Path

from src.services.file_fingerprint import fingerprint
from src.services.media_probe import probe_media
from src.services.output_naming import resolve_output_dir, resolve_output_stem, sanitize_stem
from src.services.processing_plan import compile_plan, colour_kind, target_dimensions, video_stream
from src.services.subtitle_params import resolve_subtitle_folder_tracks
from src.services.subprocess_runner import CommandCancelled
from src.services.track_plan import resolve_tracks


@dataclass
class PreflightItem:
    media_id: int
    source: str
    operation: str
    params: dict
    destination: str = ""
    changes: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    estimated_bytes: int = 0
    free_bytes: int = 0


def subtitle_fonts(path: str, encoding="auto") -> set[str]:
    if Path(path).suffix.lower() not in {".ass", ".ssa"}:
        return set()
    from src.services.subtitle_text import load_subtitle
    import re
    subtitles = load_subtitle(path, encoding).subtitles
    used = {event.style for event in subtitles}
    families = {style.fontname.lstrip("@") for name, style in subtitles.styles.items() if name in used}
    for event in subtitles:
        families.update(font.lstrip("@") for font in re.findall(r"\\fn([^\\}]+)", event.text))
    return families


def inspect_file(row: dict, operation: str, params: dict, ffprobe: str, *, output_root="", fonts=(), mkvmerge="mkvmerge",
                 cancel_cb=None, probe=probe_media, disk_usage=shutil.disk_usage, subtitle_index=None) -> PreflightItem:
    item = PreflightItem(row["id"], row["path"], operation, copy.deepcopy(params))
    try:
        if cancel_cb and cancel_cb():
            raise CommandCancelled("预检查已取消")
        p = item.params
        bluray = operation == "remux_bluray"
        if bluray:
            from src.services.bluray_source import source_path_from_params
            item.source = source_path_from_params(p)
        path = Path(item.source)
        if not path.is_file() and not (bluray and path.is_dir()):
            raise ValueError("源文件不存在或不可读取")
        if p.get("subtitle_folder") or p.get("subtitle_overrides"):
            p = resolve_subtitle_folder_tracks(p, item.source, index=subtitle_index)
            if not p.get("tracks"):
                item.warnings.append("未匹配到外部字幕")
        item.params = p
        plan = compile_plan(operation, p)
        item.params = p = plan.parameters()
        if bluray:
            from src.services.bluray_inventory import inspect_playlist
            info, p["_bluray_fingerprints"], source_size = inspect_playlist(p, ffprobe, mkvmerge, cancel_cb=cancel_cb)
            item.changes.append("播放列表 " + Path(p["selected_playlist"]["playlist_path"]).stem)
        else:
            info = probe(item.source, ffprobe, cancel_cb=cancel_cb)
            source_size = path.stat().st_size
        item.errors += plan.source_errors(info)
        from src.services.embedded_subtitles import adjustments_for
        from src.services.subtitle_timing import parse_timing, timing_for_track, timing_summary
        embedded = adjustments_for(p, item.source, info)
        for record in embedded:
            item.changes.append(f"内嵌字幕 #{record['stream_index']}：{timing_summary(parse_timing(record['timing']))}")
        from src.services.file_fingerprint import ensure_auxiliary_sources_unchanged
        ensure_auxiliary_sources_unchanged(p)
        if operation == "subtitle" and not p.get("tracks") and not embedded:
            item.errors.append("字幕任务没有可用字幕")
        if p.get("mode") == "hard" and len(p.get("tracks", [])) != 1:
            item.errors.append("硬字幕必须明确选择一个字幕文件")
        tracks = resolve_tracks(info, p)
        if p.get("require_subtitles") and not any(t["codec_type"] == "subtitle" for t in tracks) and p.get("mode") != "hard":
            item.warnings.append("输出没有字幕，需要确认")
        signatures = {}
        for sub in p.get("tracks", []):
            subpath = sub["path"]
            item.changes.append("外部字幕：" + Path(subpath).name)
            effective = timing_for_track(p, sub)
            if effective.active:
                item.changes.append(Path(subpath).name + "：" + timing_summary(effective))
            signatures[subpath] = fingerprint(subpath)
            from src.services.subtitle_text import TEXT_EXTENSIONS, load_subtitle
            if Path(subpath).suffix.lower() in TEXT_EXTENSIONS:
                encoding = load_subtitle(subpath, sub.get("encoding", "auto")).encoding
                sub["encoding"] = encoding
                item.changes.append("字幕字符编码：" + encoding.upper())
            required = subtitle_fonts(subpath, sub.get("encoding", "auto"))
            available = {str(font).lstrip("@").casefold() for font in fonts}
            missing = {font for font in required if font.casefold() not in available}
            if missing:
                item.warnings.append("字体需确认：" + "、".join(sorted(missing)))
            if required and p.get("mode", "soft") == "soft":
                item.warnings.append("ASS 在目标播放器上的字体显示需实机确认")
        p["_subtitle_fingerprints"] = signatures
        if not bluray:
            p["_preflight_fingerprint"] = fingerprint(item.source)
        source_video = video_stream(info)
        if "resize" in plan.stages and source_video:
            before = (source_video["width"], source_video["height"])
            after = target_dimensions(p.get("resolution", "1920:1080"), before, p.get("only_downscale", False))
            item.changes.append(f"画面 {before[0]}x{before[1]} → {after[0]}x{after[1]}")
        elif plan.reencode:
            item.changes.append("视频重新编码")
        else:
            item.changes.append("视频无损保留")
        item.changes += [f"音频 {sum(t['codec_type'] == 'audio' for t in tracks)} 轨",
                         f"字幕 {sum(t['codec_type'] == 'subtitle' for t in tracks)} 轨"]
        timing = parse_timing(p.get("subtitle_timing"))
        if timing.active and any("timing" not in sub for sub in p.get("tracks", [])):
            values = p["subtitle_timing"]
            if timing.ratio != 1 and "fps_in" in values:
                item.changes.append(f"外部字幕帧率 {values['fps_in']} → {values['fps_out']}")
            if timing.offset_ms:
                item.changes.append(f"外部字幕偏移 {timing.offset_ms:+d} ms")
        if p.get("track_rules") or p.get("default_audio_lang") or p.get("default_subtitle_lang"):
            item.changes.append("调整轨道顺序 / 元数据 / 默认标记")
        if p.get("audio_mode") == "aac_stereo":
            item.changes.append("音频转换为 AAC 双声道")
        kind = colour_kind(info)
        if kind != "sdr":
            item.changes.append(f"{kind.upper()} → {'SDR' if p.get('hdr_mode') == 'sdr' else '保留'}")
            item.warnings.append("HDR / Dolby Vision 显示需目标播放器实机确认")
        if plan.output_mode == "in_place":
            if path.suffix.lower() != ".mkv":
                item.errors.append("默认轨道原地修改仅支持 MKV")
            item.destination = item.source
            item.warnings.append("此任务会原地修改默认轨道标记")
            return item
        directory = Path(resolve_output_dir(operation, p, item.source, row.get("title"), global_output_dir=output_root))
        if p.get("preview_start", -1) >= 0:
            directory /= "preview"
            if p["preview_start"] >= float(info.get("format", {}).get("duration") or 0):
                item.errors.append("片段起点超出媒体时长")
            if not plan.reencode:
                item.warnings.append("无损片段的起点受关键帧限制")
        stem = resolve_output_stem(p, row.get("title")) or sanitize_stem(path.stem)
        item.destination = str(directory / (stem + ".mkv"))
        if Path(item.destination).resolve() == path.resolve():
            item.errors.append("输出路径不能覆盖源文件")
        if Path(item.destination).exists():
            item.warnings.append("已有同名输出，将自动增加编号")
        ancestor = directory.resolve()
        while not ancestor.exists() and ancestor != ancestor.parent:
            ancestor = ancestor.parent
        if not ancestor.is_dir():
            item.errors.append("输出目录被同名文件占用")
        item.free_bytes = disk_usage(ancestor).free
        # Conservative working-space allowance, not an encoded-size prediction.
        factor = 5 if kind == "dv" and plan.reencode else 3 if plan.reencode else 2
        if p.get("preview_start", -1) >= 0:
            seconds = float(info.get("format", {}).get("duration") or 0)
            fraction = min(1, (float(p.get("preview_duration", 30)) + 30) / max(1, seconds))
            source_size *= fraction
        item.estimated_bytes = int(source_size * factor + 64 * 1024 * 1024)
        if item.free_bytes < item.estimated_bytes:
            item.errors.append("输出盘可用空间不足（含临时文件预留）")
        p["_job_output"] = {"directory": str(directory), "stem": stem}
    except CommandCancelled:
        raise
    except Exception as exc:
        item.errors.append(str(exc))
    item.warnings = list(dict.fromkeys(item.warnings))
    return item


def inspect_batch(rows, operation, params, ffprobe, *, progress_cb=None, **kwargs):
    if params.get("subtitle_folder"):
        from src.services.subtitle_matching import SubtitleIndex
        kwargs["subtitle_index"] = SubtitleIndex.from_folder(params["subtitle_folder"], cancel_cb=kwargs.get("cancel_cb"))
    items, required, destinations = [], {}, set()
    for index, row in enumerate(rows):
        item = inspect_file(dict(row), operation, params, ffprobe, **kwargs)
        if item.destination and operation != "set_default_tracks":
            key = str(Path(item.destination).resolve()).casefold()
            if key in destinations:
                item.warnings.append("本批次存在同名输出，将自动增加编号")
            destinations.add(key)
            volume = Path(item.destination).anchor.casefold()
            if not item.errors:
                required[volume] = required.get(volume, 0) + item.estimated_bytes
        items.append(item)
        if progress_cb:
            progress_cb(index + 1, len(rows))
    return items


def selection_space_ok(items) -> bool:
    required, free = {}, {}
    for item in items:
        if item.operation == "set_default_tracks":
            continue
        volume = Path(item.destination).anchor.casefold()
        required[volume] = required.get(volume, 0) + item.estimated_bytes
        free[volume] = min(free.get(volume, item.free_bytes), item.free_bytes)
    return all(size <= free[volume] for volume, size in required.items())
