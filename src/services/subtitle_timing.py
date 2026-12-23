"""Retime and crop disposable text-subtitle copies using pysubs2."""
from __future__ import annotations

from pathlib import Path
from dataclasses import dataclass
from fractions import Fraction
import re

from src.services.subtitle_text import TEXT_EXTENSIONS, load_subtitle


@dataclass(frozen=True)
class SubtitleTiming:
    offset_ms: int = 0
    ratio: Fraction = Fraction(1)

    @property
    def active(self) -> bool:
        return self.offset_ms != 0 or self.ratio != 1


def parse_timing(value=None) -> SubtitleTiming:
    if value is None:
        return SubtitleTiming()
    if isinstance(value, dict) and "anchors" in value:
        if set(value) != {"anchors"}:
            raise ValueError("对白锚点不能与偏移或帧率参数混用")
        anchors = value["anchors"]
        if not isinstance(anchors, list) or len(anchors) not in (1, 2):
            raise ValueError("请设置一个或两个对白锚点")
        for anchor in anchors:
            if (not isinstance(anchor, dict) or set(anchor) != {"source_ms", "target_ms"}
                    or any(type(v) is not int or not 0 <= v < 86_400_000 for v in anchor.values())):
                raise ValueError("锚点须为 24 小时内的非负整数毫秒")
        first = anchors[0]
        ratio = Fraction(1)
        if len(anchors) == 2:
            ds = anchors[1]["source_ms"] - first["source_ms"]
            dt = anchors[1]["target_ms"] - first["target_ms"]
            if ds <= 0 or dt <= 0:
                raise ValueError("第二个对白锚点须晚于第一个，字幕与影片时间均需递增")
            ratio = Fraction(dt, ds)
            if not Fraction(1, 10) <= ratio <= 10:
                raise ValueError("时间比例须在 0.1 至 10 之间，请检查锚点")
        return SubtitleTiming(round(first["target_ms"] - first["source_ms"] * ratio), ratio)
    if not isinstance(value, dict) or set(value) - {"offset_ms", "fps_in", "fps_out"}:
        raise ValueError("字幕校正参数无效")
    offset = value.get("offset_ms", 0)
    if type(offset) is not int or abs(offset) > 86_400_000:
        raise ValueError("字幕偏移须为整数毫秒，范围为正负 24 小时")
    rates = []
    for key in ("fps_in", "fps_out"):
        text = value.get(key, "")
        if not isinstance(text, str) or len(text) > 32:
            raise ValueError("字幕帧率须为小数或分数")
        text = text.strip()
        if not text:
            rates.append(None)
            continue
        if not re.fullmatch(r"[0-9]+(?:\.[0-9]+|/[0-9]+)?", text):
            raise ValueError("字幕帧率须为正数，例如 23.976 或 24000/1001")
        try:
            rate = Fraction(text)
        except (ValueError, ZeroDivisionError) as exc:
            raise ValueError("字幕帧率分母不能为零") from exc
        if not Fraction(1, 100) <= rate <= 1000:
            raise ValueError("字幕帧率须在 0.01 至 1000 之间")
        rates.append(rate)
    if (rates[0] is None) != (rates[1] is None):
        raise ValueError("请同时填写原字幕帧率和目标帧率，或同时留空")
    return SubtitleTiming(offset, rates[0] / rates[1] if rates[0] is not None else Fraction(1))


def validate_timing_tracks(params: dict) -> SubtitleTiming:
    timing = parse_timing(params.get("subtitle_timing"))
    for tracks in [params.get("tracks", []), *params.get("subtitle_overrides", {}).values()]:
        for track in tracks:
            if timing_for_track(params, track).active and Path(track["path"]).suffix.lower() not in TEXT_EXTENSIONS:
                raise ValueError("字幕时间校正仅支持 SRT、ASS、SSA、VTT 外部文本字幕")
    return timing


def timing_for_track(params: dict, track: dict) -> SubtitleTiming:
    return parse_timing(track.get("timing", params.get("subtitle_timing")))


def timing_summary(timing: SubtitleTiming) -> str:
    return f"偏移 {timing.offset_ms:+d} ms · 时间比例 {float(timing.ratio):.6f}"


def retime_subtitle(source: str, output: Path, timing: SubtitleTiming, encoding="auto") -> str:
    return _transform_subtitle(source, output, timing, encoding=encoding)


def crop_subtitle(source: str, output: Path, start: float, duration: float,
                  timing: SubtitleTiming = SubtitleTiming(), encoding="auto") -> str | None:
    return _transform_subtitle(source, output, timing, start, duration, encoding)


def _transform_subtitle(source, output, timing, start=0, duration=None, encoding="auto"):
    path = Path(source)
    if path.suffix.lower() not in TEXT_EXTENSIONS:
        if timing.active:
            raise ValueError("字幕时间校正仅支持 SRT、ASS、SSA、VTT 外部文本字幕")
        if start > 0:
            raise ValueError("Bitmap subtitle clipping is not supported; export without that external track")
        return source
    document = load_subtitle(str(path), encoding, allow_empty=duration is not None)
    subtitles = document.subtitles
    lower = round(start * 1000)
    upper = round((start + duration) * 1000) if duration is not None else None
    changed = timing.active or document.encoding not in {"utf-8", "utf-8-sig"}
    events = []
    # Apply the ratio on the original timeline, then offset, then clip/rebase.
    for event in subtitles:
        begin = round(event.start * timing.ratio) + timing.offset_ms
        end = round(event.end * timing.ratio) + timing.offset_ms
        if end <= lower or (upper is not None and begin >= upper) or end <= begin:
            changed = True
            continue
        begin, end = max(lower, begin) - lower, (min(upper, end) if upper is not None else end) - lower
        changed |= (begin, end) != (event.start, event.end)
        event.start, event.end = begin, end
        events.append(event)
    if not events and duration is not None:
        return None
    if not events and timing.active:
        raise ValueError("校正后的字幕没有可显示的事件，请检查字幕偏移和帧率")
    if not changed:
        return source
    if path.resolve() == output.resolve():
        raise ValueError("字幕校正不能覆盖原文件")
    subtitles.events = events
    subtitles.save(str(output), encoding="utf-8")
    return str(output)
