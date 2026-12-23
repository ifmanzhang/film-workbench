"""Strict, bounded text subtitle decoding shared by inspection and processing."""
from __future__ import annotations

import codecs
from dataclasses import dataclass
from pathlib import Path

import pysubs2

TEXT_EXTENSIONS = {".srt", ".ass", ".ssa", ".vtt"}
ENCODINGS = ("auto", "utf-8", "utf-8-sig", "utf-16", "utf-16-le", "utf-16-be", "gb18030", "big5")
MAX_SUBTITLE_BYTES = 32 * 1024 * 1024


@dataclass
class SubtitleDocument:
    subtitles: pysubs2.SSAFile
    encoding: str


def validate_encoding(value):
    if not isinstance(value, str) or value not in ENCODINGS:
        raise ValueError("不支持的字幕字符编码")


def _decode(data, encoding):
    text = data.decode(encoding, errors="strict").lstrip("\ufeff")
    if any(ord(c) < 32 and c not in "\t\n\r" for c in text):
        raise ValueError("字幕包含异常控制字符，请检查字符编码")
    return text


def decode_text(data: bytes, encoding="auto") -> tuple[str, str]:
    validate_encoding(encoding)
    if len(data) > MAX_SUBTITLE_BYTES:
        raise ValueError("字幕超过 32 MiB，无法安全读取")
    if encoding == "utf-16" and not data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        raise ValueError("UTF-16 缺少字节序标记，请明确选择 UTF-16 LE 或 BE")
    if encoding == "auto":
        if data.startswith((codecs.BOM_UTF32_LE, codecs.BOM_UTF32_BE)):
            raise ValueError("不支持 UTF-32 字幕，请提供 UTF-8 或 UTF-16 副本")
        if data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
            encoding = "utf-16"
        else:
            try:
                return _decode(data, "utf-8-sig"), "utf-8-sig" if data.startswith(codecs.BOM_UTF8) else "utf-8"
            except (UnicodeError, ValueError):
                candidates = []
                for candidate in ("gb18030", "big5"):
                    try:
                        _decode(data, candidate)
                        candidates.append(candidate.upper())
                    except (UnicodeError, ValueError):
                        pass
                hint = "、".join(candidates) or "UTF-16 LE / BE 等"
                raise ValueError(f"字符编码需要确认，可尝试 {hint}，请在「字幕文本」中检查对白") from None
    try:
        return _decode(data, encoding), encoding
    except UnicodeError as exc:
        raise ValueError(f"字幕不能按 {encoding.upper()} 完整解码，请重新选择字符编码") from exc


def load_subtitle(path: str, encoding="auto", *, allow_empty=False) -> SubtitleDocument:
    source = Path(path)
    if source.suffix.lower() not in TEXT_EXTENSIONS:
        raise ValueError("仅支持 SRT、ASS、SSA、VTT 文本字幕")
    with source.open("rb") as stream:
        data = stream.read(MAX_SUBTITLE_BYTES + 1)
    text, actual = decode_text(data, encoding)
    # Match text-mode universal newlines before parsing decoded byte streams.
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    subtitles = pysubs2.SSAFile.from_string(text, keep_unknown_html_tags=True) if text.strip() else pysubs2.SSAFile()
    if not subtitles.events and not allow_empty:
        raise ValueError("字幕没有可读取的对白")
    return SubtitleDocument(subtitles, actual)


def validate_track_encodings(params: dict):
    groups = [params.get("tracks", [])] + list(params.get("subtitle_overrides", {}).values())
    for tracks in groups:
        for track in tracks:
            encoding = track.get("encoding", "auto")
            validate_encoding(encoding)
            if encoding != "auto" and Path(track["path"]).suffix.lower() not in TEXT_EXTENSIONS:
                raise ValueError("图像字幕不能设置字符编码")
