from __future__ import annotations
import json
import os
import shutil
import subprocess
import sys
import threading
from collections.abc import Iterator
from pathlib import Path

from src.services.output_naming import sanitize_stem

_NO_WINDOW = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
_RESERVATION_LOCK = threading.RLock()
_RESERVED_OUTPUTS: set[str] = set()


def resolve_output_path(base_dir: Path, stem: str, suffix: str) -> Path:
    """Return a non-conflicting output path, appending .001, .002 etc. if needed."""
    for candidate in _output_candidates(base_dir, stem, suffix):
        if _output_slot_available(candidate):
            return candidate
    raise RuntimeError("输出文件名冲突超出上限（999 个）")


def reserve_output_path(base_dir: Path, stem: str, suffix: str) -> Path:
    """Atomically reserve a free output path for this process."""
    with _RESERVATION_LOCK:
        for candidate in _output_candidates(base_dir, stem, suffix):
            if _output_slot_available(candidate):
                _RESERVED_OUTPUTS.add(_reservation_key(candidate))
                return candidate
    raise RuntimeError("输出文件名冲突超出上限（999 个）")


def release_output_path(output_path: Path) -> None:
    """Release a path previously returned by :func:`reserve_output_path`."""
    with _RESERVATION_LOCK:
        _RESERVED_OUTPUTS.discard(_reservation_key(output_path))


def _output_candidates(base_dir: Path, stem: str, suffix: str) -> Iterator[Path]:
    base_dir = Path(base_dir)
    base_dir.mkdir(parents=True, exist_ok=True)
    safe_stem = sanitize_stem(str(stem))
    if not safe_stem:
        raise ValueError("输出文件名不能为空")
    yield base_dir / f"{safe_stem}{suffix}"
    for i in range(1, 1000):
        yield base_dir / f"{safe_stem}.{i:03d}{suffix}"


def partial_path(output_path: Path) -> Path:
    return output_path.with_suffix(".partial" + output_path.suffix)


def _output_slot_available(output_path: Path) -> bool:
    with _RESERVATION_LOCK:
        reserved = _reservation_key(output_path) in _RESERVED_OUTPUTS
    return (
        not reserved
        and not output_path.exists()
        and not partial_path(output_path).exists()
    )


def _reservation_key(output_path: Path) -> str:
    return os.path.normcase(str(Path(output_path).resolve(strict=False)))


def validate_output(path: Path, ffprobe_path: str = "ffprobe") -> tuple[bool, str]:
    """Run ffprobe to verify the output file is a valid media container.

    Returns (ok, error_message).
    """
    if not path.exists() or path.stat().st_size == 0:
        return False, "输出文件不存在或为空"

    try:
        result = subprocess.run(
            [
                ffprobe_path, "-v", "error",
                "-show_entries", "format=duration",
                "-of", "json",
                str(path),
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
            creationflags=_NO_WINDOW,
        )
        if result.returncode != 0:
            return False, f"ffprobe 报错：{result.stderr.strip()[:200]}"

        data = json.loads(result.stdout)
        duration = float(data.get("format", {}).get("duration", 0) or 0)
        if duration <= 0:
            return False, "输出文件时长为 0，可能已损坏"

        return True, ""
    except (subprocess.TimeoutExpired, json.JSONDecodeError, ValueError, OSError) as e:
        return False, f"校验异常：{e}"


def commit_output(partial: Path, final: Path) -> None:
    """Rename partial file to final path."""
    shutil.move(str(partial), str(final))


def cleanup_partial(partial: Path) -> None:
    if partial.exists():
        try:
            partial.unlink()
        except OSError:
            pass
