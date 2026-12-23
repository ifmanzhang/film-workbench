"""Actual Qt calibration workflows and viewport screenshots."""
from pathlib import Path
from unittest.mock import patch


def capture_workflows(a, app, editor, directory, width, height, capture, wait):
    from PyQt6.QtCore import QTime
    from PyQt6.QtWidgets import QDialog
    from src.services.file_fingerprint import fingerprint
    from src.services.subtitle_matching import source_key
    from src.ui.dialogs.embedded_subtitle_dialog import EmbeddedSubtitleDialog
    from src.ui.dialogs.subtitle_text_dialog import SubtitleTextDialog

    source = a.root / f"calibration-ui-{width}.srt"
    source.write_text("1\n00:00:01,000 --> 00:00:01,500\n\u7b2c\u4e00\u53e5\u5bf9\u767d\n\n2\n00:00:02,000 --> 00:00:02,500\n\u7b2c\u4e8c\u53e5\u5bf9\u767d\n", encoding="utf-8")
    dialog = SubtitleTextDialog({"path": str(source)})
    try:
        dialog.resize(width - 240, height - 120)
        dialog.show()
        wait(app, lambda: dialog.document is not None and not dialog.worker.isRunning())
        calibration = dialog.calibration
        calibration.mode.setCurrentIndex(calibration.mode.findData("one"))
        dialog.table.selectRow(0)
        calibration.rows[0][2].click()
        calibration.rows[0][3].setTime(QTime(0, 0, 1, 500))
        assert calibration.value()["anchors"][0] == {"source_ms": 1000, "target_ms": 1500}
        assert "+500" in calibration.summary.text() and dialog.save.isEnabled()
        capture(dialog, directory / "21-calibration-one-anchor.png")
        calibration.mode.setCurrentIndex(calibration.mode.findData("two"))
        dialog.table.selectRow(1)
        calibration.rows[1][2].click()
        calibration.rows[1][3].setTime(QTime(0, 0, 2, 400))
        assert "0.900000" in calibration.summary.text() and dialog.save.isEnabled()
        capture(dialog, directory / "22-calibration-two-anchors.png")
        calibration.rows[1][3].setTime(QTime(0, 0, 1))
        assert not dialog.save.isEnabled()
        capture(dialog, directory / "23-calibration-invalid-anchors.png")
        calibration.rows[1][3].setTime(QTime(0, 0, 2, 400))
        dialog.accept()
        assert dialog.result() == QDialog.DialogCode.Accepted
        editor._apply_params({"mode": "soft", "tracks": [dialog.track], "subtitle_overrides": {str(a.fixtures["base"]): [dialog.track]}})
        collected = editor._collect_params()
        assert collected["tracks"][0]["timing"] == dialog.track["timing"]
        assert collected["subtitle_overrides"][str(a.fixtures["base"])][0]["timing"] == dialog.track["timing"]
        editor._apply_params(collected)
        assert editor._collect_params() == collected
    finally:
        dialog.close()

    editor._apply_params({"mode": "soft", "tracks": []})
    def embedded_exec(selector):
        try:
            selector.resize(width - 200, height - 180)
            selector.show()
            wait(app, lambda: selector.info and not selector.worker.isRunning())
            assert len(selector.streams) == 2
            selector.table.selectRow(1)
            def text_exec(text):
                try:
                    text.resize(width - 240, height - 120)
                    text.show()
                    wait(app, lambda: text.document is not None and not text.worker.isRunning())
                    assert not text.encoding.isEnabled()
                    assert text.model.events and text.model.events[0].plaintext
                    text.calibration.mode.setCurrentIndex(text.calibration.mode.findData("one"))
                    text.calibration.rows[0][2].click()
                    start = text.calibration.value()["anchors"][0]["source_ms"]
                    text.calibration.rows[0][3].setTime(QTime(0, 0).addMSecs(start + 300))
                    capture(text, directory / "24-calibration-embedded-text.png")
                    text.accept()
                    return text.result()
                finally:
                    text.close()
            with patch.object(SubtitleTextDialog, "exec", text_exec):
                selector._edit()
            assert len(selector.records) == 1
            capture(selector, directory / "25-calibration-embedded-tracks.png")
            selector.accept()
            return selector.result()
        finally:
            selector.close()
    with patch.object(EmbeddedSubtitleDialog, "exec", embedded_exec):
        editor._edit_embedded_subtitles()
    values = editor._collect_params()
    records = values["embedded_subtitle_timing"][source_key(str(a.fixtures["base"]))]
    assert records[0]["codec_name"] == "ass" and tuple(records[0]["source_fingerprint"]) == fingerprint(str(a.fixtures["base"]))
    editor._apply_params(values)
    assert editor._collect_params() == values
    from src.ui.dialogs.preflight_dialog import PreflightDialog
    review = PreflightDialog([{"id": a.import_media(a.fixtures["base"]), "path": str(a.fixtures["base"]), "title": "Film"}],
                             "subtitle", values, a.ffprobe, output_root=str(a.root / "calibrated-output"),
                             mkvmerge=a.tool_status["mkvmerge"])
    try:
        review.resize(width - 120, height - 160)
        review.show()
        wait(app, lambda: bool(review.items) and not review.worker.isRunning())
        assert not review.items[0].errors, review.items[0].errors
        assert any("+300" in value for value in review.items[0].changes)
        capture(review, directory / "26-calibration-preflight.png")
    finally:
        review.close()
    # Prove UI-collected calibration can be queued and produces a verified file.
    row, info = a.run_job(a.fixtures["base"], "subtitle", values)
    assert row["status"] == "done" and sum(s["codec_type"] == "subtitle" for s in info["streams"]) == 2
    assert not list(Path(a.root).rglob("film_subtitle_text_*"))
