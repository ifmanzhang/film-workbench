"""Helpers for BDMV folder and ISO Blu-ray sources."""
from __future__ import annotations

from pathlib import Path
from typing import Mapping

from src.services.mpls_parser import MplsInfo


def is_iso_path(path: str | Path) -> bool:
    """Return True when *path* points to an ISO image by extension."""
    return Path(str(path).strip()).suffix.lower() == ".iso"


def bluray_source_params(path: str) -> dict[str, str]:
    """Convert a UI source field into processor params."""
    source = (path or "").strip()
    if not source:
        return {}
    if is_iso_path(source):
        return {"iso_path": source}
    return {"bdmv_dir": source}


def source_path_from_params(params: Mapping[str, object]) -> str:
    """Return the display/source path from saved Blu-ray params."""
    return str(params.get("iso_path") or params.get("bdmv_dir") or "").strip()


def find_source_playlists(params: Mapping[str, object]):
    from src.services.mpls_parser import find_playlists
    iso = str(params.get("iso_path") or "").strip()
    if not iso:
        return find_playlists(str(params.get("bdmv_dir") or ""))
    from src.services.iso_mounter import mounted_iso
    with mounted_iso(iso) as session:
        return find_playlists(session.bdmv_root)


def source_media_record(params: Mapping[str, object]) -> dict:
    """A detached disc record; persist only after the submission is accepted."""
    source = source_path_from_params(params)
    if not source:
        raise ValueError("请填入 BDMV 目录或 ISO 镜像路径。")
    path = Path(source).resolve()
    title_path = path.parent if path.name.upper() == "BDMV" else path
    playlist = params.get("selected_playlist") or {}
    return {"id": 0, "path": str(path), "title": title_path.stem if is_iso_path(path) else title_path.name,
            "year": None, "media_type": "bluray", "duration_sec": playlist.get("duration_sec", 0),
            "file_size_bytes": path.stat().st_size if path.is_file() else 0,
            "container": "iso" if is_iso_path(path) else "bdmv"}


def resolve_playlist_path(bdmv_root: str | Path, playlist: MplsInfo) -> Path:
    """Resolve a playlist file against the current BDMV root.

    ISO sources may be mounted to a different drive letter during processing
    than during playlist selection, so the saved absolute MPLS path can become
    stale.  Rebase by file name under both common Blu-ray layouts.
    """
    original = Path(playlist.playlist_path)
    root = Path(bdmv_root)
    for candidate in (
        root / "BDMV" / "PLAYLIST" / original.name,
        root / "PLAYLIST" / original.name,
    ):
        if candidate.is_file():
            return candidate

    if original.is_file():
        return original

    return root / "BDMV" / "PLAYLIST" / original.name
