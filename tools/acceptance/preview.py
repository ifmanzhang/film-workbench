from __future__ import annotations

import hashlib
from pathlib import Path


def render(a, name, operation, params, *, source=None, expected_size=(384, 216), preview_mode="quick"):
    from PyQt6.QtGui import QImage
    from src.ui.render_params import build_render_params_from_process_params
    from src.workers.frame_worker import FrameWorker

    directory = a.root / "frames" / name
    directory.mkdir(parents=True)
    values = build_render_params_from_process_params(a.conn, operation, params)
    values.pop("tags")
    result, errors = [], []
    worker = FrameWorker(a.ffmpeg, str(source or a.fixtures["base"]), 1.0, str(directory), preview_mode=preview_mode, **values)
    worker.finished.connect(lambda *paths: result.extend(paths))
    worker.error.connect(errors.append)
    worker.run()
    assert not errors, "\n".join(errors)
    assert len(result) == 3 and all(result), "Original, processed or difference frame missing"
    hashes = []
    for index, path in enumerate(result):
        image = QImage(path).convertToFormat(QImage.Format.Format_RGB888)
        assert not image.isNull(), f"Cannot read frame: {path}"
        if index == 1:
            assert (image.width(), image.height()) == expected_size
        pixels = image.constBits().asstring(image.sizeInBytes())
        if index < 2:
            assert len(set(pixels)) > 32, f"Blank frame: {path}"
        hashes.append(hashlib.sha256(pixels).hexdigest())
    unchanged = operation in ("remux", "set_default_tracks") or params.get("mode") == "soft"
    if unchanged:
        assert hashes[0] == hashes[1], "A lossless operation altered the preview"
    elif params.get("algo") != "mvtools":
        assert hashes[0] != hashes[1], "Expected a visible change on this test pattern"
    return {"frames": [str(Path(p).relative_to(a.root)) for p in result], "changed": hashes[0] != hashes[1]}


def run(a):
    for codec in ("libx265", "hevc_nvenc", "av1_nvenc"):
        a.case(f"preview.transcode_{codec}", lambda c=codec: render(a, c, "transcode", {"codec": c}))
    for algo in ("hqdn3d", "nlmeans", "nlmeans_opencl", "bm3d_basic", "bm3d_final", "bm3d", "vbm3d", "knlm_cl", "mvtools"):
        a.case(f"preview.denoise_{algo}", lambda v=algo: render(a, v, "denoise", {"algo": v, "codec": "hevc_nvenc", "params": {}}))
    a.case("preview.downsample_and_difference", lambda: render(a, "downsample", "downsample", {"resolution": "192:108"}, expected_size=(192, 108)))
    for kind in ("srt", "ass"):
        a.case(f"preview.hard_{kind}", lambda k=kind: render(a, "hard_" + k, "subtitle", {
            "mode": "hard", "codec": "libx265", "cq": 32,
            "tracks": [{"path": str(a.fixtures[k])}],
        }))
    for op, params in (("remux", {}), ("set_default_tracks", {}), ("subtitle", {"mode": "soft"})):
        a.case(f"preview.unchanged_{op}", lambda o=op, p=params: render(a, "copy_" + o, o, p))
    for algo in ("hqdn3d", "bm3d", "nlmeans_opencl", "bm3d_final", "vbm3d", "knlm_cl", "mvtools"):
        a.case(f"preview.encoded_composition.{algo}", lambda v=algo: render(a, "encoded_" + v, "denoise", {
            "algo": v, "codec": "hevc_nvenc", "resolution": "192:108"}, expected_size=(192, 108), preview_mode="encoded"))
    for codec in ("libx265", "hevc_nvenc", "av1_nvenc"):
        a.case(f"preview.encoded.{codec}", lambda c=codec: render(a, "encoded_" + c, "transcode", {"codec": c}, preview_mode="encoded"))
    a.case("preview.encoded_hdr10_sdr_display", lambda: render(a, "encoded_hdr", "downsample", {
        "codec": "hevc_nvenc", "resolution": "192:108"}, source=a.fixtures["hdr"], expected_size=(192, 108), preview_mode="encoded"))
    for kind in ("srt", "ass"):
        a.case(f"preview.encoded_hard_{kind}", lambda k=kind: render(a, "encoded_hard_" + k, "subtitle", {
            "mode": "hard", "codec": "libx265", "tracks": [{"path": str(a.fixtures[k])}]}, preview_mode="encoded"))
