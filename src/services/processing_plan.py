"""Pure, versioned processing rules shared by export, preview and preflight."""
from __future__ import annotations

import copy
import json
import math
import re
from dataclasses import asdict, dataclass, is_dataclass


CONFIG_VERSION = 2
CODECS = {"libx265": "hevc", "hevc_nvenc": "hevc", "av1_nvenc": "av1"}
VS_ALGORITHMS = {"bm3d", "vbm3d", "knlm_cl", "mvtools"}
EIGHT_BIT_ALGORITHMS = VS_ALGORITHMS | {"nlmeans", "nlmeans_opencl", "bm3d_basic", "bm3d_final"}
ALGORITHMS = EIGHT_BIT_ALGORITHMS | {"hqdn3d"}


def quality_args(codec: str, quality: int, *, quick: bool = False) -> list[str]:
    if codec not in CODECS:
        raise ValueError(f"Unsupported encoder: {codec}")
    limit = 63 if codec == "av1_nvenc" else 51
    if isinstance(quality, bool) or not isinstance(quality, (int, float)) or not math.isfinite(quality) or not 0 <= quality <= limit:
        raise ValueError(f"Encoder quality must be between 0 and {limit}")
    if "nvenc" in codec:
        return ["-preset", "p5", "-rc", "vbr", "-cq", str(quality)]
    return ["-crf", str(quality), "-preset", "medium" if quick else "slow"]


def normalize_params(params: dict) -> dict:
    if not isinstance(params, dict):
        raise ValueError("Configuration must be an object")
    result = copy.deepcopy(params)
    if is_dataclass(result.get("selected_playlist")):
        result["selected_playlist"] = asdict(result["selected_playlist"])
    version = result.get("config_version", 1)
    if type(version) is not int or not 1 <= version <= CONFIG_VERSION:
        raise ValueError(f"Unsupported configuration version: {version}")
    # Missing versions are the original flat schema; never reinterpret fields.
    json.dumps(result, allow_nan=False)
    for field in ("output_stem", "subtitle_folder", "subtitle_default_lang", "default_audio_lang", "default_subtitle_lang"):
        if field in result and not isinstance(result[field], str):
            raise ValueError(f"{field} must be text")
    for field in ("only_downscale", "require_subtitles", "keep_subtitles", "keep_attachments", "keep_chapters", "use_gpu_scale"):
        if field in result and type(result[field]) is not bool:
            raise ValueError(f"{field} must be a boolean")
    if "params" in result and not isinstance(result["params"], dict):
        raise ValueError("Denoise parameters must be an object")
    if "codec" in result or "cq" in result:
        quality_args(result.get("codec", "hevc_nvenc"), result.get("cq", 26))
    if "algo" in result and result["algo"] not in ALGORITHMS:
        raise ValueError(f"Unsupported denoiser: {result['algo']}")
    if "resolution" in result:
        value = str(result["resolution"]).replace("x", ":")
        if not re.fullmatch(r"(-2|[1-9]\d*):(-2|[1-9]\d*)", value):
            raise ValueError("Resolution must be width:height; use -2 for automatic sizing")
        if any(int(x) > 16384 for x in value.split(":")):
            raise ValueError("Resolution exceeds 16384 pixels")
        result["resolution"] = value
    if result.get("hdr_mode", "preserve") not in {"preserve", "sdr"}:
        raise ValueError("Unknown HDR output mode")
    if result.get("audio_mode", "copy") not in {"copy", "aac_stereo"}:
        raise ValueError("Unknown audio output mode")
    if result.get("mode", "soft") not in {"soft", "hard"}:
        raise ValueError("Unknown subtitle mode")
    for field in ("preview_start", "preview_duration"):
        if field in result and (type(result[field]) not in (int, float) or not math.isfinite(result[field])):
            raise ValueError("Clip position and duration must be finite numbers")
    if "preview_duration" in result and not 0 < result["preview_duration"] <= 30:
        raise ValueError("Clip duration must be greater than zero and at most 30 seconds")
    tracks = result.get("tracks", [])
    if not isinstance(tracks, list) or any(not isinstance(t, dict) or not isinstance(t.get("path"), str) for t in tracks):
        raise ValueError("Subtitle tracks require file paths")
    from src.services.subtitle_matching import validate_overrides
    validate_overrides(result)
    for group in (tracks, *result.get("subtitle_overrides", {}).values()):
        for track in group:
            for field in ("language", "track_name"):
                if field in track and not isinstance(track[field], str):
                    raise ValueError(f"Subtitle {field} must be text")
            for field in ("is_default", "is_forced"):
                if field in track and type(track[field]) is not bool:
                    raise ValueError(f"Subtitle {field} must be a boolean")
    from src.services.embedded_subtitles import validate_embedded_params
    validate_embedded_params(result)
    from src.services.subtitle_text import validate_track_encodings
    validate_track_encodings(result)
    from src.services.subtitle_timing import validate_timing_tracks
    timing = validate_timing_tracks(result)
    if timing.active and not tracks and not result.get("subtitle_folder") and not result.get("subtitle_overrides"):
        raise ValueError("字幕时间校正需要外部字幕文件或字幕文件夹")
    rules = result.get("track_rules", [])
    if not isinstance(rules, list) or any(not isinstance(r, dict) or type(r.get("stream_index")) is not int or r["stream_index"] < 0 for r in rules):
        raise ValueError("Track rules require nonnegative source indices")
    if len({r["stream_index"] for r in rules}) != len(rules):
        raise ValueError("Duplicate track rules")
    for rule in rules:
        for field in ("language", "track_name"):
            if field in rule and not isinstance(rule[field], str):
                raise ValueError(f"Track {field} must be text")
        if "order" in rule and (type(rule["order"]) is not int or rule["order"] < 0):
            raise ValueError("Track order must be nonnegative")
        for flag in ("keep", "is_default", "is_forced"):
            if flag in rule and type(rule[flag]) is not bool:
                raise ValueError(f"{flag} must be a boolean")
    return result


