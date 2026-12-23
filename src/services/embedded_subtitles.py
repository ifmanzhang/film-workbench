"""Source-bound calibration of MKV text streams, never in-place."""
from __future__ import annotations

from pathlib import Path

from src.services.file_fingerprint import ensure_input_unchanged
from src.services.subtitle_matching import source_key
from src.services.subtitle_timing import parse_timing

TEXT_CODECS = {"subrip": ".srt", "ass": ".ass", "webvtt": ".vtt"}


def validate_embedded_params(params):
    mapping = params.get("embedded_subtitle_timing", {})
    if not isinstance(mapping, dict):
        raise ValueError("内嵌字幕校准须按源文件保存")
    seen = set()
    for path, records in mapping.items():
        if not isinstance(path, str) or not Path(path).is_absolute() or Path(path).suffix.lower() != ".mkv":
            raise ValueError("内嵌文本字幕校准仅支持 MKV 绝对路径")
        key = source_key(path)
        if key in seen or not isinstance(records, list):
            raise ValueError("内嵌字幕校准的源文件重复或格式无效")
        seen.add(key)
        indices = set()
        for record in records:
            if not isinstance(record, dict):
                raise ValueError("内嵌字幕校准轨道无效")
            index = record.get("stream_index")
            signature = record.get("source_fingerprint")
            if (type(index) is not int or index < 0 or index in indices
                    or record.get("codec_name") not in TEXT_CODECS):
                raise ValueError("内嵌字幕轨道重复或不支持；PGS 等图像字幕不能校准")
            if not isinstance(signature, (list, tuple)) or len(signature) != 2 or not all(isinstance(v, str) and v for v in signature):
                raise ValueError("内嵌字幕校准缺少源文件校验信息，请重新校准")
            if "timing" not in record:
                raise ValueError("内嵌字幕缺少时间校准参数")
            parse_timing(record["timing"])
            indices.add(index)


def adjustments_for(params, path, info=None):
    validate_embedded_params(params)
    records = next((v for k, v in params.get("embedded_subtitle_timing", {}).items()
                    if source_key(k) == source_key(path)), [])
    if info is not None and records:
        from src.services.track_plan import resolve_tracks
        kept = {t.get("index"): t for t in resolve_tracks(info, params) if not t.get("external")}
        for record in records:
            stream = kept.get(record["stream_index"], {})
            if stream.get("codec_type") != "subtitle" or stream.get("codec_name") != record["codec_name"]:
                raise ValueError("校准的内嵌文本字幕轨道已变化或未保留，请重新选择")
            ensure_input_unchanged(path, *record["source_fingerprint"])
    return records


def extraction_command(ffmpeg, source, stream_index, output):
    # Extract the whole original timeline: shifted cues can enter a later clip.
    return [ffmpeg, "-nostdin", "-y", "-copyts", "-i", source, "-map", f"0:{stream_index}",
            "-c:s", "copy", str(output)]
