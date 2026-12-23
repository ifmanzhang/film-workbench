"""Static HDR metadata in rational units used by ffprobe and x265."""
from __future__ import annotations

from fractions import Fraction
import struct

STATIC_TYPES = {"Mastering display metadata", "Content light level metadata"}


def static_metadata(video: dict) -> dict:
    return {s["side_data_type"]: {k: Fraction(str(v)) for k, v in s.items() if k != "side_data_type"}
            for s in video.get("side_data_list", []) if s.get("side_data_type") in STATIC_TYPES}


def same_static_metadata(name: str, expected: dict, actual: dict | None) -> bool:
    if name == "Content light level metadata":
        # 0/0 is unspecified (x265 --hdr10); Matroska readers may omit that block.
        empty = {"max_content": Fraction(0), "max_average": Fraction(0)}
        return {**empty, **expected} == {**empty, **(actual or {})}
    if actual is None or actual.keys() != expected.keys():
        return False
    # EBML allows float32 mastering values. Compare that exact representation,
    # not a broad numeric tolerance; a changed SEI chromaticity unit still fails.
    def float32(value):
        return struct.pack("!f", float(value))
    return all(float32(expected[key]) == float32(actual[key]) for key in expected)


def x265_metadata(video: dict) -> str:
    metadata = static_metadata(video)
    args = []
    master = metadata.get("Mastering display metadata")
    if master:
        def coord(prefix):
            return ",".join(str(round(master[prefix + "_" + axis] * 50000)) for axis in ("x", "y"))
        args.append(f"master-display=G({coord('green')})B({coord('blue')})R({coord('red')})"
                    f"WP({coord('white_point')})L({round(master['max_luminance'] * 10000)},"
                    f"{round(master['min_luminance'] * 10000)})")
    light = metadata.get("Content light level metadata")
    if light:
        args.append(f"max-cll={int(light['max_content'])},{int(light['max_average'])}")
    return ":".join(args)


def matroska_metadata(video: dict, track_id: int = 0) -> list[str]:
    metadata = static_metadata(video)
    args = []
    master = metadata.get("Mastering display metadata")
    if master:
        def values(keys):
            return f"{track_id}:" + ",".join(str(float(master[key])) for key in keys)
        args += ["--chromaticity-coordinates", values([f"{colour}_{axis}" for colour in ("red", "green", "blue") for axis in ("x", "y")]),
                 "--white-color-coordinates", values(["white_point_x", "white_point_y"]),
                 "--max-luminance", values(["max_luminance"]), "--min-luminance", values(["min_luminance"])]
    light = metadata.get("Content light level metadata")
    if light:
        args += ["--max-content-light", f"{track_id}:{int(light['max_content'])}",
                 "--max-frame-light", f"{track_id}:{int(light['max_average'])}"]
    return args
