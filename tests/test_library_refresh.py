from __future__ import annotations

import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:
    from PyQt6.QtCore import QPersistentModelIndex
    from PyQt6.QtWidgets import QApplication
except ModuleNotFoundError as exc:
    if exc.name != "PyQt6":
        raise
    QApplication = None


@unittest.skipIf(QApplication is None, "PyQt6 is not installed")
class LibraryRefreshTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        from src.core.database import get_connection, init_db
        from src.ui.panels.library_panel import LibraryPanel
        self.tmp = tempfile.TemporaryDirectory(prefix="film_library_refresh_")
        self.root = Path(self.tmp.name)
        init_db(self.root / "film.db")
        self.conn = get_connection(self.root / "film.db")
        self.add_media(1, "Series/Season1/one.mkv")
        self.add_media(2, "Movies/two.mkv")
        self.panel = LibraryPanel()
        self.panel.set_connection(self.conn)
        self.panel.show()
        self.app.processEvents()

    def tearDown(self):
        self.panel.close()
        self.conn.close()
        self.tmp.cleanup()

    def add_media(self, mid, path):
        self.conn.execute("INSERT INTO media_files(id,path,title) VALUES (?,?,?)",
                          (mid, str(self.root / path), path))
        self.conn.commit()

    def test_unchanged_refresh_does_not_rebuild_or_lose_selection(self):
        node = self.panel._nodes[str(self.root / "Series/Season1")]
        index = self.panel._proxy.mapFromSource(node.index())
        self.panel._tree.expandAll()
        self.panel._tree.setCurrentIndex(index)
        kept = QPersistentModelIndex(index)
        with patch.object(self.panel, "_ensure_chain", wraps=self.panel._ensure_chain) as ensure, \
                patch.object(self.panel._model, "clear") as clear:
            for _ in range(20):
                self.panel.refresh()
            ensure.assert_not_called()
            clear.assert_not_called()
        self.assertEqual(self.panel._tree.currentIndex(), kept)
        self.assertTrue(self.panel._tree.isExpanded(index.parent()))

    def test_changed_paths_preserve_survivors_and_prune_unused_ancestors(self):
        series = self.panel._nodes[str(self.root / "Series")]
        selected = self.panel._proxy.mapFromSource(series.index())
        self.panel._tree.expandAll()
        self.panel._tree.setCurrentIndex(selected)
        kept = QPersistentModelIndex(selected)
        self.add_media(3, "Series/Season2/three.mkv")
        self.conn.execute("DELETE FROM media_files WHERE id=2")
        self.conn.commit()
        self.panel.refresh()
        self.assertTrue(kept.isValid())
        self.assertEqual(self.panel._tree.currentIndex(), kept)
        self.assertTrue(self.panel._tree.isExpanded(self.panel._proxy.mapFromSource(series.index())))
        self.assertIs(self.panel._nodes[str(self.root / "Series")], series)
        self.assertFalse(self.panel.contains_directory(str(self.root / "Movies")))
        self.assertTrue(self.panel.contains_directory(str(self.root / "Series/Season2")))
        self.assertEqual([series.child(i).text() for i in range(series.rowCount())], ["Season1", "Season2"])
        self.conn.execute("DELETE FROM media_files")
        self.conn.commit()
        self.panel.refresh()
        self.assertFalse(kept.isValid())
        self.assertEqual(self.panel._model.rowCount(), 0)
        self.assertEqual(self.panel._nodes, {})

    def test_filter_remains_active_and_new_matching_paths_are_visible(self):
        self.panel._search.setText("Season")
        self.add_media(3, "Series/Season2/three.mkv")
        self.panel.refresh()
        node = self.panel._nodes[str(self.root / "Series/Season2")]
        index = self.panel._proxy.mapFromSource(node.index())
        self.assertTrue(index.isValid())
        self.assertTrue(self.panel._tree.isExpanded(index.parent()))
        self.assertEqual(self.panel._search.text(), "Season")


if __name__ == "__main__":
    unittest.main()
