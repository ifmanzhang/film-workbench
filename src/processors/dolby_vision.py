"""Frame-aligned HEVC Dolby Vision preservation using dovi_tool and MKVToolNix.

No bitstream parsing is implemented here. dovi_tool owns RPU extraction,
editing and injection; MKVToolNix restores the encoded track's timestamps.
"""
from __future__ import annotations

import copy
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

from .base import _NO_WINDOW


def configuration(info):
    videos = [s for s in info.get("streams", []) if s.get("codec_type") == "video"]
    for video in videos:
        for item in video.get("side_data_list", []):
            if item.get("side_data_type") == "DOVI configuration record":
                return video, item
    return None, None


def scaled_active_area(config, source_size, target_size):
    """Scale L5 offsets without changing shot ranges or other RPU levels."""
    result = copy.deepcopy(config)
    area = result["active_area"]
    for preset in area.get("presets", []):
        for key in ("left", "right", "top", "bottom"):
            axis = 0 if key in ("left", "right") else 1
            preset[key] = round(preset[key] * target_size[axis] / source_size[axis])
        if (preset["left"] + preset["right"] >= target_size[0]
                or preset["top"] + preset["bottom"] >= target_size[1]):
            raise ValueError("Dolby Vision active area is outside the resized picture")
    return result


def select_frames(timestamps, start=None, duration=None):
    if not timestamps or any(b <= a for a, b in zip(timestamps, timestamps[1:])):
        raise ValueError("Dolby Vision requires distinct, ordered video timestamps")
    indices = list(range(len(timestamps)))
    if start is not None:
        indices = [i for i, value in enumerate(timestamps)
                   if value >= start - 0.000001 and value < start + duration - 0.000001]
    if not indices:
        raise ValueError("Dolby Vision preview contains no frames")
    return indices


def verify_timing(before, after):
    if len(before) != len(after) or not before:
        raise RuntimeError("Dolby Vision frame count changed; refusing misaligned metadata")
    # Matroska uses millisecond timestamps; compare relative PTS, not decode order.
    if any(abs((a - before[0]) - (b - after[0])) > 0.0011 for a, b in zip(before, after)):
        raise RuntimeError("Dolby Vision frame timing changed; refusing misaligned metadata")


def preview_encode_command(cmd, indices, first_offset, start, duration):
    """Trim video by the same display-frame indices as the RPU editor.

    Copy other tracks from a separately bounded input. Output -ss/-t can round
    to the encoder time base and exclude a video frame near the end boundary.
    """
    result = list(cmd)
    for option in ("-ss", "-t"):
        if option in result:
            index = result.index(option)
            del result[index:index + 2]
    input_index = result.index("-i")
    source = result[input_index + 1]
    result[input_index + 2:input_index + 2] = ["-ss", str(start), "-t", str(duration), "-i", source]
    while "-map" in result:
        index = result.index("-map")
        del result[index:index + 2]
    result[-1:-1] = ["-map", "0:v:0", "-map", "1:a?", "-map", "1:s?", "-map", "1:t?"]
    for option in ("-map_metadata", "-map_chapters"):
        if option in result:
            result[result.index(option) + 1] = "1"
    trim = (f"trim=start_frame={indices[0]}:end_frame={indices[-1] + 1},"
            f"setpts=PTS-STARTPTS+{first_offset:.9f}/TB")
    if "-vf" in result:
        index = result.index("-vf") + 1
        result[index] = trim + "," + result[index]
    else:
        result[-1:-1] = ["-vf", trim]
    return result


