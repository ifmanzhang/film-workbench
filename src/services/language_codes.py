"""Shared language-code helpers."""
from __future__ import annotations


LANG_ALIASES = {
    "chi": {"chi", "zh", "zho", "cmn"},
    "eng": {"eng", "en"},
    "jpn": {"jpn", "ja"},
    "kor": {"kor", "ko"},
    "fra": {"fra", "fre", "fr"},
    "deu": {"deu", "ger", "de"},
    "ita": {"ita", "it"},
    "spa": {"spa", "es"},
    "rus": {"rus", "ru"},
    "por": {"por", "pt"},
    "ara": {"ara", "ar"},
}

LANG_DISPLAY_NAMES = {
    "chi": "\u4e2d\u6587", "zh": "\u4e2d\u6587", "zho": "\u4e2d\u6587", "cmn": "\u4e2d\u6587",
    "eng": "\u82f1\u8bed", "en": "\u82f1\u8bed",
    "jpn": "\u65e5\u8bed", "ja": "\u65e5\u8bed",
    "kor": "\u97e9\u8bed", "ko": "\u97e9\u8bed",
    "fra": "\u6cd5\u8bed", "fre": "\u6cd5\u8bed", "fr": "\u6cd5\u8bed",
    "deu": "\u5fb7\u8bed", "ger": "\u5fb7\u8bed", "de": "\u5fb7\u8bed",
    "ita": "\u610f\u5927\u5229\u8bed", "it": "\u610f\u5927\u5229\u8bed",
    "spa": "\u897f\u73ed\u7259\u8bed", "es": "\u897f\u73ed\u7259\u8bed",
    "rus": "\u4fc4\u8bed", "ru": "\u4fc4\u8bed",
    "por": "\u8461\u8404\u7259\u8bed", "pt": "\u8461\u8404\u7259\u8bed",
    "ara": "\u963f\u62c9\u4f2f\u8bed", "ar": "\u963f\u62c9\u4f2f\u8bed",
    "und": "\u672a\u6307\u5b9a", "": "\u672a\u6307\u5b9a",
}


def lang_matches(a: str, b: str) -> bool:
    """Return True when two ISO 639-ish language codes refer to the same language."""
    left, right = (a or "").strip().lower(), (b or "").strip().lower()
    if not left or not right:
        return False
    if left == right:
        return True
    return any(left in aliases and right in aliases for aliases in LANG_ALIASES.values())
