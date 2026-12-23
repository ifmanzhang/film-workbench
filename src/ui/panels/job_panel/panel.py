"""底部任务队列面板：批量控件 + 表格视图。"""
from __future__ import annotations

import sqlite3
from pathlib import Path

from PyQt6.QtCore import Qt, QModelIndex, pyqtSlot, QSignalBlocker, QUrl
from PyQt6.QtGui import QDesktopServices
from PyQt6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel,
    QPushButton, QTableView, QHeaderView,
    QAbstractItemView, QMessageBox, QToolButton, QStyle, QComboBox,
)

from .model import (
    JobModel,
    COL_OP, COL_FILE, COL_PROG, COL_STATUS, COL_OUT, COL_ACTIONS,
    row_actions,
)
from .delegates import ActionDelegate
from src.ui.style_roles import set_hint_label
from src.ui.icons import standard_icon
from src.ui.widgets import install_empty_state


QUEUE_PROGRESS_W = 96
QUEUE_OUTPUT_W = 54
QUEUE_ACTIONS_W = 72


class JobPanel(QWidget):
    """底部任务列表 + 顶部批量按钮组。

    与 :class:`MainWindow` 的耦合通过回调函数（``set_*_callback``）解耦，
    内部不持有处理器实例，只负责显示和发送用户意图。
    """

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._conn: sqlite3.Connection | None = None
        self._cancel_cb = None
        self._start_cb = None
        self._delete_cb = None
        self._retry_cb = None
        self._clear_cb = None
        self._deleting: set[int] = set()
        self._start_all_cb = None
        self._pause_toggled_cb = None
        self._cancel_all_cb = None
        self._delete_all_cb = None
        self._retry_failed_cb = None
        self._visible_limit = 200
        self._total = 0
        self._global_counts = {}
        self._setup_ui()

    def _setup_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 8, 10, 0)
        layout.setSpacing(6)

        hdr = QHBoxLayout()
        hdr.setSpacing(6)
        # 外层 _wrap_panel 已显示「队列」标题栏，这里不再重复显示。

        def _mk_btn(text, slot, role="compact", tip="", checkable=False):
            b = QToolButton()
            b.setText(text)
            b.setProperty("role", role)
            b.setFixedSize(30, 28)
            icons = {"开始全部": QStyle.StandardPixmap.SP_MediaPlay, "暂停调度": QStyle.StandardPixmap.SP_MediaPause,
                     "取消全部": QStyle.StandardPixmap.SP_MediaStop, "删除全部": QStyle.StandardPixmap.SP_TrashIcon,
                     "清除已结束": QStyle.StandardPixmap.SP_DialogResetButton}
            b.setIcon(standard_icon(icons[text], "#edaaaa" if role == "danger" else "#d8d8d8"))
            b.setAccessibleName(text)
            if checkable:
                b.setCheckable(True)
                b.toggled.connect(slot)
            else:
                b.clicked.connect(slot)
            if tip:
                b.setToolTip(text + "（所有批次）\n" + tip)
            return b

        self._start_all_btn  = _mk_btn("开始全部", self._on_start_all_clicked,
                                       tip="恢复调度并启动所有等待中的任务")
        self._pause_btn      = _mk_btn("暂停调度", self._on_pause_toggled,
                                       tip="暂停后续调度，正在处理的任务会继续完成",
                                       checkable=True)
        self._cancel_all_btn = _mk_btn("取消全部", self._on_cancel_all_clicked,
                                       role="danger",
                                       tip="取消正在处理和等待中的任务")
        self._delete_all_btn = _mk_btn("删除全部", self._on_delete_all_clicked,
                                       role="danger",
                                       tip="从队列移除所有任务（运行中先取消）")
        self._clear_btn      = _mk_btn("清除已结束", self._clear_done,
                                       tip="只移除已完成 / 失败 / 已取消的任务")

        self._batch_filter = QComboBox()
        self._batch_filter.setMinimumWidth(120)
        self._batch_filter.setMaximumWidth(380)
        self._batch_filter.setToolTip("按提交批次筛选")
        self._batch_filter.addItem("所有批次", None)
        self._batch_filter.currentIndexChanged.connect(self._filter_changed)
        hdr.addWidget(self._batch_filter, 1)
        hdr.addStretch()
        for b in (self._start_all_btn, self._pause_btn,
                  self._cancel_all_btn, self._delete_all_btn, self._clear_btn):
            hdr.addWidget(b)

        self._retry_failed_btn = QToolButton()
        self._retry_failed_btn.setIcon(standard_icon(QStyle.StandardPixmap.SP_BrowserReload))
        self._retry_failed_btn.setFixedSize(30, 28)
        self._retry_failed_btn.setToolTip("重试当前批次的失败任务（不包含取消、成功或已有后续尝试的记录）")
        self._retry_failed_btn.setAccessibleName("重试本批失败项")
        self._retry_failed_btn.clicked.connect(lambda: self._retry_failed_cb(self._batch_filter.currentData()) if self._retry_failed_cb else None)
        hdr.addWidget(self._retry_failed_btn)

        filter_row = QHBoxLayout()
        self._state_filter = QComboBox()
        for label, value in (("所有状态", ""), ("等待", "pending"), ("运行", "running"), ("完成", "done"), ("失败", "error"), ("已取消", "cancelled")):
            self._state_filter.addItem(label, value)
        self._state_filter.currentIndexChanged.connect(self._filter_changed)
        filter_row.addWidget(self._state_filter)

        self._summary_label = QLabel("")
        set_hint_label(self._summary_label, size="normal")
        self._summary_label.setWordWrap(True)
        layout.addLayout(hdr)
        filter_row.addWidget(self._summary_label, 1)
        self._more_btn = QToolButton()
        self._more_btn.setIcon(standard_icon(QStyle.StandardPixmap.SP_ArrowDown))
        self._more_btn.setToolTip("加载更早的任务记录")
        self._more_btn.clicked.connect(self._load_more)
        filter_row.addWidget(self._more_btn)
        layout.addLayout(filter_row)

        self._model = JobModel()
        self._table = QTableView()
        self._table.setModel(self._model)
        self._empty_label = install_empty_state(self._table, "当前视图没有任务")
        self._table.setItemDelegate(ActionDelegate())
        self._table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self._table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._table.setMouseTracking(True)
        self._table.setTextElideMode(Qt.TextElideMode.ElideMiddle)
        self._table.verticalHeader().setVisible(False)
        hdr_view = self._table.horizontalHeader()
        hdr_view.setStretchLastSection(False)
        hdr_view.setSectionResizeMode(COL_FILE, QHeaderView.ResizeMode.Stretch)
        hdr_view.setSectionResizeMode(COL_OP, QHeaderView.ResizeMode.Fixed)
        self._table.setColumnWidth(COL_OP, 104)
        hdr_view.setSectionResizeMode(COL_PROG, QHeaderView.ResizeMode.Fixed)
        hdr_view.setSectionResizeMode(COL_STATUS, QHeaderView.ResizeMode.ResizeToContents)
        hdr_view.setSectionResizeMode(COL_OUT, QHeaderView.ResizeMode.Stretch)
        hdr_view.setSectionResizeMode(COL_ACTIONS, QHeaderView.ResizeMode.Fixed)
        self._table.setColumnWidth(COL_PROG, QUEUE_PROGRESS_W)
        self._table.setColumnWidth(COL_OUT, QUEUE_OUTPUT_W)
        self._table.setColumnWidth(COL_ACTIONS, QUEUE_ACTIONS_W)
        self._table.setAlternatingRowColors(True)
        self._table.setWordWrap(False)

        self._table.clicked.connect(self._on_click)
        self._model.dataChanged.connect(self._on_model_changed)
        layout.addWidget(self._table)
        detail_row = QHBoxLayout()
        self._detail = QLabel("未选择任务")
        self._detail.setWordWrap(True)
        detail_row.addWidget(self._detail, 1)
        for field, label, icon in (("file_path", "来源", QStyle.StandardPixmap.SP_DirOpenIcon),
                                   ("output_path", "结果", QStyle.StandardPixmap.SP_FileDialogContentsView),
                                   ("log_path", "日志", QStyle.StandardPixmap.SP_FileDialogDetailedView)):
            button = QToolButton()
            button.setIcon(standard_icon(icon))
            button.setFixedSize(30, 28)
            button.setAccessibleName("定位" + label)
            button.clicked.connect(lambda _checked=False, key=field: self._open_location(key))
            setattr(self, "_" + field + "_btn", button)
            detail_row.addWidget(button)
        layout.addLayout(detail_row)
        self._table.selectionModel().selectionChanged.connect(self._update_details)
        self._update_details()

    # ── public API ────────────────────────────────────────────────────────────

    def set_connection(self, conn: sqlite3.Connection) -> None:
        self._conn = conn
        self.refresh()

    def set_cancel_callback(self, cb) -> None:
        self._cancel_cb = cb

    def set_start_callback(self, cb) -> None:
        self._start_cb = cb

    def set_delete_callback(self, cb) -> None:
        self._delete_cb = cb

    def set_retry_callback(self, cb) -> None:
        self._retry_cb = cb

    def set_retry_failed_callback(self, cb) -> None:
        self._retry_failed_cb = cb

    def set_bulk_callbacks(self, start_all=None, pause_toggled=None,
                           cancel_all=None, delete_all=None, clear_finished=None) -> None:
        self._start_all_cb     = start_all
        self._pause_toggled_cb = pause_toggled
        self._cancel_all_cb    = cancel_all
        self._delete_all_cb    = delete_all
        self._clear_cb         = clear_finished

    def set_paused(self, paused: bool) -> None:
        with QSignalBlocker(self._pause_btn):
            self._pause_btn.setChecked(paused)
        self._pause_btn.setText("恢复调度" if paused else "暂停调度")
        self._pause_btn.setToolTip("恢复所有批次调度" if paused else "暂停所有批次的后续调度，正在运行的任务会继续")
        self._pause_btn.setIcon(standard_icon(QStyle.StandardPixmap.SP_MediaPlay if paused else QStyle.StandardPixmap.SP_MediaPause))
        self._model.set_paused(paused)
        self._update_bulk_states()

    def mark_deleting(self, ids: list[int]) -> None:
        self._deleting.update(ids)
        for job_id in ids:
            self._model.update_row(job_id, status="cancelling")

    def clear_deleting(self, ids: list[int]) -> None:
        self._deleting.difference_update(ids)

    def refresh(self) -> None:
        if self._conn is None:
            return
        self._refresh_batches()
        batch, state = self._batch_filter.currentData(), self._state_filter.currentData()
        where = " WHERE (? IS NULL OR COALESCE(j.batch_id,'')=?) AND (?='' OR j.status=?)"
        args = (batch, batch, state, state)
        self._total = self._conn.execute("SELECT count(*) FROM processing_jobs j" + where, args).fetchone()[0]
        rows = self._conn.execute(
            """SELECT j.id, j.operation, j.status, j.progress, j.output_path, j.log_path, j.batch_id, j.retry_of,
                      m.path as file_path, EXISTS(SELECT 1 FROM processing_jobs c WHERE c.retry_of=j.id) as has_retry
               FROM processing_jobs j
               LEFT JOIN media_files m ON j.file_id = m.id""" + where +
            " ORDER BY j.created_at DESC, j.id DESC LIMIT ?", (*args, self._visible_limit)
        ).fetchall()
        self._model.load([dict(r) for r in rows])
        self._deleting.intersection_update(row["id"] for row in rows)
        for job_id in self._deleting:
            self._model.update_row(job_id, status="cancelling")
        from src.core.database.jobs import failed_leaf_jobs
        self._retry_failed_btn.setEnabled(bool(failed_leaf_jobs(self._conn, batch)))
        self._global_counts = dict(self._conn.execute("SELECT status, count(*) FROM processing_jobs GROUP BY status"))
        self._update_bulk_states()
        self._update_summary()

    def _update_bulk_states(self):
        if self._conn is None:
            return
        counts = self._global_counts
        self._start_all_btn.setEnabled(bool(counts.get("pending") or self._model.is_paused))
        self._cancel_all_btn.setEnabled(bool(counts.get("pending") or counts.get("running")))
        self._delete_all_btn.setEnabled(bool(sum(counts.values())))
        self._clear_btn.setEnabled(any(counts.get(status) for status in ("done", "error", "cancelled")))

    def _refresh_batches(self):
        selected = self._batch_filter.currentData()
        with QSignalBlocker(self._batch_filter):
            self._batch_filter.clear()
            self._batch_filter.addItem("所有批次", None)
            for row in self._conn.execute("SELECT batch_id, min(created_at) as created, count(*) as total "
                                          "FROM processing_jobs GROUP BY batch_id ORDER BY max(id) DESC"):
                key = row["batch_id"] or ""
                label = f"{row['created']} · {row['total']} 项" if key else f"未分组 · {row['total']} 项"
                self._batch_filter.addItem(label, key)
                self._batch_filter.setItemData(self._batch_filter.count() - 1, key or "旧任务及单独提交", Qt.ItemDataRole.ToolTipRole)
            self._batch_filter.setCurrentIndex(max(0, self._batch_filter.findData(selected)))

    def _filter_changed(self):
        self._visible_limit = 200
        self.refresh()

    def _load_more(self):
        self._visible_limit += 200
        self.refresh()

    @pyqtSlot(int, float)
    def on_progress(self, job_id: int, pct: float) -> None:
        status = "cancelling" if job_id in self._deleting else "running"
        state = self._state_filter.currentData()
        present = job_id in self._model._index_by_id
        if state and ((state == status and not present) or (state != status and present)):
            self.refresh()
        self._model.update_row(job_id, progress=pct, status=status)

    @pyqtSlot(int)
    def on_started(self, job_id: int) -> None:
        self.on_progress(job_id, 0)
        self.refresh()

    @pyqtSlot(int, str)
    def on_finished(self, job_id: int, output_path: str) -> None:
        self._model.update_row(job_id, progress=100.0, status="done",
                               output_path=output_path)
        self.refresh()

    @pyqtSlot(int, str)
    def on_failed(self, job_id: int, msg: str) -> None:
        self._model.update_row(job_id, status="error")
        self.refresh()

    @pyqtSlot(int)
    def on_cancelled(self, job_id: int) -> None:
        self._model.update_row(job_id, status="cancelled")
        self.refresh()

    def add_job(self, job_row: dict) -> None:
        if self._conn is not None:
            self.refresh()
        else:
            self._model.insert_top(job_row)
            self._update_summary()

    # ── click routing ─────────────────────────────────────────────────────────

    def _on_click(self, index: QModelIndex) -> None:
        row_idx  = index.row()
        job_id   = self._model.job_id_at(row_idx)
        status   = self._model.status_at(row_idx)

        if index.column() == COL_ACTIONS:
            actions = row_actions(status, paused=self._model.is_paused, retried=index.data(Qt.ItemDataRole.UserRole + 2))
            if not actions or job_id is None:
                return
            cell_rect = self._table.visualRect(index)
            rects = ActionDelegate.action_rects(cell_rect, len(actions))
            click_pos = self._table.viewport().mapFromGlobal(
                self._table.cursor().pos()
            )
            chosen_key = None
            for (key, _, _), rect in zip(actions, rects):
                if rect.contains(click_pos):
                    chosen_key = key
                    break
            if chosen_key == "cancel" and self._cancel_cb:
                self._cancel_cb(job_id)
            elif chosen_key == "start" and self._start_cb:
                self._start_cb(job_id)
            elif chosen_key == "delete" and self._delete_cb:
                self._delete_cb(job_id)
            elif chosen_key == "retry" and self._retry_cb:
                self._retry_cb(job_id)
            return

        # 错误行：单击显示详细信息
        if status == "error" and self._conn and job_id is not None:
            err = self._conn.execute(
                "SELECT error_msg FROM processing_jobs WHERE id=?", (job_id,)
            ).fetchone()
            if err and err["error_msg"]:
                QMessageBox.critical(self, "任务失败", err["error_msg"])

    # ── bulk button slots ────────────────────────────────────────────────────

    def _on_start_all_clicked(self) -> None:
        if self._start_all_cb:
            self._start_all_cb()

    def _on_pause_toggled(self, paused: bool) -> None:
        self.set_paused(paused)
        if self._pause_toggled_cb:
            self._pause_toggled_cb(paused)

    def _on_cancel_all_clicked(self) -> None:
        if self._cancel_all_cb:
            self._cancel_all_cb()

    def _on_delete_all_clicked(self) -> None:
        if self._delete_all_cb:
            self._delete_all_cb()

    def _clear_done(self) -> None:
        if self._clear_cb:
            self._clear_cb()

    # ── helpers ───────────────────────────────────────────────────────────────

    def _on_model_changed(self, first, last, *_):
        if first.column() == last.column() and first.column() in (COL_PROG, COL_ACTIONS):
            return
        self._update_summary()

    def _update_summary(self) -> None:
        c = self._model.counts()
        parts = []
        if c.get("running"):   parts.append(f"运行中 {c['running']}")
        if c.get("pending"):   parts.append(f"等待 {c['pending']}")
        if c.get("done"):      parts.append(f"完成 {c['done']}")
        if c.get("error"):     parts.append(f"错误 {c['error']}")
        if c.get("cancelled"): parts.append(f"已取消 {c['cancelled']}")
        if c.get("cancelling"): parts.append(f"移除中 {c['cancelling']}")
        self._summary_label.setText(" · ".join(parts))
        self._summary_label.setToolTip(f"显示 {self._model.rowCount()} / {self._total} 条记录")
        self._more_btn.setEnabled(self._model.rowCount() < self._total)
        if self._conn is None:
            self._retry_failed_btn.setEnabled(False)
        self._update_details()

    def _selected_row(self):
        index = self._table.currentIndex()
        if index.isValid() and index.row() < len(self._model._rows):
            return self._model._rows[index.row()]
        return {}

    def _update_details(self, *_args):
        row = self._selected_row()
        text = f"任务 #{row['id']}" if row else "未选择任务"
        if row.get("retry_of"):
            text += f" · 重试 #{row['retry_of']}"
        self._detail.setText(text)
        for field, label in (("file_path", "来源"), ("output_path", "结果"), ("log_path", "日志")):
            button = getattr(self, "_" + field + "_btn")
            path = row.get(field) or ""
            button.setToolTip(f"定位{label}\n{path}" if path else f"暂无{label}")
            button.setEnabled(bool(path and Path(path).exists()))

    def _open_location(self, field):
        path = self._selected_row().get(field)
        if not path or not Path(path).exists():
            return
        target = Path(path) if Path(path).is_dir() else Path(path).parent
        if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(target))):
            QMessageBox.warning(self, "无法打开目录", str(target))
