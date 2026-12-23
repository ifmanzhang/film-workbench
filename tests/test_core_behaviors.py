from __future__ import annotations

import os
import sqlite3
import struct
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

_TEST_DIRECTORY = tempfile.TemporaryDirectory(prefix="film_core_unit_")
TEST_DB = Path(_TEST_DIRECTORY.name) / "film.db"
os.environ["FILM_DB_PATH"] = str(TEST_DB)

from src.core.database import (  # noqa: E402
    get_connection,
    init_db,
    recover_interrupted_jobs,
    transaction,
    update_job_status,
)
from src.core.scanner import scan_directory, scan_files  # noqa: E402
from src.processors import BuildContext, build_processor  # noqa: E402
from src.processors.base import BaseProcessor, ProcessorCancelled  # noqa: E402
from src.processors.default_tracks import SetDefaultTracks  # noqa: E402
from src.processors.denoise import DenoiseVapourSynth  # noqa: E402
from src.processors.remux_bluray import RemuxBluray  # noqa: E402
from src.processors.subtitle import HardSubtitleBurn  # noqa: E402
from src.services.bluray_source import bluray_source_params  # noqa: E402
from src.services.default_track_flags import resolve_default_track_flags  # noqa: E402
from src.services.default_track_coverage import count_matching_media  # noqa: E402
from src.services.file_fingerprint import fingerprint  # noqa: E402
from src.services.language_codes import lang_matches  # noqa: E402
from src.services.iso_mounter import (  # noqa: E402
    IsoMountCancelled,
    IsoMountError,
    mount_iso,
    mounted_iso,
    unmount_iso,
)
from src.services.mpls_parser import MplsInfo  # noqa: E402
from src.services.mpls_parser import parse_mpls  # noqa: E402
from src.services.output_naming import (  # noqa: E402
    resolve_output_dir,
    resolve_output_preview,
    resolve_output_stem,
    sanitize_path_component,
    sanitize_stem,
)
from src.services.safe_output import (  # noqa: E402
    partial_path,
    release_output_path,
    reserve_output_path,
    resolve_output_path,
)
from src.services.subtitle_coverage import count_subtitle_matches  # noqa: E402
from src.services.subtitle_finder import find_subtitles_in_folder  # noqa: E402
from src.services.subtitle_params import resolve_subtitle_folder_tracks  # noqa: E402
from src.services.tool_finder import ToolStatus, detect_tools  # noqa: E402
from src.workers.frame_worker.process_runner import (  # noqa: E402
    CommandCancelled,
    run_command,
)
from src.workers.frame_worker.vs_extract import (  # noqa: E402
    extract_via_vs,
    vspipe_range_to_frame,
)
from src.ui.job_messages import format_job_finished_message  # noqa: E402
from src.ui.process_modes import (  # noqa: E402
    derive_operation,
    is_default_tracks_only,
    preset_params_error,
    process_configuration_error,
)
from src.ui.render_params import build_render_params_from_process_params  # noqa: E402
from src.ui.thread_lifecycle import stop_worker  # noqa: E402

try:
    from src.core.job_queue import JobQueue, JobWorker  # noqa: E402
    from src.workers.episode_match import EpisodeMatchWorker  # noqa: E402
    from src.workers.frame_worker import FrameWorker  # noqa: E402
    from src.workers.scan_worker import ScanWorker  # noqa: E402
    from src.workers.tool_detect_worker import ToolDetectWorker  # noqa: E402
    HAS_QT = True
except ModuleNotFoundError as exc:
    if exc.name != "PyQt6":
        raise
    JobQueue = None
    JobWorker = None
    EpisodeMatchWorker = None
    FrameWorker = None
    ScanWorker = None
    ToolDetectWorker = None
    HAS_QT = False


class _InPlaceProcessor:
    output_mode = "in_place"

    def __init__(self) -> None:
        self.ran = False
        self.hooked = False

    def run(self, progress_cb=None, log_cb=None) -> None:
        self.ran = True
        if log_cb:
            log_cb("fake in-place processor ran")

    def cancel(self) -> None:
        return None

    def on_success(self, conn, job_row) -> None:
        self.hooked = True
        conn.execute(
            "INSERT OR REPLACE INTO app_settings (key, value) VALUES ('hook_seen', ?)",
            (str(job_row["id"]),),
        )


class _CancellingProcessor(_InPlaceProcessor):
    def run(self, progress_cb=None, log_cb=None) -> None:
        raise ProcessorCancelled("已取消")


class _NoVisualOutputProcessor(_InPlaceProcessor):
    output_mode = "no_visual_output"

    def run(self, progress_cb=None, log_cb=None) -> None:
        self.ran = True
        if log_cb:
            log_cb("fake no-output processor ran")


class _FileProcessor:
    output_mode = "file"

    def __init__(self, outcome: str = "success") -> None:
        self.outcome = outcome
        self.output_path = ""
        self.cleaned = False
        self.ran = False

    def run(self, progress_cb=None, log_cb=None) -> None:
        self.ran = True
        Path(self.output_path).write_text("temporary media", encoding="utf-8")
        if self.outcome == "cancelled":
            raise ProcessorCancelled("已取消")
        if self.outcome == "error":
            raise RuntimeError("processor failed")

    def cancel(self) -> None:
        return None

    def cleanup(self) -> None:
        self.cleaned = True


class _FakeSection:
    def __init__(self, active: bool) -> None:
        self._active = active

    def is_active(self) -> bool:
        return self._active


class _FakeLineEdit:
    def __init__(self, value: str = "") -> None:
        self._value = value

    def text(self) -> str:
        return self._value


class _FakeCombo:
    def __init__(self, value: str) -> None:
        self._value = value

    def currentData(self) -> str:
        return self._value


class _FakeSpin:
    def __init__(self, value: int) -> None:
        self._value = value

    def value(self) -> int:
        return self._value


class _FakeCheck:
    def __init__(self, checked: bool) -> None:
        self._checked = checked

    def isChecked(self) -> bool:
        return self._checked


