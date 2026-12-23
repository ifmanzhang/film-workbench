from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from PyQt6.QtCore import Qt, QAbstractTableModel, QModelIndex
from PyQt6.QtGui import QColor
from PyQt6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QTableView,
    QHeaderView, QAbstractItemView, QGroupBox, QComboBox,
    QPushButton, QMessageBox, QFrame, QSizePolicy,
)

import sqlite3

from src.core.database import get_setting
from src.ui.style_roles import set_hint_label

_NO_WINDOW = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0

_STREAM_COLS = ["#", "类型", "编码", "语言", "分辨率", "声道", "采样率", "位深", "HDR", "默认"]
_TYPE_ZH = {"video": "视频", "audio": "音频", "subtitle": "字幕", "attachment": "附件"}


def _resolution(row: sqlite3.Row) -> str:
    w, h = row["width"], row["height"]
    if w and h:
        return f"{w}×{h}"
    return "—"


def _channels(row: sqlite3.Row) -> str:
    c = row["channels"]
    if c is None:
        return "—"
    mapping = {1: "单声道", 2: "立体声", 6: "5.1", 8: "7.1"}
    return mapping.get(c, str(c))


def _sample_rate(row: sqlite3.Row) -> str:
    s = row["sample_rate"]
    if s is None:
        return "—"
    return f"{s // 1000} kHz" if s >= 1000 else f"{s} Hz"


def _track_label(row: sqlite3.Row) -> str:
    """Human-readable label for an audio or subtitle track."""
    parts = []
    if row["language"] and row["language"] not in ("und", ""):
        parts.append(row["language"].upper())
    if row["title"]:
        parts.append(row["title"])
    if row["codec"]:
        parts.append(row["codec"])
    if row["stream_type"] == "audio":
        ch = _channels(row)
        if ch != "—":
            parts.append(ch)
    idx = row["stream_index"]
    label = " / ".join(parts) if parts else f"轨道 {idx}"
    return f"[{idx}] {label}"