class VisionTools:
    def __init__(self, owner, log_cb=None):
        self.owner = owner
        self.log = log_cb or (lambda line: None)
        self.ffmpeg = owner.find_tool("ffmpeg_path", "ffmpeg")
        suffix = ".exe" if os.name == "nt" else ""
        probe = Path(self.ffmpeg).with_name("ffprobe" + suffix)
        self.ffprobe = str(probe) if probe.is_file() else "ffprobe"

    def run(self, args, *, producer=None, timeout=7200):
        """Bound memory and stop both ends of a pipe on cancellation or failure."""
        args = [str(x) for x in args]
        self.log("CMD: " + json.dumps(args, ensure_ascii=False))
        processes = []
        with tempfile.TemporaryFile() as output, tempfile.TemporaryFile() as errors:
            try:
                self.owner._raise_if_cancelled()
                upstream = None
                if producer:
                    self.log("PIPE: " + json.dumps([str(x) for x in producer], ensure_ascii=False))
                    upstream = subprocess.Popen([str(x) for x in producer], stdout=subprocess.PIPE,
                                                stderr=errors, creationflags=_NO_WINDOW)
                    processes.append(upstream)
                proc = subprocess.Popen(args, stdin=upstream.stdout if upstream else subprocess.DEVNULL,
                                        stdout=output, stderr=errors, creationflags=_NO_WINDOW)
                processes.append(proc)
                if upstream:
                    upstream.stdout.close()
                deadline = time.monotonic() + timeout
                while any(p.poll() is None for p in processes):
                    self.owner._raise_if_cancelled()
                    if time.monotonic() >= deadline:
                        raise RuntimeError("Dolby Vision tool timed out")
                    time.sleep(0.1)
                self.owner._raise_if_cancelled()
                output.seek(0)
                text = output.read().decode("utf-8", errors="replace")
                errors.seek(max(0, errors.tell() - 8192))
                detail = errors.read().decode("utf-8", errors="replace")
                if any(p.returncode != 0 for p in processes):
                    raise RuntimeError(f"Dolby Vision tool failed: {detail[-3000:]} {text[-1000:]}")
                if detail:
                    self.log(detail[-3000:])
                return text
            finally:
                for p in reversed(processes):
                    if p.poll() is None:
                        p.terminate()
                for p in processes:
                    try:
                        p.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        p.kill()
                        p.wait()
                    if p.stdout:
                        p.stdout.close()

    def probe(self, path):
        return json.loads(self.run([self.ffprobe, "-v", "error", "-show_streams", "-show_format",
                                    "-of", "json", path], timeout=30))

    def timestamps(self, path):
        result = json.loads(self.run([self.ffprobe, "-v", "error", "-select_streams", "v:0",
                                      "-show_packets", "-show_entries", "packet=pts_time",
                                      "-of", "json", path]))
        return sorted(float(p["pts_time"]) for p in result["packets"])

    def require_dependencies(self):
        from src.services.dovi_tool import installed_path
        self.dovi = os.environ.get("FILM_DOVI_TOOL_PATH") or self.owner.find_tool("dovi_tool_path", "dovi_tool")
        if self.dovi == "dovi_tool" and installed_path().is_file():
            self.dovi = str(installed_path())
        self.merge = self.owner.find_tool("mkvmerge_path", "mkvmerge")
        suffix = ".exe" if os.name == "nt" else ""
        extract = Path(self.merge).with_name("mkvextract" + suffix)
        self.extract = str(extract) if extract.is_file() else "mkvextract"
        for tool in (self.dovi, self.merge, self.extract):
            if not Path(tool).is_file() and not shutil.which(tool):
                raise RuntimeError(f"Dolby Vision requires {tool}. Install dovi_tool and MKVToolNix; "
                                   "set FILM_DOVI_TOOL_PATH or add dovi_tool to PATH.")

    def extract_rpu(self, source, target):
        self.run([self.dovi, "extract-rpu", "-", "-o", target], producer=[
            self.ffmpeg, "-v", "error", "-i", source, "-map", "0:v:0", "-c:v", "copy",
            "-bsf:v", "hevc_mp4toannexb", "-f", "hevc", "-",
        ])
        summary = self.run([self.dovi, "info", "-i", target, "--summary"])
        match = re.search(r"^\s*Frames:\s*(\d+)\s*$", summary, re.MULTILINE)
        if not match or int(match[1]) == 0:
            raise RuntimeError("Cannot verify the Dolby Vision RPU frame count")
        return int(match[1])


