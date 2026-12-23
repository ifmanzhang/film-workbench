import copy
import os
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QApplication, QDialog
from src.ui.dialogs.track_dialog import TrackDialog, TrackInventoryWorker


def inventory():
    return {"streams": [
        {"index": 0, "codec_type": "video", "codec_name": "hevc"},
        {"index": 1, "codec_type": "audio", "codec_name": "aac", "tags": {"language": "eng"}, "disposition": {"default": 1}},
        {"index": 2, "codec_type": "audio", "codec_name": "aac", "tags": {"language": "chi"}},
        {"index": 3, "codec_type": "subtitle", "codec_name": "ass", "tags": {"language": "chi"}},
        {"index": 4, "codec_type": "video", "codec_name": "mjpeg", "disposition": {"attached_pic": 1}},
    ]}


class TrackEditorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def dialog(self, params=None):
        with mock.patch.object(TrackInventoryWorker, "start"):
            dialog = TrackDialog("source", "probe", params or {})
        self.addCleanup(dialog.close)
        dialog._loaded(inventory())
        return dialog

    def test_reorder_metadata_and_cover_removal_roundtrip(self):
        dialog = self.dialog()
        dialog.table.item(1, 6).setCheckState(Qt.CheckState.Unchecked)
        dialog.table.item(2, 6).setCheckState(Qt.CheckState.Checked)
        dialog.table.item(2, 5).setText("Chinese Main")
        dialog.table.item(3, 7).setCheckState(Qt.CheckState.Checked)
        dialog.table.item(4, 0).setCheckState(Qt.CheckState.Unchecked)
        dialog.table.selectRow(2)
        dialog._move(-1)
        dialog.accept()
        self.assertEqual(dialog.result(), QDialog.DialogCode.Accepted)
        rules = dialog.rules
        self.assertEqual([r["stream_index"] for r in rules], [0, 2, 1, 3, 4])
        self.assertTrue(rules[1]["is_default"])
        self.assertFalse(rules[-1]["keep"])
        again = self.dialog({"track_rules": rules})
        again.accept()
        self.assertEqual(again.rules, rules)

    def test_conflicting_defaults_and_invalid_language_block(self):
        dialog = self.dialog()
        dialog.table.item(2, 6).setCheckState(Qt.CheckState.Checked)
        dialog.accept()
        self.assertFalse(dialog.rules)
        self.assertIn("default", dialog.status.text())
        dialog.table.item(2, 6).setCheckState(Qt.CheckState.Unchecked)
        dialog.table.item(2, 4).setText("invalid")
        dialog.accept()
        self.assertFalse(dialog.rules)

    def test_layout_drift_is_visible_and_no_source_mutation(self):
        info = inventory()
        original = copy.deepcopy(info)
        dialog = self.dialog({"track_rules": [{"stream_index": 1, "codec_name": "dts"}]})
        dialog._loaded(info)
        self.assertEqual(dialog.status.property("state"), "warning")
        self.assertEqual(info, original)
        self.assertFalse(dialog.table.item(0, 0).flags() & Qt.ItemFlag.ItemIsUserCheckable)


if __name__ == "__main__":
    unittest.main()
