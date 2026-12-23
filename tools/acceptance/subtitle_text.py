"""Real soft/burn/preview verification for disposable legacy-encoded subtitles."""
from pathlib import Path

from .support import sha256


def run(a):
    import pysubs2
    from src.services.preflight import inspect_file
    root = a.root / "subtitle-encodings"
    root.mkdir()
    text = "1\n00:00:00,500 --> 00:00:02,500\n\u4e2d\u6587\u5b57\u5e55\n"
    paths = {}
    for encoding in ("utf-8", "utf-16", "gb18030", "big5"):
        path = root / f"{encoding}.srt"
        path.write_bytes(text.encode(encoding))
        paths[encoding] = path
    before = {p: sha256(p) for p in paths.values()}

    def parameters(encoding, mode="soft"):
        track = {"path": str(paths[encoding]), "language": "chi", "encoding": encoding if encoding in {"gb18030", "big5"} else "auto"}
        return {"mode": mode, "tracks": [track], **({"codec": "libx265", "cq": 30} if mode == "hard" else {})}

    def soft(encoding):
        params = parameters(encoding)
        item = inspect_file({"id": 1, "path": str(a.fixtures["base"])}, "subtitle", params, a.ffprobe,
                            output_root=str(a.root / "encoding-output"))
        assert not item.errors, item.errors
        row, info = a.run_job(a.fixtures["base"], "subtitle", item.params)
        index = sum(s["codec_type"] == "subtitle" for s in info["streams"]) - 1
        result = a.command([a.ffmpeg, "-v", "error", "-i", row["output_path"], "-map", f"0:s:{index}", "-f", "srt", "-"])
        cues = pysubs2.SSAFile.from_string(result.stdout.decode("utf-8-sig"), format_="srt")
        assert cues[0].text == "\u4e2d\u6587\u5b57\u5e55" and abs(cues[0].start - 500) < 30
        assert a.frames(Path(row["output_path"])) == a.frames(a.fixtures["base"])
        return {"decoded_text_preserved": True, "video_lossless": True}
    for encoding in paths:
        a.case("subtitle_encoding.soft_" + encoding, lambda e=encoding: soft(e))

    def ambiguous():
        params = parameters("gb18030")
        params["tracks"][0].pop("encoding")
        item = inspect_file({"id": 1, "path": str(a.fixtures["base"])}, "subtitle", params, a.ffprobe)
        assert item.errors and any("编码" in x for x in item.errors)
        return {"unconfirmed_legacy_encoding_blocked": True}
    a.case("subtitle_encoding.unconfirmed_preflight", ambiguous)

    def burn():
        outputs = [a.run_job(a.fixtures["base"], "subtitle", parameters(e, "hard"))[0] for e in ("utf-8", "gb18030")]
        assert a.frames(Path(outputs[0]["output_path"])) == a.frames(Path(outputs[1]["output_path"]))
        return {"matches_utf8_reference": True}
    a.case("subtitle_encoding.hard_matches_utf8", burn)

    def preview(mode):
        from PyQt6.QtGui import QImage
        from src.ui.render_params import build_render_params_from_process_params
        from src.workers.frame_worker import FrameWorker
        images = []
        for encoding in ("utf-8", "big5"):
            directory = root / (mode + encoding)
            directory.mkdir()
            params = parameters(encoding, "hard")
            if encoding == "big5":
                params["subtitle_overrides"] = {str(a.fixtures["base"]): params.pop("tracks")}
            options = build_render_params_from_process_params(a.conn, "subtitle", params)
            options.pop("tags")
            worker = FrameWorker(a.ffmpeg, str(a.fixtures["base"]), 1, str(directory), preview_mode=mode, **options)
            done, errors = [], []
            worker.finished.connect(lambda *values: done.extend(values))
            worker.error.connect(errors.append)
            worker.run()
            assert done and not errors, errors
            images.append(QImage(done[1]))
        assert not images[0].isNull() and images[0] == images[1]
        return {"per_file_override_preview_matches_utf8": True}
    for mode in ("quick", "encoded"):
        a.case("subtitle_encoding.preview_" + mode, lambda m=mode: preview(m))

    def unchanged():
        assert all(sha256(p) == digest for p, digest in before.items())
        assert not list(a.root.rglob("film_sub_burn_*"))
        return {"original_subtitles_unchanged": True, "copies_cleaned": True}
    a.case("subtitle_encoding.originals_and_cleanup", unchanged)