def video_stream(info: dict) -> dict:
    return next((s for s in info.get("streams", []) if s.get("codec_type") == "video" and not s.get("disposition", {}).get("attached_pic")), {})


def bit_depth(video: dict) -> int:
    value = video.get("bits_per_raw_sample") or video.get("bits_per_sample")
    if str(value or "").isdigit() and int(value) > 0:
        return int(value)
    name = video.get("pix_fmt", "")
    match = re.search(r"(?:p|p0)(10|12|14|16)(?:le|be)?$", name)
    return int(match[1]) if match else 8


def colour_kind(info: dict) -> str:
    video = video_stream(info)
    sides = video.get("side_data_list", [])
    if any(s.get("side_data_type") == "DOVI configuration record" for s in sides):
        return "dv"
    if any("2094" in s.get("side_data_type", "") or "HDR10+" in s.get("side_data_type", "") for s in sides):
        return "hdr10plus"
    if video.get("color_transfer") == "smpte2084":
        return "hdr10"
    if video.get("color_transfer") == "arib-std-b67":
        return "hlg"
    return "sdr"


def target_dimensions(resolution: str, source: tuple[int, int], only_downscale: bool = False) -> tuple[int, int]:
    sw, sh = source
    w, h = (int(x) for x in resolution.split(":"))
    if sw <= 0 or sh <= 0:
        raise ValueError("Source dimensions are unavailable")
    if w == h == -2:
        return source
    if w == -2:
        w = round(h * sw / sh)
    if h == -2:
        h = round(w * sh / sw)
    w, h = w + w % 2, h + h % 2
    if only_downscale and (w > sw or h > sh):
        ratio = min(1, w / sw, h / sh)
        w, h = max(2, int(sw * ratio) // 2 * 2), max(2, int(sh * ratio) // 2 * 2)
    return w, h


@dataclass(frozen=True)
class ProcessingPlan:
    operation: str
    params_json: str
    picture_operation: str
    reencode: bool
    output_mode: str
    stages: tuple[str, ...]

    def parameters(self) -> dict:
        return json.loads(self.params_json)

    def source_errors(self, info: dict) -> list[str]:
        if not self.reencode:
            return []
        video = video_stream(info)
        if not video:
            return ["No video stream to encode"]
        if any(s.get("codec_type") == "video" and s.get("disposition", {}).get("attached_pic") for s in info.get("streams", [])):
            return ["Picture processing with a cover-art video stream is not supported; remove the cover stream with remux first"]
        if len([s for s in info.get("streams", []) if s.get("codec_type") == "video" and not s.get("disposition", {}).get("attached_pic")]) != 1:
            return ["Picture processing requires exactly one video stream"]
        p = self.parameters()
        kind = colour_kind(info)
        if kind != "sdr" and self.picture_operation in {"denoise", "subtitle"}:
            return ["HDR denoise/burn-in is not supported; first create and verify a separate SDR copy"]
        if kind == "dv":
            config = next(s for s in video["side_data_list"] if s.get("side_data_type") == "DOVI configuration record")
            if p.get("hdr_mode", "preserve") != "preserve":
                return ["Dolby Vision to SDR is not supported; use a verified HDR10/SDR source"]
            if (config.get("dv_profile") not in (5, 8) or config.get("el_present_flag") or not config.get("rpu_present_flag")
                    or (config.get("dv_profile") == 8 and config.get("dv_bl_signal_compatibility_id") != 1)):
                return ["Only single-layer Dolby Vision Profile 5 and 8.1 are supported for encoding; use lossless remux"]
            if self.picture_operation not in {"transcode", "downsample"} or p.get("codec", "hevc_nvenc") not in {"libx265", "hevc_nvenc"}:
                return ["Dolby Vision supports HEVC transcode/resize only; denoise, burn-in and AV1 are blocked"]
        if kind == "hdr10plus" and p.get("hdr_mode", "preserve") == "preserve":
            return ["HDR10+ dynamic metadata preservation is not supported for encoding; use lossless remux"]
        if bit_depth(video) > 8 and p.get("algo") in EIGHT_BIT_ALGORITHMS and p.get("hdr_mode", "preserve") != "sdr":
            return ["This denoiser uses 8-bit processing; explicitly select SDR conversion or choose another method"]
        return []


def compile_plan(operation: str, params: dict) -> ProcessingPlan:
    p = normalize_params(params)
    if p.get("preview_start", -1) >= 0 and operation in {"remux_bluray", "set_default_tracks"}:
        raise ValueError("Blu-ray and in-place operations do not support clip export")
    if operation not in {"transcode", "downsample", "denoise", "subtitle", "remux", "remux_mkv", "remux_bluray", "set_default_tracks"}:
        raise ValueError(f"Unknown operation: {operation}")
    picture = ("denoise" if "algo" in p or operation == "denoise" else "downsample" if "resolution" in p or operation == "downsample" else
               "subtitle" if p.get("mode") == "hard" else "transcode" if operation == "transcode" or "codec" in p else "")
    if operation in {"denoise", "downsample"} and not picture:
        picture = operation
    if operation in {"remux", "remux_mkv", "remux_bluray", "set_default_tracks"} and picture:
        raise ValueError("Lossless/in-place operations cannot include picture encoding")
    if not picture and p.get("hdr_mode", "preserve") != "preserve":
        raise ValueError("HDR conversion requires picture encoding")
    if operation != "remux_bluray" and any(p.get(k) for k in ("bdmv_dir", "iso_path", "selected_playlist")):
        raise ValueError("Blu-ray selection requires a Blu-ray remux operation")
    if p.get("mode") == "hard" and picture in {"denoise", "downsample"}:
        raise ValueError("Combine picture processing with soft subtitles; burn-in is a separate picture operation")
    if operation == "set_default_tracks" and any(k in p for k in ("tracks", "track_rules", "audio_mode", "resolution", "subtitle_timing", "subtitle_overrides", "embedded_subtitle_timing")):
        raise ValueError("In-place default-track editing cannot alter track contents")
    if operation == "remux_bluray" and p.get("embedded_subtitle_timing"):
        raise ValueError("请先将蓝光封装为 MKV，再校准内嵌文本字幕")
    stages = []
    if operation == "remux_bluray":
        stages.append("bluray")
    if picture == "denoise":
        stages.append("denoise")
    if "resolution" in p or picture == "downsample":
        stages.append("resize")
    if picture:
        stages.append("encode")
    stages += ["metadata" if operation == "set_default_tracks" else "mux", "validate"]
    return ProcessingPlan(operation, json.dumps(p, sort_keys=True, ensure_ascii=False, allow_nan=False),
                          picture, bool(picture), "in_place" if operation == "set_default_tracks" else "file", tuple(stages))