class CoreBehaviorTests(unittest.TestCase):
    def setUp(self) -> None:
        TEST_DB.unlink(missing_ok=True)
        init_db(TEST_DB)
        self.conn = get_connection(TEST_DB)
        with transaction(self.conn):
            self.conn.execute(
                """INSERT INTO media_files
                   (id, path, title, media_type, duration_sec, file_size_bytes, container)
                   VALUES (1, 'D:/Media/sample.mkv', 'Sample', 'movie', 10, 100, 'mkv')"""
            )
            self.conn.execute(
                """INSERT INTO processing_jobs
                   (id, file_id, operation, params, command, status, progress)
                   VALUES (1, 1, 'set_default_tracks', '{}', '[]', 'pending', 0)"""
            )

    def tearDown(self) -> None:
        self.conn.close()
        TEST_DB.unlink(missing_ok=True)

    def test_in_place_job_finishes_without_output_validation(self) -> None:
        if not HAS_QT:
            self.skipTest("PyQt6 is not installed in this Python environment")
        processor = _InPlaceProcessor()
        JobWorker(1, processor, "").run()

        row = self.conn.execute(
            "SELECT status, progress, output_path FROM processing_jobs WHERE id=1"
        ).fetchone()
        hook = self.conn.execute(
            "SELECT value FROM app_settings WHERE key='hook_seen'"
        ).fetchone()
        self.assertTrue(processor.ran)
        self.assertTrue(processor.hooked)
        self.assertEqual(row["status"], "done")
        self.assertEqual(row["progress"], 100)
        self.assertEqual(Path(row["output_path"]), Path("D:/Media/sample.mkv"))
        self.assertEqual(hook["value"], "1")

    def test_scan_directory_honors_cancel_before_processing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            media_dir = root / "media"
            media_dir.mkdir()
            (media_dir / "sample.mkv").write_bytes(b"sample")
            db_path = root / "scan.db"
            init_db(db_path)

            with mock.patch("src.core.scanner.probe") as probe:
                ids = scan_directory(
                    media_dir,
                    db_path=db_path,
                    cancel_cb=lambda: True,
                )

            conn = get_connection(db_path)
            try:
                count = conn.execute("SELECT COUNT(*) FROM media_files").fetchone()[0]
            finally:
                conn.close()
            self.assertEqual(ids, [])
            self.assertEqual(count, 0)
            probe.assert_not_called()

    def test_scan_files_only_imports_explicit_supported_paths(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            selected = root / "selected.mkv"
            sibling = root / "sibling.mkv"
            unsupported = root / "notes.txt"
            selected.write_bytes(b"selected")
            sibling.write_bytes(b"sibling")
            unsupported.write_text("notes", encoding="utf-8")
            db_path = root / "scan.db"
            init_db(db_path)
            progress: list[tuple[int, int, str]] = []

            with mock.patch(
                "src.core.scanner.probe",
                return_value={"duration_sec": 1.0, "container": "mkv", "streams": []},
            ) as probe:
                ids = scan_files(
                    [selected, selected, unsupported],
                    db_path=db_path,
                    progress_cb=lambda current, total, name: progress.append(
                        (current, total, name)
                    ),
                )

            conn = get_connection(db_path)
            try:
                paths = [
                    row["path"]
                    for row in conn.execute(
                        "SELECT path FROM media_files ORDER BY id"
                    ).fetchall()
                ]
            finally:
                conn.close()

            self.assertEqual(len(ids), 1)
            self.assertEqual(paths, [str(selected.resolve())])
            self.assertNotIn(str(sibling), paths)
            self.assertEqual(progress, [(1, 1, "selected.mkv")])
            probe.assert_called_once_with(str(selected.resolve()))

    def test_scan_worker_reports_preflight_cancellation(self) -> None:
        if not HAS_QT:
            self.skipTest("PyQt6 is not installed in this Python environment")

        class InterruptedScanWorker(ScanWorker):
            def isInterruptionRequested(self) -> bool:
                return True

        worker = InterruptedScanWorker("unused")
        cancelled_counts: list[int] = []
        completed_counts: list[int] = []
        worker.cancelled.connect(cancelled_counts.append)
        worker.finished.connect(completed_counts.append)

        worker.run()

        self.assertEqual(cancelled_counts, [0])
        self.assertEqual(completed_counts, [])

    def test_episode_match_stops_after_cancelled_tmdb_search(self) -> None:
        if not HAS_QT:
            self.skipTest("PyQt6 is not installed in this Python environment")

        with transaction(self.conn):
            self.conn.execute(
                "UPDATE media_files SET path='D:/Shows/Sample.Show.S01E01.mkv' "
                "WHERE id=1"
            )

        class InterruptedMatchWorker(EpisodeMatchWorker):
            interrupted = False

            def isInterruptionRequested(self) -> bool:
                return self.interrupted

        worker = InterruptedMatchWorker(
            media_ids=[1],
            conn_path=str(TEST_DB),
            api_key="test-key",
            language="zh-CN",
            show_ids={},
        )
        cancelled: list[bool] = []
        results: list[dict] = []
        worker.cancelled.connect(lambda: cancelled.append(True))
        worker.result.connect(results.append)

        def cancel_after_search(*_args, **_kwargs):
            worker.interrupted = True
            return [{"id": 42, "name": "示例剧", "original_name": "Sample Show"}]

        with (
            mock.patch("src.services.tmdb.search_tv", side_effect=cancel_after_search),
            mock.patch("src.services.tmdb.get_season") as get_season,
        ):
            worker.run()

        self.assertEqual(cancelled, [True])
        self.assertEqual(results, [])
        get_season.assert_not_called()

    def test_tool_detection_stops_between_external_probes(self) -> None:
        state = {"cancelled": False}

        def finish_first_probe(*_args, **_kwargs):
            state["cancelled"] = True
            return True

        with (
            mock.patch(
                "src.services.tool_finder._find_tool",
                side_effect=["ffmpeg", "mkvmerge", "mkvpropedit"],
            ),
            mock.patch(
                "src.services.tool_finder._check_tool_version",
                side_effect=finish_first_probe,
            ) as check_version,
            mock.patch("src.services.tool_finder.probe_av1_nvenc") as probe_av1,
        ):
            status = detect_tools(cancel_cb=lambda: state["cancelled"])

        self.assertTrue(status.ffmpeg_ok)
        self.assertEqual(check_version.call_count, 1)
        probe_av1.assert_not_called()

    def test_tool_detect_worker_discards_cancelled_partial_status(self) -> None:
        if not HAS_QT:
            self.skipTest("PyQt6 is not installed in this Python environment")

        class InterruptedToolWorker(ToolDetectWorker):
            interrupted = False

            def isInterruptionRequested(self) -> bool:
                return self.interrupted

        worker = InterruptedToolWorker("", "", "")
        completed: list[ToolStatus] = []
        cancelled: list[bool] = []
        worker.done.connect(completed.append)
        worker.cancelled.connect(lambda: cancelled.append(True))

        def cancel_during_detection(**_kwargs):
            worker.interrupted = True
            return ToolStatus(ffmpeg="ffmpeg", ffmpeg_ok=True)

        with mock.patch(
            "src.workers.tool_detect_worker.detect_tools",
            side_effect=cancel_during_detection,
        ):
            worker.run()

        self.assertEqual(completed, [])
        self.assertEqual(cancelled, [True])

    def test_preview_command_runner_reaps_cancelled_process(self) -> None:
        checks = iter((False, True))
        started = time.monotonic()

        with self.assertRaisesRegex(CommandCancelled, "预览已取消"):
            run_command(
                [sys.executable, "-c", "import time; time.sleep(30)"],
                timeout=30,
                cancel_cb=lambda: next(checks, True),
            )

        self.assertLess(time.monotonic() - started, 3.0)

    def test_preview_command_runner_preserves_captured_output(self) -> None:
        result = run_command(
            [sys.executable, "-c", "print('preview-ok')"],
            timeout=5,
            text=True,
        )

        self.assertEqual(result.returncode, 0)
        self.assertEqual(result.stdout.strip(), "preview-ok")
        self.assertEqual(result.stderr, "")

    def test_frame_worker_helpers_do_not_eagerly_require_qt(self) -> None:
        script = """
import builtins

original_import = builtins.__import__

def without_qt(name, *args, **kwargs):
    if name == 'PyQt6' or name.startswith('PyQt6.'):
        error = ModuleNotFoundError("No module named 'PyQt6'")
        error.name = 'PyQt6'
        raise error
    return original_import(name, *args, **kwargs)

builtins.__import__ = without_qt
from src.workers.frame_worker.process_runner import run_command
from src.workers.frame_worker.vs_extract import vspipe_range_to_frame
assert callable(run_command)
assert callable(vspipe_range_to_frame)
"""
        result = subprocess.run(
            [sys.executable, "-c", script],
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=10,
        )

        self.assertEqual(result.returncode, 0, result.stderr)

    def test_frame_worker_reports_preflight_cancellation(self) -> None:
        if not HAS_QT:
            self.skipTest("PyQt6 is not installed in this Python environment")

        class InterruptedFrameWorker(FrameWorker):
            def isInterruptionRequested(self) -> bool:
                return True

        with tempfile.TemporaryDirectory() as tmp:
            worker = InterruptedFrameWorker(
                ffmpeg="ffmpeg",
                video="sample.mkv",
                time_sec=0,
                tmp_dir=tmp,
            )
            cancelled: list[bool] = []
            errors: list[str] = []
            worker.cancelled.connect(lambda: cancelled.append(True))
            worker.error.connect(errors.append)

            worker.run()

        self.assertEqual(cancelled, [True])
        self.assertEqual(errors, [])

    def test_vs_preview_reaps_vspipe_when_ffmpeg_launch_fails(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            log_path = str(Path(tmp) / "vspipe.log")
            vspipe_proc = mock.Mock()
            vspipe_proc.poll.return_value = None
            vspipe_proc.stdout = mock.Mock()

            with mock.patch(
                "src.workers.frame_worker.vs_extract.subprocess.Popen",
                side_effect=[vspipe_proc, OSError("ffmpeg unavailable")],
            ) as popen:
                with self.assertRaisesRegex(OSError, "ffmpeg unavailable"):
                    vspipe_range_to_frame(
                        "ffmpeg", "vspipe", "preview.vpy", 0, 0, 0,
                        str(Path(tmp) / "frame.png"), log_path,
                    )

            self.assertEqual(popen.call_count, 2)
            vspipe_proc.stdout.close.assert_called_once()
            vspipe_proc.terminate.assert_called_once()
            vspipe_proc.wait.assert_called_once_with(timeout=2.0)

    def test_vs_preview_honors_cancel_between_process_launches(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state = {"cancelled": False}
            vspipe_proc = mock.Mock()
            vspipe_proc.poll.return_value = None
            vspipe_proc.stdout = mock.Mock()

            def launch_vspipe(*_args, **_kwargs):
                state["cancelled"] = True
                return vspipe_proc

            with mock.patch(
                "src.workers.frame_worker.vs_extract.subprocess.Popen",
                side_effect=launch_vspipe,
            ) as popen:
                with self.assertRaisesRegex(CommandCancelled, "预览已取消"):
                    vspipe_range_to_frame(
                        "ffmpeg", "vspipe", "preview.vpy", 0, 0, 0,
                        str(Path(tmp) / "frame.png"),
                        str(Path(tmp) / "vspipe.log"),
                        cancel_cb=lambda: state["cancelled"],
                    )

            popen.assert_called_once()
            vspipe_proc.terminate.assert_called_once()
            vspipe_proc.wait.assert_called_once_with(timeout=2.0)

    def test_vs_preview_rejects_missing_original_comparison_frame(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            params = {
                "vspipe": "vspipe",
                "method": "bm3d",
                "method_params": {},
                "source_filter": "lsmas.LWLibavSource",
            }
            with (
                mock.patch(
                    "src.workers.frame_worker.vs_extract.probe_video_info",
                    return_value=(24.0, 0.0, 10.0),
                ),
                mock.patch(
                    "src.workers.frame_worker.vs_extract.vspipe_range_to_frame",
                    side_effect=[(True, ""), (False, "source frame failed")],
                ) as extract_frame,
                mock.patch(
                    "src.workers.frame_worker.vs_extract.friendly_vs_error",
                    return_value="friendly source-frame error",
                ),
            ):
                ok, error = extract_via_vs(
                    "ffmpeg",
                    "sample.mkv",
                    1.0,
                    tmp,
                    params,
                    str(Path(tmp) / "orig.png"),
                    str(Path(tmp) / "proc.png"),
                )

        self.assertFalse(ok)
        self.assertEqual(error, "friendly source-frame error")
        self.assertEqual(extract_frame.call_count, 2)

    def test_no_visual_output_job_finishes_with_empty_output_path(self) -> None:
        if not HAS_QT:
            self.skipTest("PyQt6 is not installed in this Python environment")
        processor = _NoVisualOutputProcessor()
        JobWorker(1, processor, "").run()

        row = self.conn.execute(
            "SELECT status, progress, output_path FROM processing_jobs WHERE id=1"
        ).fetchone()
        hook = self.conn.execute(
            "SELECT value FROM app_settings WHERE key='hook_seen'"
        ).fetchone()
        self.assertTrue(processor.ran)
        self.assertTrue(processor.hooked)
        self.assertEqual(row["status"], "done")
        self.assertEqual(row["progress"], 100)
        self.assertEqual(row["output_path"], "")
        self.assertEqual(hook["value"], "1")

    def test_cancelled_processor_writes_cancelled_status(self) -> None:
        if not HAS_QT:
            self.skipTest("PyQt6 is not installed in this Python environment")
        JobWorker(1, _CancellingProcessor(), "").run()
        row = self.conn.execute(
            "SELECT status, error_msg FROM processing_jobs WHERE id=1"
        ).fetchone()
        self.assertEqual(row["status"], "cancelled")
        self.assertIn("已取消", row["error_msg"])

    def test_file_job_validates_partial_before_publishing_output(self) -> None:
        if not HAS_QT:
            self.skipTest("PyQt6 is not installed in this Python environment")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            final = root / "Sample.mkv"
            part = partial_path(final)
            processor = _FileProcessor()

            def validate(path, _ffprobe):
                self.assertEqual(path, part)
                self.assertTrue(part.exists())
                self.assertFalse(final.exists())
                return True, ""

            with mock.patch("src.core.job_queue.validate_output", side_effect=validate):
                JobWorker(1, processor, str(root), "Sample").run()

            row = self.conn.execute(
                "SELECT status, output_path FROM processing_jobs WHERE id=1"
            ).fetchone()
            self.assertTrue(processor.cleaned)
            self.assertFalse(part.exists())
            self.assertEqual(final.read_text(encoding="utf-8"), "temporary media")
            self.assertEqual(row["status"], "done")
            self.assertEqual(Path(row["output_path"]), final)

    def test_file_job_cleans_partial_after_cancellation(self) -> None:
        if not HAS_QT:
            self.skipTest("PyQt6 is not installed in this Python environment")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            processor = _FileProcessor("cancelled")
            with mock.patch("src.core.job_queue.validate_output") as validate:
                JobWorker(1, processor, str(root), "Sample").run()

            row = self.conn.execute(
                "SELECT status FROM processing_jobs WHERE id=1"
            ).fetchone()
            validate.assert_not_called()
            self.assertTrue(processor.cleaned)
            self.assertEqual(row["status"], "cancelled")
            self.assertFalse((root / "Sample.partial.mkv").exists())
            self.assertFalse((root / "Sample.mkv").exists())

            reservation = reserve_output_path(root, "Sample", ".mkv")
            try:
                self.assertEqual(reservation, root / "Sample.mkv")
            finally:
                release_output_path(reservation)

    def test_cancel_during_validation_does_not_publish_output(self) -> None:
        if not HAS_QT:
            self.skipTest("PyQt6 is not installed in this Python environment")
        with tempfile.TemporaryDirectory() as tmp:
            worker = JobWorker(1, _FileProcessor(), tmp, "late-cancel")

            def cancel_during_validation(*_args):
                worker.cancel()
                return True, ""

            with mock.patch("src.core.job_queue.validate_output", side_effect=cancel_during_validation):
                worker.run()
            row = self.conn.execute("SELECT status, output_path FROM processing_jobs WHERE id=1").fetchone()
            self.assertEqual(row["status"], "cancelled")
            self.assertFalse(row["output_path"])
            self.assertEqual(list(Path(tmp).glob("*.mkv")), [])

    def test_tmdb_transport_errors_do_not_poison_show_cache(self) -> None:
        if not HAS_QT:
            self.skipTest("PyQt6 is not installed in this Python environment")
        self.conn.execute("UPDATE media_files SET path='D:/Sample.Show.S01E01.mkv' WHERE id=1")
        self.conn.commit()
        cache, errors, results = {}, [], []
        worker = EpisodeMatchWorker([1], str(TEST_DB), "invalid", "en-US", cache)
        worker.error.connect(errors.append)
        worker.result.connect(results.append)
        with mock.patch("src.services.tmdb.search_tv", side_effect=RuntimeError("TMDB HTTP 401")):
            worker.run()
        self.assertEqual(errors, ["TMDB HTTP 401"])
        self.assertEqual(cache, {})
        self.assertEqual(results, [])

    def test_job_cancelled_before_start_never_runs_processor(self) -> None:
        if not HAS_QT:
            self.skipTest("PyQt6 is not installed in this Python environment")
        with tempfile.TemporaryDirectory() as tmp:
            processor = _FileProcessor()
            worker = JobWorker(1, processor, tmp, "Sample")

            worker.cancel()
            worker.run()

            row = self.conn.execute(
                "SELECT status, error_msg FROM processing_jobs WHERE id=1"
            ).fetchone()
            self.assertFalse(processor.ran)
            self.assertTrue(processor.cleaned)
            self.assertEqual(row["status"], "cancelled")
            self.assertIn("已取消", row["error_msg"])
            self.assertEqual(list(Path(tmp).iterdir()), [])

    def test_base_processor_honors_cancellation_before_process_launch(self) -> None:
        processor = SetDefaultTracks("sample.mkv", [(1, 1)], [])
        processor.cancel()

        with mock.patch("src.processors.base.subprocess.Popen") as popen:
            with self.assertRaisesRegex(ProcessorCancelled, "已取消"):
                processor.run()

        popen.assert_not_called()

    def test_vapoursynth_honors_cancellation_before_setup(self) -> None:
        processor = DenoiseVapourSynth("sample.mkv")
        processor.cancel()

        with (
            mock.patch(
                "src.processors.denoise.vapoursynth.tempfile.mkdtemp"
            ) as mkdtemp,
            mock.patch(
                "src.processors.denoise.vapoursynth.subprocess.Popen"
            ) as popen,
        ):
            with self.assertRaisesRegex(ProcessorCancelled, "已取消"):
                processor.run()

        mkdtemp.assert_not_called()
        popen.assert_not_called()

    def test_vapoursynth_reaps_vspipe_when_ffmpeg_launch_fails(self) -> None:
        with tempfile.TemporaryDirectory() as parent:
            tmp_dir = Path(parent) / "pipeline"
            tmp_dir.mkdir()
            processor = DenoiseVapourSynth("sample.mkv")
            vspipe_proc = mock.Mock()
            vspipe_proc.poll.return_value = None
            vspipe_proc.stdout = mock.Mock()

            with (
                mock.patch("src.processors.dolby_vision.VisionTools.probe", return_value={"streams": []}),
                mock.patch(
                    "src.processors.denoise.vapoursynth.tempfile.mkdtemp",
                    return_value=str(tmp_dir),
                ),
                mock.patch.object(
                    processor, "_generate_vpy", return_value=str(tmp_dir / "test.vpy")
                ),
                mock.patch.object(processor, "find_tool", return_value="vspipe"),
                mock.patch.object(processor, "build_cmd", return_value=["ffmpeg"]),
                mock.patch(
                    "src.processors.denoise.vapoursynth.subprocess.Popen",
                    side_effect=[vspipe_proc, OSError("ffmpeg unavailable")],
                ),
            ):
                with self.assertRaisesRegex(OSError, "ffmpeg unavailable"):
                    processor.run()

            vspipe_proc.stdout.close.assert_called_once()
            vspipe_proc.terminate.assert_called_once()
            vspipe_proc.wait.assert_called_once_with(timeout=3.0)
            self.assertIsNone(processor._vspipe_proc)
            self.assertIsNone(processor._proc)
            self.assertFalse(tmp_dir.exists())

    def test_vapoursynth_honors_cancel_during_vspipe_launch(self) -> None:
        with tempfile.TemporaryDirectory() as parent:
            tmp_dir = Path(parent) / "pipeline"
            tmp_dir.mkdir()
            processor = DenoiseVapourSynth("sample.mkv")
            vspipe_proc = mock.Mock()
            vspipe_proc.poll.return_value = None
            vspipe_proc.stdout = mock.Mock()

            def launch_vspipe(*_args, **_kwargs):
                processor.cancel()
                return vspipe_proc

            with (
                mock.patch("src.processors.dolby_vision.VisionTools.probe", return_value={"streams": []}),
                mock.patch(
                    "src.processors.denoise.vapoursynth.tempfile.mkdtemp",
                    return_value=str(tmp_dir),
                ),
                mock.patch.object(
                    processor, "_generate_vpy", return_value=str(tmp_dir / "test.vpy")
                ),
                mock.patch.object(processor, "find_tool", return_value="vspipe"),
                mock.patch.object(processor, "build_cmd", return_value=["ffmpeg"]),
                mock.patch(
                    "src.processors.denoise.vapoursynth.subprocess.Popen",
                    side_effect=launch_vspipe,
                ) as popen,
            ):
                with self.assertRaisesRegex(ProcessorCancelled, "已取消"):
                    processor.run()

            popen.assert_called_once()
            vspipe_proc.terminate.assert_called_once()
            vspipe_proc.wait.assert_called_once_with(timeout=3.0)
            self.assertIsNone(processor._vspipe_proc)
            self.assertIsNone(processor._proc)
            self.assertFalse(tmp_dir.exists())

    def test_job_worker_reports_missing_job_explicitly(self) -> None:
        if not HAS_QT:
            self.skipTest("PyQt6 is not installed in this Python environment")
        worker = JobWorker(999, _FileProcessor(), "")

        with self.assertRaisesRegex(RuntimeError, "任务 #999 不存在或已被删除"):
            worker._run_processor(lambda _line: None)

    def test_job_queue_shutdown_cancels_waits_and_rejects_new_work(self) -> None:
        if not HAS_QT:
            self.skipTest("PyQt6 is not installed in this Python environment")
        from PyQt6.QtCore import QThreadPool

        queue = JobQueue()
        self.assertIsNot(queue._pool, QThreadPool.globalInstance())
        worker = mock.Mock()
        pool = mock.Mock()
        pool.waitForDone.return_value = True
        pool.activeThreadCount.return_value = 0
        queue._workers[1] = worker
        queue._pool = pool

        self.assertTrue(queue.shutdown(timeout_ms=1234))

        worker.cancel.assert_called_once()
        pool.waitForDone.assert_called_once_with(1234)
        self.assertEqual(queue.active_count(), 0)
        self.assertTrue(queue.is_idle())
        with self.assertRaisesRegex(RuntimeError, "任务队列正在关闭"):
            queue.submit(2, object())

    def test_stop_worker_uses_interruption_for_plain_qthreads(self) -> None:
        worker = mock.Mock()
        worker.isRunning.return_value = True
        worker.wait.return_value = True
        del worker.cancel

        self.assertTrue(stop_worker(worker, timeout_ms=321))

        worker.requestInterruption.assert_called_once()
        worker.wait.assert_called_once_with(321)

    def test_job_worker_accepts_unchanged_fingerprinted_input(self) -> None:
        if not HAS_QT:
            self.skipTest("PyQt6 is not installed in this Python environment")
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "source.mkv"
            source.write_bytes(b"stable media sample")
            expected, method = fingerprint(str(source))
            with transaction(self.conn):
                self.conn.execute(
                    "UPDATE media_files SET path=? WHERE id=1", (str(source),)
                )
                self.conn.execute(
                    "UPDATE processing_jobs SET input_fingerprint=?, "
                    "input_fingerprint_method=? WHERE id=1",
                    (expected, method),
                )

            processor = _InPlaceProcessor()
            JobWorker(1, processor, "").run()

            row = self.conn.execute(
                "SELECT status FROM processing_jobs WHERE id=1"
            ).fetchone()
            self.assertTrue(processor.ran)
            self.assertEqual(row["status"], "done")

    def test_job_worker_rejects_input_changed_after_queueing(self) -> None:
        if not HAS_QT:
            self.skipTest("PyQt6 is not installed in this Python environment")
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "source.mkv"
            source.write_bytes(b"original media sample")
            expected, method = fingerprint(str(source))
            with transaction(self.conn):
                self.conn.execute(
                    "UPDATE media_files SET path=? WHERE id=1", (str(source),)
                )
                self.conn.execute(
                    "UPDATE processing_jobs SET input_fingerprint=?, "
                    "input_fingerprint_method=? WHERE id=1",
                    (expected, method),
                )
            source.write_bytes(b"replacement media sample")

            processor = _FileProcessor()
            JobWorker(1, processor, tmp).run()

            row = self.conn.execute(
                "SELECT status, error_msg FROM processing_jobs WHERE id=1"
            ).fetchone()
            self.assertFalse(processor.ran)
            self.assertTrue(processor.cleaned)
            self.assertEqual(row["status"], "error")
            self.assertIn("源文件自任务入队后已发生变化", row["error_msg"])
            self.assertEqual(list(Path(tmp).glob("*.partial.mkv")), [])

    def test_file_job_cleans_partial_after_processor_error(self) -> None:
        if not HAS_QT:
            self.skipTest("PyQt6 is not installed in this Python environment")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            processor = _FileProcessor("error")
            with mock.patch("src.core.job_queue.validate_output") as validate:
                JobWorker(1, processor, str(root), "Sample").run()

            row = self.conn.execute(
                "SELECT status, error_msg FROM processing_jobs WHERE id=1"
            ).fetchone()
            validate.assert_not_called()
            self.assertTrue(processor.cleaned)
            self.assertEqual(row["status"], "error")
            self.assertIn("processor failed", row["error_msg"])
            self.assertFalse((root / "Sample.partial.mkv").exists())
            self.assertFalse((root / "Sample.mkv").exists())

    def test_file_job_cleans_rejected_output_without_publishing_it(self) -> None:
        if not HAS_QT:
            self.skipTest("PyQt6 is not installed in this Python environment")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            processor = _FileProcessor()
            with mock.patch(
                "src.core.job_queue.validate_output",
                return_value=(False, "invalid media"),
            ):
                JobWorker(1, processor, str(root), "Sample").run()

            row = self.conn.execute(
                "SELECT status, error_msg FROM processing_jobs WHERE id=1"
            ).fetchone()
            self.assertTrue(processor.cleaned)
            self.assertEqual(row["status"], "error")
            self.assertIn("invalid media", row["error_msg"])
            self.assertFalse((root / "Sample.partial.mkv").exists())
            self.assertFalse((root / "Sample.mkv").exists())

    def test_startup_recovers_only_interrupted_running_jobs(self) -> None:
        with transaction(self.conn):
            self.conn.execute(
                """INSERT INTO processing_jobs
                   (id, file_id, operation, params, command, status, progress,
                    output_path, error_msg, started_at)
                   VALUES (2, 1, 'remux', '{}', '[]', 'running', 73,
                           'D:/Output/partial.mkv', 'old error', CURRENT_TIMESTAMP)"""
            )
            self.conn.execute(
                """INSERT INTO processing_jobs
                   (id, file_id, operation, params, command, status, progress)
                   VALUES (3, 1, 'remux', '{}', '[]', 'done', 100)"""
            )

        with transaction(self.conn):
            recovered = recover_interrupted_jobs(self.conn)

        interrupted = self.conn.execute(
            "SELECT * FROM processing_jobs WHERE id=2"
        ).fetchone()
        untouched = self.conn.execute(
            "SELECT status, progress FROM processing_jobs WHERE id=3"
        ).fetchone()
        self.assertEqual(recovered, 1)
        self.assertEqual(interrupted["status"], "pending")
        self.assertEqual(interrupted["progress"], 0)
        self.assertIsNone(interrupted["started_at"])
        self.assertIsNone(interrupted["output_path"])
        self.assertIn("已恢复为等待中", interrupted["error_msg"])
        self.assertEqual((untouched["status"], untouched["progress"]), ("done", 100))

        with transaction(self.conn):
            update_job_status(self.conn, 2, "running", progress=0)
        restarted = self.conn.execute(
            "SELECT status, error_msg, started_at FROM processing_jobs WHERE id=2"
        ).fetchone()
        self.assertEqual(restarted["status"], "running")
        self.assertIsNone(restarted["error_msg"])
        self.assertIsNotNone(restarted["started_at"])

    def test_default_tracks_success_hook_syncs_stream_flags(self) -> None:
        with transaction(self.conn):
            self.conn.executemany(
                """INSERT INTO media_streams
                   (media_id, stream_index, stream_type, codec, language, is_default, raw_json)
                   VALUES (1, ?, ?, 'copy', ?, ?, '{}')""",
                [
                    (1, "audio", "eng", 1),
                    (2, "audio", "chi", 0),
                    (3, "subtitle", "eng", 1),
                    (4, "subtitle", "chi", 0),
                ],
            )
        processor = SetDefaultTracks(
            "D:/Media/sample.mkv",
            audio_flags=[(1, 0), (2, 1)],
            sub_flags=[(3, 0), (4, 1)],
        )
        job_row = self.conn.execute("SELECT * FROM processing_jobs WHERE id=1").fetchone()
        with transaction(self.conn):
            processor.on_success(self.conn, job_row)

        rows = self.conn.execute(
            "SELECT stream_index, is_default FROM media_streams ORDER BY stream_index"
        ).fetchall()
        self.assertEqual([(r["stream_index"], r["is_default"]) for r in rows],
                         [(1, 0), (2, 1), (3, 0), (4, 1)])

    def test_language_alias_matching_is_shared(self) -> None:
        self.assertTrue(lang_matches("zh", "chi"))
        self.assertTrue(lang_matches(" EN ", "eng"))
        self.assertTrue(lang_matches("eng", "en"))
        self.assertFalse(lang_matches("jpn", "eng"))
        self.assertFalse(lang_matches("", "chi"))

    def test_default_track_coverage_counts_matching_media(self) -> None:
        rows = [
            {"media_id": 1, "stream_type": "audio", "language": "zh"},
            {"media_id": 1, "stream_type": "subtitle", "language": "chi"},
            {"media_id": 2, "stream_type": "audio", "language": "eng"},
            {"media_id": 2, "stream_type": "subtitle", "language": "eng"},
            {"media_id": 3, "stream_type": "audio", "language": "chi"},
        ]

        self.assertEqual(
            count_matching_media([1, 2, 3], rows, audio_lang="chi", subtitle_lang="chi"),
            (1, 3),
        )
        self.assertEqual(
            count_matching_media([1, 2, 3], rows, audio_lang="", subtitle_lang="none"),
            (3, 3),
        )
        self.assertEqual(
            count_matching_media([1, 2], rows, audio_lang="eng", subtitle_lang="eng"),
            (1, 2),
        )

    def test_default_track_flags_resolve_aliases_and_clear_subtitles(self) -> None:
        params = {"default_audio_lang": "chi", "default_subtitle_lang": "none"}
        rows = [
            {"stream_index": 1, "stream_type": "audio", "language": "eng"},
            {"stream_index": 2, "stream_type": "audio", "language": "zh"},
            {"stream_index": 3, "stream_type": "subtitle", "language": "eng"},
            {"stream_index": 4, "stream_type": "subtitle", "language": "chi"},
        ]

        resolved = resolve_default_track_flags(params, rows)

        self.assertIsNot(resolved, params)
        self.assertNotIn("_resolved_audio_flags", params)
        self.assertEqual(resolved["_resolved_audio_flags"], [(1, 0), (2, 1)])
        self.assertEqual(resolved["_resolved_sub_flags"], [(3, 0), (4, 0)])

    def test_default_track_flags_leave_unmatched_types_unchanged(self) -> None:
        rows = [
            {"stream_index": 1, "stream_type": "audio", "language": "eng"},
            {"stream_index": 2, "stream_type": "subtitle", "language": "eng"},
        ]

        resolved = resolve_default_track_flags(
            {"default_audio_lang": "jpn", "default_subtitle_lang": "fra"},
            rows,
        )

        self.assertEqual(resolved["_resolved_audio_flags"], [])
        self.assertEqual(resolved["_resolved_sub_flags"], [])

    def test_subtitle_coverage_counts_per_media_match(self) -> None:
        calls: list[tuple[str, str]] = []

        def fake_finder(path: str, folder: str) -> list[dict]:
            calls.append((path, folder))
            if path.endswith(("S01E01.mkv", "S01E03.mkv")):
                return [{"path": f"{folder}/match.ass"}]
            return []

        media_paths = [
            "D:/Shows/Example.S01E01.mkv",
            "D:/Shows/Example.S01E02.mkv",
            "D:/Shows/Example.S01E03.mkv",
        ]

        self.assertEqual(
            count_subtitle_matches(media_paths, "D:/Subs", finder=fake_finder),
            (2, 3),
        )
        self.assertEqual(calls, [(path, "D:/Subs") for path in media_paths])
        self.assertEqual(
            count_subtitle_matches(media_paths, "  ", finder=fake_finder),
            (0, 3),
        )
        self.assertEqual(
            count_subtitle_matches([], "D:/Subs", finder=fake_finder),
            (0, 0),
        )

    def test_subtitle_folder_tracks_are_injected_per_media(self) -> None:
        params = {
            "subtitle_folder": "D:/Subs",
            "subtitle_default_lang": "chi",
            "tracks": [{"path": "D:/Subs/fallback.ass", "language": "eng"}],
        }

        def fake_finder(path: str, folder: str) -> list[dict]:
            self.assertEqual(path, "D:/Shows/Example.S01E01.mkv")
            self.assertEqual(folder, "D:/Subs")
            return [
                {"path": "D:/Subs/Example.S01E01.zh.ass", "language": "chi"},
                {"path": "D:/Subs/Example.S01E01.forced.srt"},
            ]

        resolved = resolve_subtitle_folder_tracks(
            params,
            "D:/Shows/Example.S01E01.mkv",
            finder=fake_finder,
        )

        self.assertIsNot(resolved, params)
        self.assertEqual(
            params["tracks"],
            [{"path": "D:/Subs/fallback.ass", "language": "eng"}],
        )
        self.assertEqual(
            resolved["tracks"],
            [
                {
                    "path": "D:/Subs/Example.S01E01.zh.ass",
                    "language": "chi",
                    "track_name": "Example.S01E01.zh",
                },
                {
                    "path": "D:/Subs/Example.S01E01.forced.srt",
                    "language": "chi",
                    "track_name": "Example.S01E01.forced",
                },
            ],
        )

    def test_subtitle_folder_tracks_clear_stale_track_when_no_match(self) -> None:
        params = {
            "subtitle_folder": "D:/Subs",
            "tracks": [{"path": "D:/Subs/fallback.ass", "language": "eng"}],
        }

        def fake_finder(path: str, folder: str) -> list[dict]:
            return []

        self.assertEqual(
            resolve_subtitle_folder_tracks(
                params,
                "D:/Shows/Example.S01E02.mkv",
                finder=fake_finder,
            )["tracks"],
            [],
        )

    def test_process_modes_derive_operation_priority(self) -> None:
        class _Section:
            def __init__(self, active: bool) -> None:
                self._active = active

            def is_active(self) -> bool:
                return self._active

        def ui(**active: bool) -> SimpleNamespace:
            attrs = {
                "_sec_bluray": False,
                "_sec_remux": False,
                "_sec_encoder": False,
                "_sec_denoise": False,
                "_sec_downsample": False,
                "_sec_subtitle": False,
                "_sec_default_tracks": False,
            }
            attrs.update(active)
            return SimpleNamespace(
                **{name: _Section(is_active) for name, is_active in attrs.items()}
            )

        default_only = ui(_sec_default_tracks=True)
        self.assertTrue(is_default_tracks_only(default_only))
        self.assertEqual(derive_operation(default_only), "set_default_tracks")

        mixed_default = ui(_sec_default_tracks=True, _sec_encoder=True)
        self.assertFalse(is_default_tracks_only(mixed_default))
        self.assertEqual(derive_operation(mixed_default), "transcode")

        self.assertEqual(
            derive_operation(ui(_sec_bluray=True, _sec_remux=True)),
            "remux_bluray",
        )
        self.assertEqual(derive_operation(ui(_sec_subtitle=True)), "subtitle")
        self.assertEqual(
            derive_operation(ui(_sec_subtitle=True, _sec_encoder=True)),
            "subtitle",
        )
        self.assertEqual(derive_operation(ui()), "transcode")

    def test_process_modes_reject_ignored_section_combinations(self) -> None:
        class _Section:
            def __init__(self, active: bool) -> None:
                self._active = active

            def is_active(self) -> bool:
                return self._active

        class _Mode:
            def __init__(self, value: str) -> None:
                self._value = value

            def currentData(self) -> str:
                return self._value

        def ui(mode: str = "soft", **active: bool) -> SimpleNamespace:
            attrs = {
                "_sec_bluray": False,
                "_sec_remux": False,
                "_sec_encoder": False,
                "_sec_denoise": False,
                "_sec_downsample": False,
                "_sec_subtitle": False,
                "_sec_default_tracks": False,
            }
            attrs.update(active)
            return SimpleNamespace(
                **{name: _Section(enabled) for name, enabled in attrs.items()},
                _sub_mode=_Mode(mode),
            )

        self.assertIn("至少启用", process_configuration_error(ui()))
        self.assertIsNone(
            process_configuration_error(
                ui(_sec_denoise=True, _sec_downsample=True)
            ),
        )
        self.assertIsNone(
            process_configuration_error(
                ui(_sec_encoder=True, _sec_denoise=True)
            )
        )
        self.assertIsNone(
            process_configuration_error(
                ui(_sec_encoder=True, _sec_subtitle=True)
            ),
        )
        self.assertIsNone(
            process_configuration_error(
                ui("hard", _sec_encoder=True, _sec_subtitle=True)
            )
        )
        self.assertIsNone(
            process_configuration_error(ui(_sec_encoder=True, _sec_remux=True)),
        )

    def test_saved_preset_validation_rejects_parameters_the_operation_ignores(self) -> None:
        self.assertIn(
            "burn-in",
            preset_params_error(
                "downsample",
                {
                    "resolution": "1920:1080",
                    "mode": "hard",
                    "tracks": [{"path": "D:/Subs/sample.ass"}],
                },
            ),
        )
        self.assertIsNone(
            preset_params_error(
                "denoise",
                {"algo": "hqdn3d", "params": {}, "resolution": "1280:720"},
            ),
        )
        self.assertIsNone(
            preset_params_error(
                "subtitle",
                {
                    "mode": "soft",
                    "tracks": [{"path": "D:/Subs/sample.ass"}],
                    "codec": "libx265",
                },
            ),
        )
        self.assertIsNone(
            preset_params_error(
                "subtitle",
                {
                    "mode": "hard",
                    "tracks": [{"path": "D:/Subs/sample.ass"}],
                    "codec": "libx265",
                    "cq": 21,
                },
            )
        )

    def test_hard_subtitle_registry_honours_encoder_settings(self) -> None:
        processor = build_processor(
            "subtitle",
            BuildContext(
                input_path="D:/Media/sample.mkv",
                params={
                    "mode": "hard",
                    "tracks": [{"path": "D:/Subs/sample.ass"}],
                    "codec": "libx265",
                    "cq": 21,
                },
                duration_sec=10.0,
            ),
        )

        self.assertIsInstance(processor, HardSubtitleBurn)
        self.assertEqual(processor.video_codec, "libx265")
        self.assertEqual(processor.cq, 21)

    def test_hard_subtitle_preview_uses_tracks_for_ffmpeg_path(self) -> None:
        render = build_render_params_from_process_params(
            self.conn,
            "subtitle",
            {
                "mode": "hard",
                "tracks": [{"path": "D:/Subs/sample.chs.ass", "language": "chi"}],
            },
        )
        self.assertIn("subtitles=filename='D:/Subs/sample.chs.ass'", render["filter_str"])
        self.assertEqual(render["subtitle_filter"], "")

    def test_hard_subtitle_command_snapshot_does_not_copy_subtitle(self) -> None:
        processor = HardSubtitleBurn(
            input_path="D:/Media/sample.mkv",
            subtitle_path="D:/Subs/[Group] sample.ass",
            output_path="D:/Output/sample.mkv",
        )

        with mock.patch("src.processors.subtitle._safe_sub_path") as safe_path:
            processor.build_cmd()

        safe_path.assert_not_called()
        self.assertIsNone(processor._tmp_sub)

    def test_hard_subtitle_runtime_uses_unique_cleanup_safe_copies(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            subtitle = root / "[Group] sample.srt"
            contents = "1\n00:00:00,000 --> 00:00:01,000\nsubtitle contents\n"
            subtitle.write_text(contents, encoding="utf-8")
            processors = [
                HardSubtitleBurn("input.mkv", str(subtitle), "output.mkv"),
                HardSubtitleBurn("input.mkv", str(subtitle), "output.mkv"),
            ]
            prepared_paths: list[Path] = []

            def observe_run(instance, progress_cb=None, log_cb=None):
                prepared = Path(instance._tmp_sub)
                self.assertTrue(prepared.is_file())
                self.assertEqual(
                    prepared.read_text(encoding="utf-8"),
                    contents,
                )
                prepared_paths.append(prepared)

            with mock.patch.object(BaseProcessor, "run", new=observe_run):
                for processor in processors:
                    processor.run()

            self.assertEqual(len(set(prepared_paths)), 2)
            for processor, prepared in zip(processors, prepared_paths):
                self.assertTrue(
                    any(prepared.name in arg for arg in processor.build_cmd())
                )
                processor.cleanup()
                self.assertFalse(prepared.exists())

    def test_preview_rejects_the_same_unsupported_burn_combo_as_export(self) -> None:
        params = {"algo": "bm3d", "mode": "hard", "tracks": [{"path": "sample.ass"}]}
        with self.assertRaisesRegex(ValueError, "burn-in"):
            build_render_params_from_process_params(self.conn, "denoise", params)
        with self.assertRaisesRegex(ValueError, "burn-in"):
            build_processor("denoise", BuildContext("sample.mkv", params))

    def test_soft_subtitle_preview_does_not_change_picture(self) -> None:
        render = build_render_params_from_process_params(
            self.conn,
            "subtitle",
            {
                "mode": "soft",
                "tracks": [{"path": "D:/Subs/sample.chs.ass", "language": "chi"}],
            },
        )

        self.assertEqual(render["filter_str"], "")
        self.assertIsNone(render["vs_params"])
        self.assertIsNone(render["encoder_params"])
        self.assertEqual(render["subtitle_filter"], "")
        self.assertTrue(render["tags"])

    def test_remux_preview_does_not_change_picture(self) -> None:
        render = build_render_params_from_process_params(
            self.conn,
            "remux",
            {"keep_subtitles": True, "keep_audio": True},
        )

        self.assertEqual(render["filter_str"], "")
        self.assertIsNone(render["vs_params"])
        self.assertIsNone(render["encoder_params"])
        self.assertEqual(render["subtitle_filter"], "")
        self.assertTrue(render["tags"])

    def test_transcode_preview_sets_encoder_params_without_filter(self) -> None:
        render = build_render_params_from_process_params(
            self.conn,
            "transcode",
            {"codec": "libx265", "cq": 22},
        )

        self.assertEqual(render["filter_str"], "")
        self.assertIsNone(render["vs_params"])
        self.assertEqual(render["encoder_params"], {"codec": "libx265", "cq": 22})
        self.assertEqual(render["subtitle_filter"], "")

    def test_bluray_source_params_split_bdmv_and_iso(self) -> None:
        self.assertEqual(
            bluray_source_params("D:/Movies/Disc"),
            {"bdmv_dir": "D:/Movies/Disc"},
        )
        self.assertEqual(
            bluray_source_params("D:/Movies/Disc.ISO"),
            {"iso_path": "D:/Movies/Disc.ISO"},
        )

    def test_remux_bluray_registry_builds_iso_processor(self) -> None:
        playlist = MplsInfo(
            playlist_path="Z:/BDMV/PLAYLIST/00800.mpls",
            duration_sec=10.0,
            clip_items=["00001.m2ts"],
            clip_count=1,
        )

        processor = build_processor(
            "remux_bluray",
            BuildContext(
                input_path="",
                params={
                    "iso_path": "D:/Movies/Disc.iso",
                    "selected_playlist": playlist,
                },
            ),
        )

        self.assertIsInstance(processor, RemuxBluray)
        self.assertEqual(processor.iso_path, "D:/Movies/Disc.iso")
        self.assertEqual(processor.bdmv_dir, "")
        self.assertEqual(processor.playlist, playlist)
        self.assertIsNot(processor.playlist, playlist)

    def test_remux_bluray_registry_builds_bdmv_processor(self) -> None:
        playlist = MplsInfo(
            playlist_path="D:/Movies/Disc/BDMV/PLAYLIST/00800.mpls",
            duration_sec=10.0,
            clip_items=["00001.m2ts"],
            clip_count=1,
        )

        processor = build_processor(
            "remux_bluray",
            BuildContext(
                input_path="",
                params={
                    "bdmv_dir": "D:/Movies/Disc",
                    "selected_playlist": playlist,
                },
            ),
        )

        self.assertIsInstance(processor, RemuxBluray)
        self.assertEqual(processor.bdmv_dir, "D:/Movies/Disc")
        self.assertEqual(processor.iso_path, "")
        self.assertEqual(processor.playlist, playlist)
        self.assertIsNot(processor.playlist, playlist)

    def test_remux_bluray_registry_requires_source_and_playlist(self) -> None:
        playlist = MplsInfo(
            playlist_path="Z:/BDMV/PLAYLIST/00800.mpls",
            duration_sec=10.0,
            clip_items=["00001.m2ts"],
            clip_count=1,
        )

        with self.assertRaisesRegex(ValueError, "BDMV .* ISO"):
            build_processor(
                "remux_bluray",
                BuildContext(input_path="", params={"selected_playlist": playlist}),
            )
        with self.assertRaisesRegex(ValueError, "播放列表"):
            build_processor(
                "remux_bluray",
                BuildContext(input_path="", params={"iso_path": "D:/Movies/Disc.iso"}),
            )

    def test_remux_bluray_uses_rebased_playlist_as_native_source(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "current"
            stale_root = Path(tmp) / "stale"
            playlist_dir = root / "BDMV" / "PLAYLIST"
            stream_dir = root / "BDMV" / "STREAM"
            stale_playlist = stale_root / "BDMV" / "PLAYLIST" / "00800.mpls"
            playlist_dir.mkdir(parents=True)
            stream_dir.mkdir(parents=True)
            stale_playlist.parent.mkdir(parents=True)
            (playlist_dir / "00800.mpls").write_bytes(b"placeholder")
            (stream_dir / "00001.m2ts").write_bytes(b"placeholder")
            stale_playlist.write_bytes(b"stale")

            playlist = MplsInfo(
                playlist_path=str(stale_playlist),
                duration_sec=10.0,
                clip_items=["00001.m2ts"],
                clip_count=1,
            )
            processor = RemuxBluray(
                bdmv_dir=str(root),
                playlist=playlist,
                output_path=str(root / "out.mkv"),
            )

            cmd = processor.build_cmd()
            self.assertEqual(
                cmd,
                [
                    "mkvmerge",
                    "--gui-mode",
                    "-o",
                    str(root / "out.mkv"),
                    "--no-global-tags",
                    str(playlist_dir / "00800.mpls"),
                ],
            )
            self.assertNotIn("--chapters", cmd)
            self.assertNotIn(str(stream_dir / "00001.m2ts"), cmd)
            self.assertNotIn(str(stale_playlist), cmd)

    def test_remux_bluray_rejects_missing_playlist_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            stream_dir = root / "BDMV" / "STREAM"
            stream_dir.mkdir(parents=True)
            (stream_dir / "00001.m2ts").write_bytes(b"sample")
            playlist = MplsInfo(
                playlist_path="Z:/BDMV/PLAYLIST/00800.mpls",
                duration_sec=10.0,
                clip_items=["00001.m2ts"],
                clip_count=1,
            )
            processor = RemuxBluray(
                bdmv_dir=str(root),
                playlist=playlist,
                output_path=str(root / "out.mkv"),
            )

            with mock.patch.object(processor, "find_tool", return_value="mkvmerge"):
                with self.assertRaisesRegex(RuntimeError, "播放列表文件不存在"):
                    processor.build_cmd()

    def test_remux_bluray_rejects_incomplete_playlist_sources(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            playlist_dir = root / "BDMV" / "PLAYLIST"
            stream_dir = root / "BDMV" / "STREAM"
            playlist_dir.mkdir(parents=True)
            stream_dir.mkdir(parents=True)
            (playlist_dir / "00800.mpls").write_bytes(b"playlist")
            (stream_dir / "00001.m2ts").write_bytes(b"sample")

            playlist = MplsInfo(
                playlist_path="Z:/BDMV/PLAYLIST/00800.mpls",
                duration_sec=10.0,
                clip_items=["00001.m2ts", "00002.m2ts", "00002.m2ts"],
                clip_count=3,
            )
            processor = RemuxBluray(
                bdmv_dir=str(root),
                playlist=playlist,
                output_path=str(root / "out.mkv"),
            )

            with mock.patch.object(processor, "find_tool", return_value="mkvmerge"):
                with self.assertRaisesRegex(RuntimeError, "00002\\.m2ts") as raised:
                    processor.build_cmd()

            self.assertEqual(str(raised.exception).count("00002.m2ts"), 1)

    def test_remux_bluray_rejects_empty_playlist(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            playlist_dir = root / "BDMV" / "PLAYLIST"
            playlist_dir.mkdir(parents=True)
            (root / "BDMV" / "STREAM").mkdir(parents=True)
            (playlist_dir / "00800.mpls").write_bytes(b"playlist")
            playlist = MplsInfo(
                playlist_path="Z:/BDMV/PLAYLIST/00800.mpls",
                duration_sec=0.0,
            )
            processor = RemuxBluray(
                bdmv_dir=str(root),
                playlist=playlist,
                output_path=str(root / "out.mkv"),
            )

            with mock.patch.object(processor, "find_tool", return_value="mkvmerge"):
                with self.assertRaisesRegex(RuntimeError, "未包含任何片段"):
                    processor.build_cmd()

    def test_iso_mount_rolls_back_when_drive_lookup_is_invalid(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            iso_path = Path(tmp) / "sample.iso"
            iso_path.write_bytes(b"sample")
            results = [
                subprocess.CompletedProcess([], 0, stdout="", stderr=""),
                subprocess.CompletedProcess([], 0, stdout="E\nF\n", stderr=""),
                subprocess.CompletedProcess([], 0, stdout="", stderr=""),
            ]

            with mock.patch(
                "src.services.iso_mounter.run_command", side_effect=results
            ) as run:
                with self.assertRaisesRegex(IsoMountError, "无效盘符"):
                    mount_iso(iso_path)

            self.assertEqual(run.call_count, 3)
            self.assertIn("Mount-DiskImage", run.call_args_list[0].args[0][-1])
            self.assertIn("Get-DiskImage", run.call_args_list[1].args[0][-1])
            self.assertIn("Dismount-DiskImage", run.call_args_list[2].args[0][-1])

    def test_iso_mount_normalizes_valid_drive_letter(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            iso_path = Path(tmp) / "sample.iso"
            iso_path.write_bytes(b"sample")
            results = [
                subprocess.CompletedProcess([], 0, stdout="", stderr=""),
                subprocess.CompletedProcess([], 0, stdout="e\n", stderr=""),
            ]

            with mock.patch(
                "src.services.iso_mounter.run_command", side_effect=results
            ):
                self.assertEqual(mount_iso(iso_path), "E")

    def test_iso_unmount_surfaces_powershell_failure(self) -> None:
        result = subprocess.CompletedProcess(
            [], 1, stdout="", stderr="access denied"
        )
        with mock.patch(
            "src.services.iso_mounter.run_command", return_value=result
        ):
            with self.assertRaisesRegex(IsoMountError, "access denied"):
                unmount_iso("sample.iso")

    def test_mounted_iso_preserves_preexisting_user_mount(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            iso_path = Path(tmp) / "sample.iso"
            iso_path.write_bytes(b"sample")

            with (
                mock.patch(
                    "src.services.iso_mounter._mounted_drive_letter",
                    return_value="E",
                ),
                mock.patch("src.services.iso_mounter.mount_iso") as mount,
                mock.patch("src.services.iso_mounter.unmount_iso") as unmount,
            ):
                with mounted_iso(iso_path) as session:
                    self.assertEqual(session.drive_letter, "E")
                    self.assertEqual(session.bdmv_root, "E:\\")
                    self.assertFalse(session.owned)

            mount.assert_not_called()
            unmount.assert_not_called()

    def test_mounted_iso_releases_owned_mount_and_preserves_primary_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            iso_path = Path(tmp) / "sample.iso"
            iso_path.write_bytes(b"sample")

            with (
                mock.patch(
                    "src.services.iso_mounter._mounted_drive_letter",
                    return_value=None,
                ),
                mock.patch("src.services.iso_mounter.mount_iso", return_value="F"),
                mock.patch(
                    "src.services.iso_mounter.unmount_iso",
                    side_effect=IsoMountError("卸载失败"),
                ) as unmount,
            ):
                with self.assertRaisesRegex(RuntimeError, "处理失败"):
                    with mounted_iso(iso_path) as session:
                        self.assertTrue(session.owned)
                        raise RuntimeError("处理失败")

            unmount.assert_called_once_with(iso_path.resolve())

    def test_iso_mount_cancellation_reaps_and_rolls_back(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            iso_path = Path(tmp) / "sample.iso"
            iso_path.write_bytes(b"sample")

            with (
                mock.patch(
                    "src.services.iso_mounter.run_command",
                    side_effect=CommandCancelled("ISO 操作已取消"),
                ) as run,
                mock.patch("src.services.iso_mounter.unmount_iso") as unmount,
            ):
                with self.assertRaisesRegex(IsoMountCancelled, "已取消"):
                    mount_iso(iso_path, cancel_cb=lambda: True)

            self.assertIs(run.call_args.kwargs["cancel_cb"](), True)
            unmount.assert_called_once_with(iso_path.resolve())

    def test_iso_mount_timeout_rolls_back_ambiguous_mount(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            iso_path = Path(tmp) / "sample.iso"
            iso_path.write_bytes(b"sample")

            with (
                mock.patch(
                    "src.services.iso_mounter.run_command",
                    side_effect=subprocess.TimeoutExpired(["powershell"], 30),
                ),
                mock.patch("src.services.iso_mounter.unmount_iso") as unmount,
            ):
                with self.assertRaisesRegex(IsoMountError, "超时"):
                    mount_iso(iso_path)

            unmount.assert_called_once_with(iso_path.resolve())

    def test_remux_bluray_cancelled_before_run_does_not_mount_iso(self) -> None:
        playlist = MplsInfo(
            playlist_path="Z:/BDMV/PLAYLIST/00800.mpls",
            duration_sec=10.0,
            clip_items=["00001.m2ts"],
            clip_count=1,
        )
        processor = RemuxBluray(
            bdmv_dir="",
            playlist=playlist,
            iso_path="sample.iso",
        )
        processor.cancel()

        with mock.patch("src.services.iso_mounter.mount_iso") as mount:
            with self.assertRaisesRegex(ProcessorCancelled, "已取消"):
                processor.run()

        mount.assert_not_called()

    def test_remux_bluray_maps_mount_cancellation_to_processor_cancelled(self) -> None:
        playlist = MplsInfo(
            playlist_path="Z:/BDMV/PLAYLIST/00800.mpls",
            duration_sec=10.0,
            clip_items=["00001.m2ts"],
            clip_count=1,
        )
        processor = RemuxBluray("", playlist, iso_path="sample.iso")

        with mock.patch.object(processor, "_mount_iso") as mount_context:
            mount_context.return_value.__enter__.side_effect = IsoMountCancelled(
                "ISO 操作已取消"
            )
            with self.assertRaisesRegex(ProcessorCancelled, "已取消"):
                processor.run()

    def test_remux_bluray_preserves_primary_error_when_unmount_fails(self) -> None:
        playlist = MplsInfo(
            playlist_path="Z:/BDMV/PLAYLIST/00800.mpls",
            duration_sec=10.0,
            clip_items=["00001.m2ts"],
            clip_count=1,
        )
        processor = RemuxBluray("", playlist, iso_path="sample.iso")

        with (
            mock.patch("src.services.iso_mounter.acquire_iso") as acquire,
            mock.patch(
                "src.services.iso_mounter.unmount_iso",
                side_effect=IsoMountError("卸载失败"),
            ),
        ):
            acquire.return_value.drive_letter = "E"
            acquire.return_value.bdmv_root = "E:\\"
            acquire.return_value.owned = True
            with self.assertRaisesRegex(RuntimeError, "处理失败"):
                with processor._mount_iso():
                    raise RuntimeError("处理失败")

        self.assertEqual(processor._mounted_drive, "")

    def test_mpls_preserves_repeated_playitems_and_45khz_duration(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            playlist_dir = root / "BDMV" / "PLAYLIST"
            stream_dir = root / "BDMV" / "STREAM"
            playlist_dir.mkdir(parents=True)
            stream_dir.mkdir(parents=True)
            playlist_path = playlist_dir / "00800.mpls"

            playlist_start = 32
            item_len = 22
            play_items = [
                ("00001", 0, 45_000),
                ("00002", 4_500, 94_500),
                ("00001", 0, 22_500),
            ]
            data = bytearray(playlist_start + 10 + len(play_items) * (item_len + 2))
            data[0:8] = b"MPLS0200"
            struct.pack_into(">I", data, 8, playlist_start)
            struct.pack_into(">H", data, playlist_start + 6, len(play_items))
            pos = playlist_start + 10
            for clip_id, in_time, out_time in play_items:
                struct.pack_into(">H", data, pos, item_len)
                data[pos + 2:pos + 7] = clip_id.encode("ascii")
                data[pos + 7:pos + 11] = b"M2TS"
                struct.pack_into(">I", data, pos + 14, in_time)
                struct.pack_into(">I", data, pos + 18, out_time)
                pos += item_len + 2
            playlist_path.write_bytes(data)
            for name in ("00001.m2ts", "00002.m2ts"):
                (stream_dir / name).write_bytes(b"sample")

            playlist = parse_mpls(playlist_path)

            self.assertIsNotNone(playlist)
            self.assertEqual(
                playlist.clip_items,
                ["00001.m2ts", "00002.m2ts", "00001.m2ts"],
            )
            self.assertEqual(playlist.clip_count, 3)
            self.assertAlmostEqual(playlist.duration_sec, 3.5)

            processor = RemuxBluray(
                bdmv_dir=str(root),
                playlist=playlist,
                output_path=str(root / "out.mkv"),
            )
            with mock.patch.object(processor, "find_tool", return_value="mkvmerge"):
                cmd = processor.build_cmd()
            self.assertEqual(cmd[-1], str(playlist_path))
            self.assertNotIn(str(stream_dir / "00001.m2ts"), cmd)
            self.assertNotIn(str(stream_dir / "00002.m2ts"), cmd)

            truncated_path = playlist_dir / "00801.mpls"
            truncated_path.write_bytes(data[:-1])
            self.assertIsNone(parse_mpls(truncated_path))

    def test_subtitle_folder_matches_episode_only_markers(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sub_dir = root / "subs"
            sub_dir.mkdir()
            video = root / "Show.Name.S01E02.2160p.mkv"
            (sub_dir / "Show.Name.EP02.zh-Hans.ass").write_text("subtitle", encoding="utf-8")
            (sub_dir / "Show.Name.EP03.zh-Hans.ass").write_text("subtitle", encoding="utf-8")
            (sub_dir / "Show.Name.S01E02.eng.srt").write_text("subtitle", encoding="utf-8")

            matches = find_subtitles_in_folder(str(video), str(sub_dir))

            self.assertEqual(
                [Path(m["path"]).name for m in matches],
                ["Show.Name.EP02.zh-Hans.ass", "Show.Name.S01E02.eng.srt"],
            )
            self.assertEqual([m["language"] for m in matches], ["chi", "eng"])

    def test_subtitle_folder_matches_chinese_episode_marker(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sub_dir = root / "字幕"
            sub_dir.mkdir()
            video = root / "示例剧集.S01E01.mkv"
            (sub_dir / "示例剧集.第01集.简体.ass").write_text("subtitle", encoding="utf-8")

            matches = find_subtitles_in_folder(str(video), str(sub_dir))

            self.assertEqual(len(matches), 1)
            self.assertEqual(Path(matches[0]["path"]).name, "示例剧集.第01集.简体.ass")
            self.assertEqual(matches[0]["language"], "chi")

    def test_in_place_operation_preview_does_not_invent_output_file(self) -> None:
        self.assertEqual(
            resolve_output_preview(
                "set_default_tracks",
                {},
                "D:/Media/source.mkv",
                "Sample",
            ),
            ("原地修改源文件", "不创建输出文件"),
        )

    def test_output_stem_uses_sanitized_title_before_explicit_name(self) -> None:
        dirty_title = '  Bad<>:"/\\|?*\x01  Name. '

        self.assertEqual(sanitize_stem(dirty_title), "Bad Name")
        self.assertEqual(
            resolve_output_stem({"output_stem": "ManualName"}, dirty_title),
            "Bad Name",
        )

    def test_output_stem_falls_back_to_explicit_name_without_title(self) -> None:
        self.assertEqual(
            resolve_output_stem({"output_stem": " ManualName "}, ""),
            "ManualName",
        )

    def test_output_stem_sanitizes_explicit_and_windows_reserved_names(self) -> None:
        self.assertEqual(
            resolve_output_stem({"output_stem": '../Bad<>:"Name'}, ""),
            ".. Bad Name",
        )
        self.assertEqual(sanitize_stem("CON"), "_CON")
        self.assertEqual(sanitize_stem("lpt1.archive"), "_lpt1.archive")

    def test_preview_output_uses_media_title_before_output_stem(self) -> None:
        self.assertEqual(
            resolve_output_preview(
                "downsample",
                {"output_stem": "ManualName", "resolution": "1920:1080"},
                "D:/Media/source.mp4",
                "Sample",
            ),
            ("Media\u3010\u964d\u91c7\u6837\u3011", "Sample.mkv"),
        )

    def test_preview_output_sanitizes_media_title_for_windows_filename(self) -> None:
        dirty_title = '  Bad<>:"/\\|?*\x01  Name. '

        self.assertEqual(
            resolve_output_preview(
                "transcode",
                {},
                "D:/Media/source.mp4",
                dirty_title,
            ),
            ("Media\u3010\u8f6c\u7801\u3011", "Bad Name.mkv"),
        )

    def test_preview_output_keeps_source_extension_for_unknown_operation(self) -> None:
        self.assertEqual(
            resolve_output_preview(
                "inspect",
                {},
                "D:/Media/source.m2ts",
            ),
            ("Media", "source.m2ts"),
        )

    def test_output_dir_prefers_explicit_param_before_global_setting(self) -> None:
        explicit_dir = resolve_output_dir(
            "remux",
            {"output_dir": "F:/ExplicitOut"},
            "D:/Media/source.mp4",
            "Sample",
            global_output_dir="E:/GlobalOut",
        )
        global_dir = resolve_output_dir(
            "remux",
            {},
            "D:/Media/source.mp4",
            "Sample",
            global_output_dir="E:/GlobalOut",
        )

        self.assertEqual(
            Path(explicit_dir).as_posix(),
            "F:/ExplicitOut/Media\u3010Remux\u3011",
        )
        self.assertEqual(
            Path(global_dir).as_posix(),
            "E:/GlobalOut/Media\u3010Remux\u3011",
        )

    def test_output_dir_falls_back_beside_source_and_deduplicates_tags(self) -> None:
        output_dir = resolve_output_dir(
            "denoise",
            {"feature_tags": ["降噪", "预览", "预览"]},
            "D:/Shows/Example.S01/source.mkv",
        )

        self.assertEqual(
            Path(output_dir).as_posix(),
            "D:/Shows/Example.S01\u3010降噪\u3011\u3010预览\u3011",
        )

    def test_output_dir_sanitizes_localized_series_and_feature_tags(self) -> None:
        output_dir = resolve_output_dir(
            "inspect",
            {"feature_tags": ["Review/Final"]},
            "D:/Shows/English.Show.S01/English.Show.S01E01.mkv",
            "中文:剧/名 S01E01",
            global_output_dir="F:/Output",
        )

        self.assertEqual(
            Path(output_dir).as_posix(),
            "F:/Output/中文 剧 名.S01\u3010Review Final\u3011",
        )
        self.assertEqual(sanitize_path_component("A/B:C*D"), "A B C D")

    def test_safe_output_path_renames_conflicts_and_derives_partial(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "Sample.mkv").write_text("existing", encoding="utf-8")
            (root / "Sample.001.mkv").write_text("existing", encoding="utf-8")
            (root / "Sample.002.partial.mkv").write_text("failed", encoding="utf-8")

            output = resolve_output_path(root, "Sample", ".mkv")

            self.assertEqual(output, root / "Sample.003.mkv")
            self.assertEqual(partial_path(output), root / "Sample.003.partial.mkv")

    def test_output_reservations_separate_overlapping_jobs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            first = reserve_output_path(root, "Sample", ".mkv")
            second = reserve_output_path(root, "Sample", ".mkv")
            try:
                self.assertEqual(first, root / "Sample.mkv")
                self.assertEqual(second, root / "Sample.001.mkv")
                self.assertEqual(
                    resolve_output_path(root, "Sample", ".mkv"),
                    root / "Sample.002.mkv",
                )
            finally:
                release_output_path(first)
                release_output_path(second)

            self.assertEqual(
                resolve_output_path(root, "Sample", ".mkv"),
                root / "Sample.mkv",
            )

    def test_safe_output_path_contains_untrusted_stem_in_base_directory(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)

            output = resolve_output_path(root, "../../outside", ".mkv")

            self.assertEqual(output.parent, root)
            self.assertEqual(output.name, ".. .. outside.mkv")

    def test_safe_output_path_rejects_empty_sanitized_stem(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaisesRegex(ValueError, "输出文件名不能为空"):
                resolve_output_path(Path(tmp), "...", ".mkv")

    def test_in_place_param_collection_drops_output_stem(self) -> None:
        from src.ui.process_param_collectors import collect_process_params

        ui = SimpleNamespace(
            _out_stem_edit=_FakeLineEdit("Should Not Persist"),
            _sec_bluray=_FakeSection(False),
            _sec_remux=_FakeSection(False),
            _sec_encoder=_FakeSection(False),
            _sec_denoise=_FakeSection(False),
            _sec_downsample=_FakeSection(False),
            _sec_subtitle=_FakeSection(False),
            _sec_default_tracks=_FakeSection(True),
            _default_audio_combo=_FakeCombo("chi"),
            _default_sub_combo=_FakeCombo("none"),
        )

        params = collect_process_params(ui)

        self.assertNotIn("output_stem", params)
        self.assertEqual(params["default_audio_lang"], "chi")
        self.assertEqual(params["default_subtitle_lang"], "none")

    def test_downsample_param_collection_rounds_manual_dimensions_to_even(self) -> None:
        from src.ui.process_param_collectors import collect_process_params

        def ui(
            width: int,
            height: int,
            *,
            width_auto: bool,
            height_auto: bool,
        ) -> SimpleNamespace:
            return SimpleNamespace(
                _out_stem_edit=_FakeLineEdit(),
                _sec_bluray=_FakeSection(False),
                _sec_remux=_FakeSection(False),
                _sec_encoder=_FakeSection(False),
                _sec_denoise=_FakeSection(False),
                _sec_downsample=_FakeSection(True),
                _sec_subtitle=_FakeSection(False),
                _sec_default_tracks=_FakeSection(False),
                _ds_w=_FakeSpin(width),
                _ds_h=_FakeSpin(height),
                _ds_w_auto=_FakeCheck(width_auto),
                _ds_h_auto=_FakeCheck(height_auto),
                _ds_use_gpu_scale=_FakeCheck(True),
            )

        manual = collect_process_params(
            ui(1919, 1079, width_auto=False, height_auto=False)
        )
        width_auto = collect_process_params(
            ui(1919, 721, width_auto=True, height_auto=False)
        )

        self.assertEqual(manual["resolution"], "1920:1080")
        self.assertTrue(manual["use_gpu_scale"])
        self.assertEqual(width_auto["resolution"], "-2:722")
        self.assertTrue(width_auto["use_gpu_scale"])

    def test_subtitle_param_collection_reads_paths_and_language_roles(self) -> None:
        from src.ui.process_param_collectors import USER_ROLE, collect_process_params

        class _Item:
            def __init__(self, path: str, lang=None) -> None:
                self._path = path
                self._lang = lang

            def data(self, role):
                if role == USER_ROLE:
                    return self._path
                if role == USER_ROLE + 1:
                    return self._lang
                return None

        class _List:
            def __init__(self, items: list[_Item]) -> None:
                self._items = items

            def count(self) -> int:
                return len(self._items)

            def item(self, index: int) -> _Item:
                return self._items[index]

        ui = SimpleNamespace(
            _out_stem_edit=_FakeLineEdit(),
            _sec_bluray=_FakeSection(False),
            _sec_remux=_FakeSection(False),
            _sec_encoder=_FakeSection(False),
            _sec_denoise=_FakeSection(False),
            _sec_downsample=_FakeSection(False),
            _sec_subtitle=_FakeSection(True),
            _sec_default_tracks=_FakeSection(False),
            _sub_lang_edit=_FakeLineEdit("chi"),
            _sub_mode=_FakeCombo("hard"),
            _sub_folder_edit=_FakeLineEdit("D:/Subs"),
            _sub_list=_List([
                _Item("D:/Subs/sample.chs.ass"),
                _Item("D:/Subs/sample.eng.srt", "eng"),
            ]),
        )

        params = collect_process_params(ui)

        self.assertEqual(params["mode"], "hard")
        self.assertEqual(params["subtitle_default_lang"], "chi")
        self.assertEqual(params["subtitle_folder"], "D:/Subs")
        self.assertEqual(
            params["tracks"],
            [
                {
                    "path": "D:/Subs/sample.chs.ass",
                    "language": "chi",
                    "track_name": "sample.chs",
                },
                {
                    "path": "D:/Subs/sample.eng.srt",
                    "language": "eng",
                    "track_name": "sample.eng",
                },
            ],
        )

    def test_job_finished_message_handles_file_and_no_output(self) -> None:
        self.assertEqual(
            format_job_finished_message(7, "D:/Media/out.mkv"),
            "任务 #7 完成 → out.mkv",
        )
        self.assertEqual(
            format_job_finished_message(8, "D:/Media/sample.mkv"),
            "任务 #8 完成 → sample.mkv",
        )
        self.assertEqual(
            format_job_finished_message(9, ""),
            "任务 #9 完成（无输出文件）",
        )


if __name__ == "__main__":
    unittest.main()
