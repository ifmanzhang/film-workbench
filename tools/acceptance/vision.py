from __future__ import annotations

import base64
import json
import urllib.request
from pathlib import Path
from unittest.mock import patch

from .support import sha256


CHROMIUM_REVISION = "bb103a307b5c91b9745d3e74ad5401e50c1132b9"
SAMPLES = {
    "p5": ("glass-blowing2-dolby-vision-profile-5-frag.mp4", 5, 0),
    "p81": ("glass-blowing2-dolby-vision-profile-8-1-frag.mp4", 8, 1),
}


def configuration(info):
    video = next(s for s in info["streams"] if s["codec_type"] == "video")
    return next((s for s in video.get("side_data_list", [])
                 if s.get("side_data_type") == "DOVI configuration record"), None)


def run(a, codecs=("libx265", "hevc_nvenc")):
    from src.processors import BuildContext, build_processor
    from src.processors.transcode import Transcode
    from src.processors.dolby_vision import VisionTools, verify_timing
    from .processing import verify_media

    tools = VisionTools(Transcode(""))
    a.case("vision.optional_tools", lambda: tools.require_dependencies())
    if a.results[-1]["status"] != "passed":
        return

    def metadata(path, name):
        binary = a.root / "fixtures" / f"{name}.rpu.bin"
        count = tools.extract_rpu(path, binary)
        return binary, count

    def verify_output(sample, row, after, *, rpu_reference=None, scaled=False, preview=False):
        output = Path(row["output_path"])
        before_config, after_config = configuration(a.probe(sample)), configuration(after)
        assert after_config
        for key in ("dv_profile", "dv_bl_signal_compatibility_id", "rpu_present_flag", "el_present_flag"):
            assert before_config[key] == after_config[key], key
        original, count = metadata(sample, f"source-{row['id']}")
        result, out_count = metadata(output, f"result-{row['id']}")
        if not preview:
            assert count == out_count
            verify_timing(tools.timestamps(sample), tools.timestamps(output))
        if not scaled and not preview:
            assert sha256(original) == sha256(result), "RPU bytes changed"
        if rpu_reference:
            assert sha256(result) == sha256(rpu_reference)
        a.command([a.ffmpeg, "-v", "error", "-xerror", "-i", output, "-map", "0:v:0", "-f", "null", "-"])
        assert not list((a.root / "outputs").glob(".film-dovi-*")), "Temporary DV workspace leaked"
        return {"profile": after_config["dv_profile"], "frames": out_count,
                "rpu_sha256": sha256(result), "all_video_frames_decoded": True}

    for name, (filename, profile, compatibility) in SAMPLES.items():
        sample = a.root / "fixtures" / filename

        def download(sample=sample, filename=filename, profile=profile, compatibility=compatibility):
            url = f"https://chromium.googlesource.com/chromium/src/+/{CHROMIUM_REVISION}/media/test/data/{filename}?format=TEXT"
            limit = 16 * 1024 * 1024
            with urllib.request.urlopen(url, timeout=30) as response:
                encoded = response.read(limit + 1)
            assert len(encoded) <= limit, "Unexpectedly large sample download"
            sample.write_bytes(base64.b64decode(encoded, validate=True))
            info = a.probe(sample)
            (sample.with_suffix(".probe.json")).write_text(json.dumps(info, indent=2), encoding="utf-8")
            config = configuration(info)
            assert config and config["dv_profile"] == profile
            assert config["dv_bl_signal_compatibility_id"] == compatibility
            media_id = a.import_media(sample)
            rows = a.conn.execute("SELECT hdr_format FROM media_streams WHERE media_id=? AND stream_type='video'", (media_id,)).fetchall()
            assert rows and "Dolby Vision" in rows[0][0]
            return {"source_url": url, "bytes": sample.stat().st_size, "sha256": sha256(sample),
                    "configuration": config, "library_hdr": rows[0][0]}
        a.case(f"vision.{name}.download_and_import", download)
        if a.results[-1]["status"] != "passed":
            continue

        def remux(sample=sample):
            row, after = a.run_job(sample, "remux", {})
            assert configuration(after) == configuration(a.probe(sample)), "Dolby Vision configuration changed"
            assert a.frames(Path(row["output_path"])) == a.frames(sample)
            return {"configuration_preserved": True, "decoded_frames_unchanged": True}
        a.case(f"vision.{name}.remux", remux)

        source_hash = sha256(sample)
        for codec in codecs:
            def transcode():
                row, after = a.run_job(sample, "transcode", {"codec": codec})
                return verify_output(sample, row, after)
            a.case(f"vision.{name}.{codec}.transcode_metadata", transcode)

            def composed():
                row, after = a.run_job(sample, "transcode", {"codec": codec,
                    "tracks": [{"path": str(a.fixtures["srt"]), "language": "eng"}]})
                assert len([s for s in after["streams"] if s["codec_type"] == "subtitle"]) == 1
                return verify_output(sample, row, after)
            a.case(f"vision.{name}.{codec}.composed_subtitles_metadata", composed)

            def scale():
                row, after = a.run_job(sample, "downsample", {"codec": codec, "resolution": "1280:720"})
                video = next(s for s in after["streams"] if s["codec_type"] == "video")
                assert (video["width"], video["height"]) == (1280, 720)
                return verify_output(sample, row, after, scaled=True)
            a.case(f"vision.{name}.{codec}.resize_metadata", scale)

            for seek in ("fast", "accurate"):
                def preview():
                    params = {"codec": codec}
                    processor = build_processor("transcode", BuildContext(str(sample), params, 2))
                    processor.preview_start = 0.517
                    processor.preview_duration = 0.6
                    processor.preview_seek_mode = seek
                    row, after = a.run_job(sample, "transcode", params, processor=processor)
                    original, _ = metadata(sample, f"preview-source-{row['id']}")
                    expected = a.root / "fixtures" / f"preview-expected-{row['id']}.bin"
                    edit = expected.with_suffix(".json")
                    # At 60 fps the selected display frames are 32 through 67.
                    edit.write_text(json.dumps({"remove": ["0-31", "68-119"]}), encoding="utf-8")
                    tools.run([tools.dovi, "editor", "-i", original, "-j", edit, "-o", expected])
                    detail = verify_output(sample, row, after, preview=True, rpu_reference=expected)
                    assert detail["frames"] == 36
                    return detail
                a.case(f"vision.{name}.{codec}.preview_{seek}", preview)

        def source_unchanged():
            assert sha256(sample) == source_hash
            return {"sha256": source_hash}
        a.case(f"safety.vision.{name}.source_unchanged", source_unchanged)

    if not sample.exists():
        return

    def rich_source():
        target = a.root / "fixtures/vision-multitrack.mkv"
        a.command([a.ffmpeg, "-v", "error", "-n", "-i", sample, "-i", a.fixtures["base"],
                   "-map", "0:v:0", "-map", "1:a?", "-map", "1:s?", "-map", "1:t?",
                   "-map_metadata", "1", "-map_chapters", "1", "-metadata:s:v:0", "title=DV video",
                   "-c", "copy", target])
        assert configuration(a.probe(target))
        return {"path": str(target)}
    a.case("vision.multitrack_fixture", rich_source)

    for codec in codecs:
        def multitrack():
            source = a.root / "fixtures/vision-multitrack.mkv"
            row, after = a.run_job(source, "transcode", {"codec": codec})
            verify_media(a, source, after, codec="hevc")
            assert next(s for s in after["streams"] if s["codec_type"] == "video")["tags"]["title"] == "DV video"
            return verify_output(source, row, after)
        a.case(f"vision.{codec}.multitrack_chapters_attachments", multitrack)

        def cancellation():
            a.run_job(sample, "transcode", {"codec": codec}, expected="cancelled",
                      cancel_on_progress=True, cancel_after_percent=11)
            assert not list((a.root / "outputs").glob(".film-dovi-*"))
            return {"status": "cancelled", "temporary_workspace_removed": True}
        a.case(f"vision.{codec}.cancel_during_encode", cancellation)

    def inject_failure():
        real_run = VisionTools.run
        def fail_injection(self, args, **kwargs):
            if len(args) > 1 and args[1] == "inject-rpu":
                raise RuntimeError("Injected acceptance failure at RPU assembly")
            return real_run(self, args, **kwargs)
        with patch.object(VisionTools, "run", fail_injection):
            a.run_job(sample, "transcode", {"codec": codecs[0]}, expected="error")
        assert not list((a.root / "outputs").glob(".film-dovi-*"))
        return {"status": "error", "no_output_published": True}
    a.case("vision.injection_failure_cleanup", inject_failure)

    def unsupported():
        for op, params in (("transcode", {"codec": "av1_nvenc"}),
                           ("denoise", {"algo": "hqdn3d"}), ("denoise", {"algo": "bm3d"}),
                           ("subtitle", {"mode": "hard", "tracks": [{"path": str(a.fixtures["srt"])}]})):
            a.run_job(sample, op, params, expected="error")
        return {"unsupported_operations_fail_explicitly": True}
    a.case("vision.unsupported_operations_never_silent", unsupported)