def _check_supported(owner, info, video, config):
    if (config.get("dv_profile") not in (5, 8) or config.get("el_present_flag")
            or not config.get("rpu_present_flag") or video.get("codec_name") != "hevc"):
        raise ValueError("Dolby Vision preservation currently supports single-layer HEVC Profile 5/8; "
                         "dual-layer/FEL sources require lossless remux.")
    if len([s for s in info["streams"] if s["codec_type"] == "video"]) != 1:
        raise ValueError("Dolby Vision preservation requires one video track")
    # These operations change colour/bit depth and cannot reuse the original grading.
    if (getattr(owner, "denoise_filter", "") or getattr(owner, "extra_vf", "")
            or hasattr(owner, "preset") or hasattr(owner, "subtitle_path")):
        raise ValueError("Dolby Vision grading preservation supports transcode and resize only; "
                         "denoise or subtitle burn needs a separate colour-managed workflow.")
    codec = getattr(owner, "codec", "")
    if codec not in ("hevc_nvenc", "libx265"):
        raise ValueError("Dolby Vision preservation requires HEVC (NVENC or x265), not AV1.")


def _digest(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").digest()


def preserve_dolby_vision(owner, cmd, progress_cb=None, log_cb=None):
    tools = VisionTools(owner, log_cb)
    info = tools.probe(owner.input_path)
    video, config = configuration(info)
    if config is None:
        return False
    _check_supported(owner, info, video, config)
    tools.require_dependencies()
    tools.log("Dolby Vision: preserving frame-aligned RPU metadata with dovi_tool")
    output = Path(owner.output_path).resolve()
    with tempfile.TemporaryDirectory(prefix=".film-dovi-", dir=output.parent) as directory:
        temp = Path(directory).resolve()
        assert temp.is_relative_to(output.parent)
        rpu = temp / "source.bin"
        count = tools.extract_rpu(owner.input_path, rpu)
        pts = tools.timestamps(owner.input_path)
        if count != len(pts):
            raise RuntimeError("Source Dolby Vision metadata is missing frames")
        offset = float(info.get("format", {}).get("start_time", 0))
        relative = [value - offset for value in pts]
        indices = select_frames(relative, owner.preview_start if owner.preview_start >= 0 else None,
                                owner.preview_duration)
        if len(indices) != count:
            edits = {"remove": []}
            if indices[0]:
                edits["remove"].append(f"0-{indices[0] - 1}")
            if indices[-1] < count - 1:
                edits["remove"].append(f"{indices[-1] + 1}-{count - 1}")
            edit_path = temp / "trim.json"
            edit_path.write_text(json.dumps(edits), encoding="utf-8")
            trimmed = temp / "trimmed.bin"
            tools.run([tools.dovi, "editor", "-i", rpu, "-j", edit_path, "-o", trimmed])
            rpu = trimmed
        encoded = temp / "encoded.mkv"
        encode_cmd = list(cmd)
        encode_cmd[-1] = str(encoded)
        encode_cmd[-1:-1] = ["-fps_mode:v:0", "passthrough"]
        if owner.codec == "libx265":
            encode_cmd[-1:-1] = ["-dolbyvision", "0"]
        if owner.preview_start >= 0:
            encode_cmd = preview_encode_command(
                encode_cmd, indices, relative[indices[0]] - owner.preview_start,
                owner.preview_start, owner.preview_duration,
            )
        progress = (lambda pct: progress_cb(10 + pct * 0.65)) if progress_cb else None
        if progress_cb:
            progress_cb(10)
        owner._run_command(encode_cmd, progress, log_cb)
        encoded_info = tools.probe(encoded)
        encoded_video = next(s for s in encoded_info["streams"] if s["codec_type"] == "video")
        if encoded_video.get("pix_fmt") != "yuv420p10le":
            raise RuntimeError("Dolby Vision encode must preserve 10-bit video")
        for key in ("color_range", "color_space", "color_transfer", "color_primaries"):
            if video.get(key) and video[key] != encoded_video.get(key):
                raise RuntimeError(f"Dolby Vision encode changed {key}")
        encoded_pts = tools.timestamps(encoded)
        verify_timing([pts[i] for i in indices], encoded_pts)
        source_size = (video["width"], video["height"])
        target_size = (encoded_video["width"], encoded_video["height"])
        if source_size != target_size:
            edit_path = temp / "scale.json"
            tools.run([tools.dovi, "export", "-i", rpu, "-d", f"level5={edit_path}"])
            edits = scaled_active_area(json.loads(edit_path.read_text(encoding="utf-8")), source_size, target_size)
            edit_path.write_text(json.dumps(edits), encoding="utf-8")
            resized = temp / "resized.bin"
            tools.run([tools.dovi, "editor", "-i", rpu, "-j", edit_path, "-o", resized])
            rpu = resized
        if shutil.disk_usage(temp).free < encoded.stat().st_size * 3 + 256 * 1024 * 1024:
            raise RuntimeError("Insufficient free space for Dolby Vision assembly")
        inventory = json.loads(tools.run([tools.merge, "-J", encoded]))
        track = next(t for t in inventory["tracks"] if t["type"] == "video")
        tid = track["id"]
        raw, injected, timestamps = temp / "base.hevc", temp / "vision.hevc", temp / "timestamps.txt"
        tools.run([tools.extract, encoded, "tracks", f"{tid}:{raw}", "timestamps_v2", f"{tid}:{timestamps}"])
        tools.run([tools.dovi, "inject-rpu", "-i", raw, "--rpu-in", rpu, "-o", injected])
        raw.unlink()
        properties = track["properties"]
        order = ["1:0" if t["id"] == tid else f"0:{t['id']}" for t in inventory["tracks"]]
        mux = [tools.merge, "-o", output, "--track-order", ",".join(order), "--no-video", encoded,
               "--timestamps", f"0:{timestamps}", "--language", f"0:{properties.get('language_ietf', properties.get('language', 'und'))}",
               "--default-track-flag", f"0:{int(properties.get('default_track', True))}",
               "--forced-display-flag", f"0:{int(properties.get('forced_track', False))}",
               "--track-name", f"0:{properties.get('track_name', '')}"]
        if properties.get("default_duration"):
            mux += ["--default-duration", f"0:{properties['default_duration']}ns"]
        from src.services.hdr_metadata import matroska_metadata
        from src.services.processing_plan import video_stream
        source_info = getattr(owner, "_source_info", None) or info
        mux += matroska_metadata(video_stream(source_info))
        mux.append(injected)
        tools.run(mux)
        after = tools.probe(output)
        _, actual = configuration(after)
        keys = ("dv_profile", "dv_bl_signal_compatibility_id", "rpu_present_flag", "el_present_flag", "bl_present_flag")
        if not actual or any(actual.get(key) != config.get(key) for key in keys):
            raise RuntimeError("Dolby Vision output configuration validation failed")
        verify_timing(encoded_pts, tools.timestamps(output))
        verified = temp / "verified.bin"
        if tools.extract_rpu(output, verified) != len(indices) or _digest(verified) != _digest(rpu):
            raise RuntimeError("Dolby Vision output RPU verification failed")
        owner._raise_if_cancelled()
        tools.log(f"Dolby Vision verified: profile {actual['dv_profile']}, {len(indices)} frames, RPU SHA-256 matches")
        if progress_cb:
            progress_cb(100)
    return True


def reject_unmanaged_vision(owner):
    """Fail explicitly for pipelines which cannot carry the original colour grading."""
    _, config = configuration(VisionTools(owner).probe(owner.input_path))
    if config:
        raise ValueError("Dolby Vision denoise is not supported; use HEVC transcode/resize or lossless remux.")