class _StreamModel(QAbstractTableModel):
    def __init__(self) -> None:
        super().__init__()
        self._rows: list[sqlite3.Row] = []

    def load(self, rows: list[sqlite3.Row]) -> None:
        self.beginResetModel()
        self._rows = rows
        self.endResetModel()

    def rowCount(self, parent=QModelIndex()) -> int:
        return len(self._rows)

    def columnCount(self, parent=QModelIndex()) -> int:
        return len(_STREAM_COLS)

    def headerData(self, section: int, orientation, role=Qt.ItemDataRole.DisplayRole):
        if role == Qt.ItemDataRole.DisplayRole and orientation == Qt.Orientation.Horizontal:
            return _STREAM_COLS[section]
        return None

    def data(self, index: QModelIndex, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid():
            return None
        row = self._rows[index.row()]
        col = index.column()

        if role == Qt.ItemDataRole.DisplayRole:
            dispatch = [
                lambda r: str(r["stream_index"]) if r["stream_index"] is not None else "—",
                lambda r: _TYPE_ZH.get(r["stream_type"], r["stream_type"] or "—"),
                lambda r: r["codec"] or "—",
                lambda r: r["language"] or "—",
                lambda r: _resolution(r),
                lambda r: _channels(r),
                lambda r: _sample_rate(r),
                lambda r: str(row["bit_depth"]) if row["bit_depth"] else "—",
                lambda r: r["hdr_format"] or "—",
                lambda r: "✓" if r["is_default"] else "",
            ]
            return dispatch[col](row)

        if role == Qt.ItemDataRole.BackgroundRole:
            if row["stream_type"] == "video" and row["hdr_format"]:
                return QColor("#363127")

        if role == Qt.ItemDataRole.ToolTipRole:
            if row["stream_type"] == "video" and row["hdr_format"]:
                return f"HDR 片源：{row['hdr_format']}，转码时请注意色调映射"

        return None


class StreamPanel(QWidget):
    """Right panel: track details + default-track controls for the selected media file."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._conn: sqlite3.Connection | None = None
        self._current_id: int | None = None
        self._current_path: str = ""
        self._audio_indices: list[int] = []    # stream_index for audio tracks
        self._sub_indices: list[int] = []      # stream_index for subtitle tracks
        self._setup_ui()

    def _setup_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(4, 4, 4, 4)
        layout.setSpacing(6)

        # ── Title ──────────────────────────────────────────────────────────
        self._title_label = QLabel("请选择媒体文件")
        self._title_label.setAlignment(Qt.AlignmentFlag.AlignLeft)
        self._title_label.setWordWrap(True)
        layout.addWidget(self._title_label)

        # ── Track table ────────────────────────────────────────────────────
        group = QWidget()
        group_layout = QVBoxLayout(group)
        group_layout.setContentsMargins(4, 4, 4, 4)

        self._stream_model = _StreamModel()
        self._stream_table = QTableView()
        self._stream_table.setModel(self._stream_model)
        self._stream_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._stream_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self._stream_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._stream_table.verticalHeader().setVisible(False)
        self._stream_table.horizontalHeader().setSectionResizeMode(
            QHeaderView.ResizeMode.ResizeToContents
        )
        self._stream_table.horizontalHeader().setStretchLastSection(False)
        self._stream_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        self._stream_table.setAlternatingRowColors(True)
        # No max-height — let the table grow to fill available vertical space
        group_layout.addWidget(self._stream_table)

        # Group box stretches to fill remaining vertical space
        group.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Expanding)
        layout.addWidget(group, stretch=1)

        # ── Path label ─────────────────────────────────────────────────────
        from src.ui.widgets import ElidedLabel
        self._path_label = ElidedLabel("")
        self._path_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        set_hint_label(self._path_label)
        layout.addWidget(self._path_label)

        # 默认轨道设置已迁到预设的「默认轨道」section（按语言配置，批量适配）。

    # ── public API ──────────────────────────────────────────────────────────

    def set_connection(self, conn: sqlite3.Connection) -> None:
        self._conn = conn

    def clear(self, message="未选择媒体") -> None:
        self._current_id = None
        self._current_path = ""
        self._title_label.setText(message)
        self._path_label.clear()
        self._stream_model.load([])

    def show_media(self, media_id: int) -> None:
        if self._conn is None:
            return
        self._current_id = media_id

        row = self._conn.execute(
            "SELECT * FROM media_files WHERE id = ?", (media_id,)
        ).fetchone()
        if row is None:
            return

        self._current_path = row["path"]
        title = row["title"] or ""
        year = f" ({row['year']})" if row["year"] else ""
        self._title_label.setText(f"<b>{title}{year}</b>")
        self._path_label.setText(row["path"])

        streams = self._conn.execute(
            "SELECT * FROM media_streams WHERE media_id = ? ORDER BY stream_index",
            (media_id,)
        ).fetchall()
        self._stream_model.load(streams)
        self._stream_table.resizeColumnsToContents()

        # 默认轨道设置已迁到预设面板，此处不再处理

    def _populate_default_combos_DEPRECATED(self, streams: list) -> None:
        """Fill audio and subtitle combo boxes from stream list."""
        audio_streams = [s for s in streams if s["stream_type"] == "audio"]
        sub_streams   = [s for s in streams if s["stream_type"] == "subtitle"]

        self._audio_indices = [s["stream_index"] for s in audio_streams]
        self._sub_indices   = [s["stream_index"] for s in sub_streams]

        self._audio_combo.blockSignals(True)
        self._sub_combo.blockSignals(True)

        self._audio_combo.clear()
        for s in audio_streams:
            self._audio_combo.addItem(_track_label(s), s["stream_index"])
        if not audio_streams:
            self._audio_combo.addItem("（无音频轨）", -1)

        self._sub_combo.clear()
        self._sub_combo.addItem("（无 / 关闭默认字幕）", -1)
        for s in sub_streams:
            self._sub_combo.addItem(_track_label(s), s["stream_index"])

        # Pre-select current defaults
        for i, s in enumerate(audio_streams):
            if s["is_default"]:
                self._audio_combo.setCurrentIndex(i)
                break
        sub_default_set = False
        for s in sub_streams:
            if s["is_default"]:
                # find index in combo (+1 because "none" item is at 0)
                for i in range(self._sub_combo.count()):
                    if self._sub_combo.itemData(i) == s["stream_index"]:
                        self._sub_combo.setCurrentIndex(i)
                        sub_default_set = True
                        break
        if not sub_default_set:
            self._sub_combo.setCurrentIndex(0)  # "none"

        self._audio_combo.blockSignals(False)
        self._sub_combo.blockSignals(False)

    # ── mkvpropedit ──────────────────────────────────────────────────────────

    def _on_apply_default_tracks_DEPRECATED(self) -> None:
        if not self._current_path:
            return
        if self._conn is None:
            return

        mkvpropedit = get_setting(self._conn, "mkvpropedit_path") or "mkvpropedit"
        if not Path(mkvpropedit).exists() and mkvpropedit == "mkvpropedit":
            QMessageBox.warning(
                self, "mkvpropedit 未找到",
                "请在「设置」中配置 mkvpropedit 路径（MKVToolNix 组件）。"
            )
            return

        chosen_audio = self._audio_combo.currentData()   # stream_index or -1
        chosen_sub   = self._sub_combo.currentData()     # stream_index or -1

        # Build mkvpropedit command
        # Format: --edit track:@<N+1> --set flag-default=1
        # N is stream_index (0-based), mkvpropedit track id is 1-based within type
        # Actually mkvpropedit uses "track:@<absolute-index+1>" where index is
        # the 0-based position in the file. stream_index should work directly.
        cmd = [mkvpropedit, self._current_path]

        # Audio tracks
        for idx in self._audio_indices:
            flag = 1 if idx == chosen_audio else 0
            cmd += ["--edit", f"track:@{idx + 1}", "--set", f"flag-default={flag}"]

        # Subtitle tracks
        for idx in self._sub_indices:
            flag = 1 if idx == chosen_sub else 0
            cmd += ["--edit", f"track:@{idx + 1}", "--set", f"flag-default={flag}"]

        if len(cmd) == 2:
            QMessageBox.information(self, "默认轨道", "没有可修改的轨道。")
            return

        self._apply_btn.setEnabled(False)
        self._apply_btn.setText("写入中…")

        try:
            r = subprocess.run(
                cmd,
                capture_output=True, text=True, timeout=30,
                creationflags=_NO_WINDOW,
                encoding="utf-8", errors="replace",
            )
            if r.returncode == 0:
                QMessageBox.information(
                    self, "默认轨道",
                    "✓ 已成功写入默认轨道设置。\n\n"
                    f"默认音轨：轨道 {chosen_audio}\n"
                    f"默认字幕：{'无' if chosen_sub == -1 else f'轨道 {chosen_sub}'}"
                )
                # Refresh DB data for this file
                if self._current_id and self._conn:
                    self._refresh_stream_defaults(chosen_audio, chosen_sub)
            else:
                err = r.stderr or r.stdout or "（无错误输出）"
                QMessageBox.critical(
                    self, "mkvpropedit 失败",
                    f"返回码 {r.returncode}\n\n{err[:800]}"
                )
        except subprocess.TimeoutExpired:
            QMessageBox.critical(self, "超时", "mkvpropedit 执行超时（30s）。")
        except FileNotFoundError:
            QMessageBox.critical(
                self, "mkvpropedit 未找到",
                f"找不到 mkvpropedit：{mkvpropedit}"
            )
        finally:
            self._apply_btn.setEnabled(True)
            self._apply_btn.setText("写入默认轨道")

    def _refresh_stream_defaults(self, audio_idx: int, sub_idx: int) -> None:
        """Update is_default in DB to reflect the new state."""
        if not self._conn or not self._current_id:
            return
        try:
            # Update audio defaults
            for idx in self._audio_indices:
                self._conn.execute(
                    "UPDATE media_streams SET is_default=? WHERE media_id=? AND stream_index=?",
                    (1 if idx == audio_idx else 0, self._current_id, idx)
                )
            # Update subtitle defaults
            for idx in self._sub_indices:
                self._conn.execute(
                    "UPDATE media_streams SET is_default=? WHERE media_id=? AND stream_index=?",
                    (1 if idx == sub_idx else 0, self._current_id, idx)
                )
            self._conn.commit()
            # Reload the table to show updated ✓ marks
            streams = self._conn.execute(
                "SELECT * FROM media_streams WHERE media_id = ? ORDER BY stream_index",
                (self._current_id,)
            ).fetchall()
            self._stream_model.load(streams)
            self._stream_table.resizeColumnsToContents()
        except Exception:
            pass
