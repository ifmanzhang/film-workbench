import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from src.core.database import init_db, get_connection
from src.core.scanner import scan_files, scan_directory


def inventory(width=1920):
    stream = dict.fromkeys(("stream_index", "stream_type", "codec", "language", "title",
                           "duration_sec", "width", "height", "channels", "sample_rate",
                           "bit_depth", "hdr_format", "is_default", "is_forced", "raw_json"))
    stream.update(stream_index=0, stream_type="video", codec="HEVC", width=width, height=1080)
    return {"container": "mkv", "duration_sec": 3, "streams": [stream]}


class IncrementalScanTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="film_scan_unit_")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.video = self.root / "source.mkv"
        self.video.write_bytes(b"synthetic fixture")
        self.db = self.root / "film.db"
        init_db(self.db)
        self.conn = get_connection(self.db)
        self.addCleanup(self.conn.close)

    def scan(self):
        return scan_files([self.video], db_path=self.db)

    def test_unchanged_skips_probe_and_preserves_user_title(self):
        with patch("src.core.scanner.probe", return_value=inventory()) as probe:
            first = self.scan()
            self.conn.execute("UPDATE media_files SET title='User title'")
            self.conn.commit()
            self.assertEqual(self.scan(), first)
            probe.assert_called_once()
        self.assertEqual(self.conn.execute("SELECT title FROM media_files").fetchone()[0], "User title")

    def test_changed_source_replaces_inventory(self):
        with patch("src.core.scanner.probe", return_value=inventory()):
            first = self.scan()
        self.video.write_bytes(b"changed sample")
        with patch("src.core.scanner.probe", return_value=inventory(3840)) as probe:
            self.assertEqual(self.scan(), first)
            probe.assert_called_once()
        self.assertEqual(self.conn.execute("SELECT width FROM media_streams").fetchone()[0], 3840)
        self.assertEqual(self.conn.execute("SELECT count(*) FROM media_streams").fetchone()[0], 1)

    def test_probe_failure_keeps_metadata_and_is_not_cached(self):
        with patch("src.core.scanner.probe", return_value=inventory()):
            self.scan()
        self.video.write_bytes(b"changed")
        with patch("src.core.scanner.probe", side_effect=RuntimeError("test failure")) as probe:
            self.scan()
            self.scan()
            self.assertEqual(probe.call_count, 2)
        row = self.conn.execute("SELECT * FROM media_files").fetchone()
        self.assertEqual(row["duration_sec"], 3)
        self.assertIsNone(row["scan_fingerprint"])
        self.assertEqual(self.conn.execute("SELECT count(*) FROM media_streams").fetchone()[0], 1)

    def test_file_changed_or_cancelled_during_probe_is_not_published(self):
        def changed(_):
            self.video.write_bytes(b"concurrent modification")
            return inventory()
        with patch("src.core.scanner.probe", side_effect=changed):
            self.assertEqual(self.scan(), [])
        cancelled = False
        def cancel(_):
            nonlocal cancelled
            cancelled = True
            return inventory()
        with patch("src.core.scanner.probe", side_effect=cancel):
            self.assertEqual(scan_files([self.video], self.db, cancel_cb=lambda: cancelled), [])

    def test_discovery_checks_cancellation_and_migration_is_repeatable(self):
        with patch("src.core.scanner.probe") as probe:
            self.assertEqual(scan_directory(self.root, self.db, cancel_cb=lambda: True), [])
            probe.assert_not_called()
        init_db(self.db)
        self.assertEqual(self.conn.execute("SELECT max(version) FROM schema_migrations").fetchone()[0], 7)
        self.assertIn("streams_media_type", [r[1] for r in self.conn.execute("PRAGMA index_list(media_streams)")])

    def test_colour_primaries_do_not_imply_hdr(self):
        from src.services.media_info import _hdr_format
        for transfer, expected in (("BT.709", None), ("HLG", "HLG"), ("ARIB STD-B67", "HLG"), ("PQ", "HDR10")):
            self.assertEqual(_hdr_format(SimpleNamespace(transfer_characteristics=transfer, colour_primaries="BT.2020")), expected)
