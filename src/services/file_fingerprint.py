"""Fast source-file fingerprints used by scanning and queued jobs."""
from __future__ import annotations

import hashlib
import os


FINGERPRINT_METHOD = "size_mtime_head64k"


class InputFingerprintError(RuntimeError):
    """Raised when a queued job can no longer trust its source file."""


def fingerprint(path: str) -> tuple[str, str]:
    stat = os.stat(path)
    with open(path, "rb") as file:
        head = file.read(65536)
    digest = hashlib.sha1(
        f"{stat.st_size}:{stat.st_mtime}:".encode() + head
    ).hexdigest()
    return digest, FINGERPRINT_METHOD


def ensure_input_unchanged(
    path: str,
    expected_fingerprint: str,
    fingerprint_method: str,
) -> None:
    """Reject a queued job when its recorded source no longer matches."""
    if not expected_fingerprint:
        return

    method = fingerprint_method or FINGERPRINT_METHOD
    if method != FINGERPRINT_METHOD:
        raise InputFingerprintError(
            f"任务使用了不支持的源文件指纹格式：{method}。请重新入队。"
        )

    try:
        actual_fingerprint, _ = fingerprint(path)
    except OSError as exc:
        raise InputFingerprintError(
            f"无法读取任务源文件，任务已停止：{path}（{exc}）"
        ) from exc

    if actual_fingerprint != expected_fingerprint:
        raise InputFingerprintError(
            f"源文件自任务入队后已发生变化，任务已停止：{path}。请重新入队。"
        )


def ensure_auxiliary_sources_unchanged(params: dict) -> None:
    for track in params.get("tracks", []):
        signature = track.get("calibration_fingerprint")
        if signature is not None:
            if not isinstance(signature, (list, tuple)) or len(signature) != 2 or not all(isinstance(x, str) and x for x in signature):
                raise InputFingerprintError("字幕校准来源无效，请重新校准。")
            ensure_input_unchanged(track["path"], *signature)
    for key in ("_subtitle_fingerprints", "_bluray_fingerprints"):
        signatures = params.get(key, {})
        if not isinstance(signatures, dict):
            raise InputFingerprintError("任务来源指纹快照无效，请重新检查后入队。")
        for path, signature in signatures.items():
            if not isinstance(signature, (list, tuple)) or len(signature) != 2 or not all(isinstance(x, str) for x in signature):
                raise InputFingerprintError("任务来源指纹快照无效，请重新检查后入队。")
            ensure_input_unchanged(path, *signature)
