"""Shared preview-mode controls for the editor and workspace."""
from PyQt6.QtCore import pyqtSignal
from PyQt6.QtWidgets import QWidget, QHBoxLayout, QLabel, QComboBox, QSpinBox, QPushButton, QStyle


class PreviewOptions(QWidget):
    clip_requested = pyqtSignal(int)

    def __init__(self, parent=None, *, clips=False):
        super().__init__(parent)
        self.setObjectName("previewControlBar")
        layout = QHBoxLayout(self)
        layout.setContentsMargins(10, 5, 10, 5)
        self.mode = QComboBox()
        self.mode.addItem("编码预览", "encoded")
        self.mode.addItem("快速预览", "quick")
        self.mode.setToolTip("编码预览使用导出处理链；快速预览为近似效果")
        self.mode.setMinimumWidth(110)
        layout.addWidget(self.mode)
        hint = QLabel("SDR 显示")
        hint.setProperty("role", "hint")
        hint.setToolTip("HDR 图片会映射到 SDR；HDR / Dolby Vision 显示需用短片段实机确认")
        layout.addWidget(hint)
        layout.addStretch()
        self.duration = QSpinBox()
        self.duration.setRange(1, 30)
        self.duration.setValue(5)
        self.duration.setSuffix(" 秒")
        self.duration.setFixedWidth(76)
        self.clip = QPushButton("导出片段")
        self.clip.setIcon(self.style().standardIcon(QStyle.StandardPixmap.SP_DialogSaveButton))
        self.clip.setToolTip("从当前时间点按当前配置导出短片段到输出目录")
        self.clip.clicked.connect(lambda: self.clip_requested.emit(self.duration.value()))
        if clips:
            layout.addWidget(self.duration)
            layout.addWidget(self.clip)
        else:
            self.duration.hide()
            self.clip.hide()

    def render_mode(self):
        return self.mode.currentData()
