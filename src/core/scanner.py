from __future__ import annotations
import os
import re
from pathlib import Path
from collections.abc import Iterable
from typing import Callable

from src.core.database import (
    get_connection,
    transaction,
    upsert_media_file,
    insert_streams,
)
from src.services.media_info import probe
from src.services.file_fingerprint import fingerprint

SCAN_PROBE_VERSION = 1

MEDIA_EXTENSIONS = {".mkv", ".mp4", ".m4v", ".m2ts", ".ts", ".mov", ".avi", ".wmv", ".flac"}

_YEAR_RE = re.compile(r"\b(19[0-9]{2}|20[0-9]{2})\b")


def _guess_title_year(stem: str) -> tuple[str, int | None]:
    m = _YEAR_RE.search(stem)
    year = int(m.group(1)) if m else None
    title = stem[:m.start()].strip(" .-_") if m else stem.strip(" .-_")
    title = re.sub(r"[\._]", " ", title).strip()
    return title or stem, year


def scan_directory(
    directory: str | Path,
    db_path: Path | None = None,
    progress_cb: Callable[[int, int, str], None] | None = None,
    cancel_cb: Callable[[], bool] | None = None,
) -> list[int]:
    """Scan *directory* recursively and upsert all media files into the DB.

    progress_cb(current, total, filename) is called for each file if provided.
    cancel_cb is checked before each file and again after media probing.
    Returns list of media_file ids inserted/updated.
    """
    directory = Path(directory)
    files = []
    for path in directory.rglob("*"):
        if cancel_cb and cancel_cb():
            return []
        if path.suffix.lower() in MEDIA_EXTENSIONS and path.is_file():
            files.append(path.resolve())
    files.sort()
    return _scan_paths(
        files,
        db_path=db_path,
        progress_cb=progress_cb,
        cancel_cb=cancel_cb,
    )


def scan_files(
    paths: Iterable[str | Path],
    db_path: Path | None = None,
    progress_cb: Callable[[int, int, str], None] | None = None,
    cancel_cb: Callable[[], bool] | None = None,
) -> list[int]:
    """Upsert only the explicitly selected media files.

    Missing, unsupported and duplicate paths are ignored. Input order is kept so
    progress feedback follows the order returned by the file picker.
    """
    files: list[Path] = []
    seen: set[str] = set()
    for raw_path in paths:
        if cancel_cb and cancel_cb():
            return []
        path = Path(raw_path).resolve()
        key = os.path.normcase(str(path.resolve(strict=False)))
        if (
            key in seen
            or not path.is_file()
            or path.suffix.lower() not in MEDIA_EXTENSIONS
        ):
            continue
        seen.add(key)
        files.append(path)

    return _scan_paths(
        files,
        db_path=db_path,
        progress_cb=progress_cb,
        cancel_cb=cancel_cb,
    )


def _scan_paths(
    files: list[Path],
    db_path: Path | None = None,
    progress_cb: Callable[[int, int, str], None] | None = None,
    cancel_cb: Callable[[], bool] | None = None,
) -> list[int]:
    """Shared scan loop for directory discovery and explicit file selection."""
    total = len(files)
    ids: list[int] = []

    kwargs = {"path": str(db_path)} if db_path else {}
    conn = get_connection(**kwargs)
    try:
        for idx, path in enumerate(files):
            if cancel_cb and cancel_cb():
                break
            if progress_cb:
                progress_cb(idx + 1, total, path.name)

            try:
                stat = path.stat()
                before = fingerprint(str(path))[0]
            except OSError:
                continue
            existing = conn.execute("SELECT * FROM media_files WHERE path=?", (str(path),)).fetchone()
            if (existing and existing["scan_fingerprint"] == before
                    and existing["scan_probe_version"] == SCAN_PROBE_VERSION
                    and conn.execute("SELECT 1 FROM media_streams WHERE media_id=? LIMIT 1", (existing["id"],)).fetchone()):
                ids.append(existing["id"])
                continue
            title, year = _guess_title_year(path.stem)

            try:
                info = probe(str(path))
            except Exception:
                info = {"duration_sec": None, "container": None, "streams": []}

            if cancel_cb and cancel_cb():
                break
            try:
                if before != fingerprint(str(path))[0]:
                    continue
            except OSError:
                continue

            valid = bool(info.get("streams"))
            if existing and not valid:
                with transaction(conn):
                    conn.execute("UPDATE media_files SET scan_fingerprint=NULL, scan_probe_version=NULL WHERE id=?", (existing["id"],))
                ids.append(existing["id"])
                continue

            file_data = {
                "path": str(path),
                "title": title,
                "year": year,
                "media_type": "movie",
                "duration_sec": info.get("duration_sec"),
                "file_size_bytes": stat.st_size,
                "container": info.get("container") or path.suffix.lstrip(".").lower(),
            }

            with transaction(conn):
                media_id = upsert_media_file(conn, file_data)
                if valid:
                    insert_streams(conn, media_id, info["streams"])
                    conn.execute("UPDATE media_files SET scan_fingerprint=?, scan_probe_version=? WHERE id=?",
                                 (before, SCAN_PROBE_VERSION, media_id))

            ids.append(media_id)
    finally:
        conn.close()
    return ids
