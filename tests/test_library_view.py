import os
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


class LibraryViewTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PyQt6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        from src.core.database import init_db, get_connection
        from src.ui.panels.media_list import MediaList
        self.tmp = tempfile.TemporaryDirectory(prefix="film_library_unit_")
        self.addCleanup(self.tmp.cleanup)
        db = Path(self.tmp.name) / "film.db"
        init_db(db)
        self.conn = get_connection(db)
        self.addCleanup(self.conn.close)
        for mid, title, duration, size, path in (
            (1, "Alpha", 9, 100, "D:/Media_100%/a.mkv"),
            (2, "Beta", 100, 9, "D:/Media_100%/b.mkv"),
            (3, "Gamma", 60, 50, "D:/MediaX1000/c.mkv"),
            (4, "Unknown", None, None, "D:/Other/unknown.mkv"),
        ):
            self.conn.execute("INSERT INTO media_files(id,path,title,duration_sec,file_size_bytes) VALUES (?,?,?,?,?)", (mid, path, title, duration, size))
        for mid, width, height, hdr in ((1, 1920, 1080, ""), (2, 3840, 2160, "HDR10"), (3, 3840, 2160, "Dolby Vision / HDR10")):
            self.conn.execute("INSERT INTO media_streams(media_id,stream_type,width,height,hdr_format) VALUES (?,'video',?,?,?)", (mid, width, height, hdr))
        self.conn.execute("INSERT INTO media_streams(media_id,stream_type) VALUES (1,'subtitle')")
        self.conn.commit()
        self.panel = MediaList()
        self.panel.set_connection(self.conn)
        self.addCleanup(self.panel.close)

    def visible_ids(self):
        from PyQt6.QtCore import Qt
        return [self.panel._proxy.index(i, 0).data(Qt.ItemDataRole.UserRole) for i in range(self.panel._proxy.rowCount())]

    def test_mediainfo_hdr_names(self):
        from src.services.library_query import hdr_class
        for name, expected in (("SMPTE ST 2086", "HDR10"), ("SMPTE ST 2084", "HDR10"),
                               ("PQ", "HDR10"), ("HLG", "HLG"),
                               ("Dolby Vision / SMPTE ST 2086", "DV"), ("", "SDR")):
            with self.subTest(name=name):
                self.assertEqual(hdr_class({"hdr": name, "video_count": 1}), expected)

    def test_search_sort_and_filters_map_to_source_ids(self):
        from PyQt6.QtCore import Qt
        self.panel._table.sortByColumn(2, Qt.SortOrder.AscendingOrder)
        self.assertEqual(self.visible_ids(), [4, 1, 3, 2])
        self.panel._table.sortByColumn(3, Qt.SortOrder.DescendingOrder)
        self.assertEqual(self.visible_ids(), [1, 3, 2, 4])
        self.panel._set_filter("hdr", "DV")
        self.assertEqual(self.visible_ids(), [3])
        self.panel._table.selectRow(0)
        self.assertEqual(self.panel.selected_ids(), [3])
        self.panel._search.setText("gamma c.mkv")
        self.assertEqual(self.visible_ids(), [3])
        self.panel._search.setText("no match")
        self.assertEqual(self.panel.selected_ids(), [])

    def test_missing_subtitles_excludes_unknown_unprobed_files(self):
        self.panel._set_filter("subtitles", "missing")
        self.assertEqual(self.visible_ids(), [2, 3])
        self.panel._set_filter("hdr", "HDR10")
        self.assertEqual(self.visible_ids(), [2])
        self.panel._set_filter("resolution", "1080")
        self.assertEqual(self.visible_ids(), [])
        self.panel._clear_filters()
        self.assertEqual(len(self.visible_ids()), 4)

    def test_directory_wildcards_are_literal(self):
        self.panel.load_by_directory("D:/Media_100%")
        self.assertEqual(self.visible_ids(), [1, 2])

    def episode_rows(self):
        for mid, path, title in (
            (1, "D:/Media_100%/Show.S01E01.mkv", "Alpha"),
            (2, "D:/Media_100%/Show.S02E08.mkv", "Beta"),
            (3, "D:/MediaX1000/Show.EP012.mkv", "Gamma"),
            (4, "D:/Other/movie.2024.mkv", "Unknown"),
        ):
            self.conn.execute("UPDATE media_files SET path=?,title=? WHERE id=?", (path, title, mid))
        self.conn.commit()
        self.panel.load_all()

    def test_episode_ranges_combine_with_search_and_existing_filters(self):
        self.episode_rows()
        self.panel._episode_filter.setText("1-5,8,12")
        self.assertEqual(self.visible_ids(), [1, 2, 3])
        self.panel._set_filter("hdr", "HDR10")
        self.assertEqual(self.visible_ids(), [2])
        self.panel._search.setText("Gamma")
        self.assertEqual(self.visible_ids(), [])
        self.panel._clear_filters()
        self.assertEqual(self.visible_ids(), [3])
        self.assertEqual(self.panel._search.text(), "Gamma")
        self.assertEqual(self.panel._episode_filter.text(), "")

    def test_invalid_episode_range_clears_selection_without_reselecting(self):
        from PyQt6.QtTest import QSignalSpy
        self.episode_rows()
        selected = QSignalSpy(self.panel.media_multi_selected)
        self.panel._table.selectAll()
        self.panel._episode_filter.setText("1-5,8")
        self.assertEqual(self.panel.selected_ids(), [1, 2])
        self.assertEqual(selected[-1][0], [1, 2])
        self.panel._episode_filter.setText("5-1")
        self.assertEqual(self.visible_ids(), [])
        self.assertEqual(self.panel.selected_ids(), [])
        self.assertEqual(selected[-1][0], [])
        self.assertEqual(self.panel._status.property("state"), "error")
        self.panel._episode_filter.clear()
        self.assertEqual(len(self.visible_ids()), 4)
        self.assertEqual(self.panel.selected_ids(), [])
        self.assertEqual(self.panel._status.property("state"), "muted")

    def test_episode_filter_persists_through_directory_and_incremental_refresh(self):
        self.episode_rows()
        self.panel._episode_filter.setText("8,12")
        self.panel.load_by_directory("D:/Media_100%")
        self.assertEqual(self.visible_ids(), [2])
        self.panel._table.selectRow(0)
        self.panel.load_all()
        self.assertEqual(self.visible_ids(), [2, 3])
        self.assertEqual(self.panel.selected_ids(), [2])
        self.conn.execute("UPDATE media_files SET path='D:/Media_100%/Show.S02E09.mkv' WHERE id=2")
        self.conn.commit()
        self.panel.load_all()
        self.assertEqual(self.visible_ids(), [3])
        self.assertEqual(self.panel.selected_ids(), [])

    def test_episode_filter_rejects_truncated_long_paste(self):
        self.episode_rows()
        self.panel._episode_filter.setText("1," * 200)
        self.assertEqual(self.visible_ids(), [])
        self.assertTrue(self.panel._proxy.episode_error)

    def test_refresh_keeps_selection_without_resetting_or_rescanning(self):
        from PyQt6.QtTest import QSignalSpy
        resets = QSignalSpy(self.panel._model.modelReset)
        self.panel._table.selectRow(1)
        self.conn.execute("UPDATE media_files SET title='Zeta' WHERE id=2")
        self.conn.commit()
        self.panel.load_all()
        self.assertEqual(self.panel.selected_ids(), [2])
        self.assertEqual(len(resets), 0)
        self.assertIn("混合", self.panel.selection_summary([1, 2]))
        self.conn.execute("DELETE FROM media_files WHERE id=2")
        self.conn.commit()
        self.panel.load_all()
        self.assertEqual(self.panel.selected_ids(), [])

    def test_initial_rows_insert_in_one_notification_and_duplicates_rejected(self):
        from PyQt6.QtTest import QSignalSpy
        from src.ui.panels.media_list import _MediaTableModel
        model = _MediaTableModel()
        inserts = QSignalSpy(model.rowsInserted)
        model.load([{"id": i} for i in range(10)])
        self.assertEqual(len(inserts), 1)
        with self.assertRaises(ValueError):
            model.load([{"id": 1}, {"id": 1}])
        self.assertEqual(model.rowCount(), 10)
