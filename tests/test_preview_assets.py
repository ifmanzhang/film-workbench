import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication
from src.services.preview_cache import PreviewCache, check_frame_bytes
from src.services.resource_budget import ResourceBudget
from src.ui.preview_assets import PreviewAssets
from src.workers.difference_worker import DifferenceWorker
from src.workers.frame_worker import FrameWorker


class PreviewAssetTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="film_preview_cache_unit_")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def test_cache_retains_only_current_owned_entry(self):
        unrelated = self.root / "unrelated.txt"
        unrelated.write_text("keep")
        cache = PreviewCache(self.root)
        previous = None
        for _ in range(3):
            entry = Path(cache.begin())
            (entry / "frame.png").write_bytes(b"frame")
            if previous:
                self.assertFalse(previous.exists())
            self.assertEqual(len(list(self.root.glob("frames_*"))), 1)
            previous = entry
        cache.close()
        self.assertEqual(list(self.root.iterdir()), [unrelated])

    def test_byte_limit_includes_all_retained_frames(self):
        paths = [self.root / name for name in ("orig.png", "proc.png", "diff.png")]
        for path in paths:
            path.write_bytes(b"1234")
        check_frame_bytes(paths, 12)
        with self.assertRaisesRegex(ValueError, "cache limit"):
            check_frame_bytes(paths, 11)

    def test_frame_scratch_and_resource_release_on_success_and_failure(self):
        for fail in (False, True):
            with self.subTest(fail=fail):
                budget = ResourceBudget()
                worker = FrameWorker("ffmpeg", "synthetic", 0, str(self.root), lazy_diff=True)
                results, errors = [], []
                worker.finished.connect(lambda *paths: results.append(paths))
                worker.error.connect(errors.append)
                def render(orig, proc, diff):
                    (Path(worker._tmp_dir) / "transient.mkv").write_bytes(b"scratch")
                    Path(orig).write_bytes(b"original")
                    Path(proc).write_bytes(b"processed")
                    if fail:
                        raise ValueError("test failure")
                    return orig, proc, ""
                with patch.object(worker, "_render", side_effect=render), patch("src.workers.frame_worker.worker.RESOURCE_BUDGET", budget):
                    worker.run()
                self.assertFalse(list(self.root.glob("scratch_*")))
                self.assertFalse(any(budget.active.values()))
                self.assertEqual(worker._tmp_dir, str(self.root))
                self.assertEqual(bool(results), not fail)
                self.assertEqual(bool(errors), fail)
                if fail:
                    self.assertFalse(list(self.root.glob("*.png")))

    def test_lazy_difference_is_computed_once_and_stale_callbacks_ignored(self):
        assets = PreviewAssets(str(self.root), None)
        self.addCleanup(lambda: assets.shutdown(2000))
        entry = Path(assets.begin())
        orig, proc = entry / "orig.png", entry / "proc.png"
        for path in (orig, proc):
            path.write_bytes(b"synthetic image")
        assets.publish(str(orig), str(proc), "")
        received = []
        assets.ready.connect(received.append)
        def render(_ffmpeg, _orig, _proc, output, **_kwargs):
            Path(output).write_bytes(b"difference")
        with patch("src.workers.difference_worker.make_diff", side_effect=render) as difference, \
                patch.object(DifferenceWorker, "start", lambda worker: worker.run()):
            difference.assert_not_called()
            assets.request_difference("ffmpeg")
            self.assertEqual(difference.call_count, 1)
            assets.request_difference("ffmpeg")
            self.assertEqual(difference.call_count, 1)
            self.assertEqual(len(received), 2)
        previous = assets._generation
        assets.cancel()
        assets._complete(previous, "stale.png", "")
        self.assertEqual(len(received), 2)
        self.assertFalse(assets.diff)

    def test_difference_failure_removes_partial_and_releases_resources(self):
        orig, proc = self.root / "orig.png", self.root / "proc.png"
        for path in (orig, proc):
            path.write_bytes(b"frame")
        budget = ResourceBudget()
        worker = DifferenceWorker("ffmpeg", str(orig), str(proc))
        errors = []
        worker.error.connect(errors.append)
        def fail(*args, **kwargs):
            Path(worker.output).write_bytes(b"partial")
            raise ValueError("synthetic failure")
        with patch("src.workers.difference_worker.make_diff", side_effect=fail), \
                patch("src.workers.difference_worker.RESOURCE_BUDGET", budget):
            worker.run()
        self.assertEqual(errors, ["synthetic failure"])
        self.assertFalse(Path(worker.output).exists())
        self.assertFalse(any(budget.active.values()))
