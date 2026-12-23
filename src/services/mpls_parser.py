from __future__ import annotations
import struct
from dataclasses import dataclass, field
from pathlib import Path

_MPLS_CLOCK_HZ = 45_000


@dataclass
class MplsInfo:
    playlist_path: str
    duration_sec: float
    clip_items: list[str] = field(default_factory=list)  # m2ts filenames in order
    clip_count: int = 0

    @property
    def name(self) -> str:
        return Path(self.playlist_path).stem


def _read_uint32(data: bytes, offset: int) -> int:
    return struct.unpack_from(">I", data, offset)[0]


def _read_uint16(data: bytes, offset: int) -> int:
    return struct.unpack_from(">H", data, offset)[0]


def parse_mpls(path: str | Path) -> MplsInfo | None:
    """Lightweight MPLS parser.

    Extracts: duration (from IN/OUT timestamps), clip file names.
    Does NOT attempt to parse track/language/chapter data — those are
    obtained via ffprobe separately.

    Returns None if the file cannot be parsed.
    """
    path = Path(path)
    try:
        data = path.read_bytes()
    except OSError:
        return None

    # Verify magic: "MPLS" + version "0100" or "0200" or "0300"
    if len(data) < 8 or data[:4] != b"MPLS":
        return None

    try:
        # Offset to PlayList section
        playlist_start = _read_uint32(data, 8)
        # Offset to PlayListMark section
        # playlist_mark_start = _read_uint32(data, 12)

        # PlayList header
        # playlist_start + 0: length (4)
        # playlist_start + 4: reserved (2)
        # playlist_start + 6: number of PlayItems (2)
        num_items = _read_uint16(data, playlist_start + 6)

        clips: list[str] = []
        total_duration_pts = 0
        pos = playlist_start + 10  # start of first PlayItem

        for _ in range(num_items):
            if pos + 2 > len(data):
                return None
            item_len = _read_uint16(data, pos)
            if item_len < 20 or pos + item_len + 2 > len(data):
                return None

            # Clip Information Filename: 5 chars at pos+2
            clip_name = data[pos + 2: pos + 7].decode("ascii", errors="replace").strip("\x00")
            # In/Out times (90 kHz PTS ticks): at pos+14 and pos+18
            if pos + 22 <= len(data):
                in_time = _read_uint32(data, pos + 14)
                out_time = _read_uint32(data, pos + 18)
                if out_time > in_time:
                    total_duration_pts += out_time - in_time

            if clip_name:
                fname = clip_name + ".m2ts"
                # A playlist may intentionally revisit a clip. Preserve every
                # PlayItem so its authored sequence is represented accurately.
                clips.append(fname)

            pos += item_len + 2

        duration_sec = total_duration_pts / _MPLS_CLOCK_HZ

        return MplsInfo(
            playlist_path=str(path),
            duration_sec=duration_sec,
            clip_items=clips,
            clip_count=len(clips),
        )

    except (struct.error, IndexError, UnicodeDecodeError):
        return None


def find_playlists(bdmv_root: str | Path) -> list[MplsInfo]:
    """Find all .mpls files under bdmv_root/BDMV/PLAYLIST/ and parse them.

    Returns list sorted by duration descending (longest = likely main feature).
    """
    bdmv_root = Path(bdmv_root)
    playlist_dir = bdmv_root / "BDMV" / "PLAYLIST"
    if not playlist_dir.is_dir():
        # Some ISOs have BDMV at root
        playlist_dir = bdmv_root / "PLAYLIST"
    if not playlist_dir.is_dir():
        return []

    results: list[MplsInfo] = []
    for f in sorted(playlist_dir.glob("*.mpls")):
        info = parse_mpls(f)
        if info is not None:
            results.append(info)

    results.sort(key=lambda x: x.duration_sec, reverse=True)
    return results
