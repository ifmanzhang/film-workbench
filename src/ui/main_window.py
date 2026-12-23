from __future__ import annotations
import json
import os
from pathlib import Path
import sqlite3

from PyQt6.QtCore import Qt, QTimer, QSignalBlocker
from PyQt6.QtWidgets import (
    QMainWindow, QWidget, QSplitter, QToolBar,
    QFileDialog, QStatusBar, QLabel, QProgressDialog,
    QMessageBox, QApplication, QVBoxLayout, QHBoxLayout,
    QPushButton, QLineEdit, QStackedWidget, QStyle, QTabBar, QToolButton, QMenu,
)
from PyQt6.QtGui import QAction

from src.core.database import (
    get_connection, init_db, get_setting, set_setting, transaction, DB_PATH,
    recover_interrupted_jobs,
)
from src.ui.controllers import JobDispatcher
from src.services.tool_finder import status_label, ToolStatus
from src.core.job_queue import JobQueue
from src.ui.panels import (
    LibraryPanel, MediaList, StreamPanel, JobPanel, PresetBrowser,
    PresetParamPanel, PreviewPanel,
)
from src.ui.dialogs import SettingsDialog
from src.ui.job_messages import format_job_finished_message
from src.ui.thread_lifecycle import request_worker_stop
from src.ui.icons import standard_icon
from src.ui.widgets import ElidedLabel
# ProcessDialog 现由 PresetController 负责打开
from src.workers.episode_match import EpisodeMatchWorker as _EpisodeMatchWorker
from src.workers.scan_worker import ScanWorker as _ScanWorker
from src.workers.tool_detect_worker import ToolDetectWorker as _ToolDetectWorker


class MainWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("Film — 影视处理工作台")
        self.resize(1400, 860)

        init_db()
        self._conn = get_connection()
        with transaction(self._conn):
            self._recovered_job_count = recover_interrupted_jobs(self._conn)
        self._current_media_id: int | None = None
        self._tool_status: ToolStatus | None = None
        self._scan_worker: _ScanWorker | None = None
        self._detect_worker: _ToolDetectWorker | None = None

        self._job_queue = JobQueue(self)
        self._selected_media_ids: list[int] = []
        self._match_worker: _EpisodeMatchWorker | None = None
        self._tmdb_show_cache: dict[str, int | None] = {}
        self._tmdb_zh_cache: dict[str, str] = {}
        self._shutdown_started = False
        self._shutdown_complete = False
        self._shutdown_drain_pending = False
        # 记住左侧目录树最后选中的目录，匹配/撤销完成后可以恢复中间栏视图，
        # 避免每次操作后跳回"全部文件"。None 表示当前显示全部。
        self._current_library_dir: str | None = None
        self._build_ui()
        self._wire_job_queue()
        from src.ui.controllers import PresetController
        self._presets = PresetController(
            window=self,
            conn=self._conn,
            browser=self._preset_browser,
            tool_status_getter=lambda: self._tool_status,
            status_bar=self._status_bar,
        )
        self._presets.refresh()
        self._refresh_all()
        self._start_tool_detection()
        if self._recovered_job_count:
            self._status_bar.showMessage(
                f"已将 {self._recovered_job_count} 个中断任务恢复为等待中。",
                8000,
            )

    # ── UI construction ────────────────────────────────────────────────────

    def _build_ui(self) -> None:
        # Menus share handlers with the persistent workspace actions.
        self._build_menubar()
        self._library = LibraryPanel()
        self._library.set_connection(self._conn)
        self._library.file_selected.connect(self._on_library_file_selected)
        self._library.directory_selected.connect(self._on_library_directory_selected)
        self._library.match_episodes_requested.connect(self._on_match_episodes)

        self._media_list = MediaList()
        self._media_list.set_connection(self._conn)
        self._media_list.media_selected.connect(self._on_media_selected)
        self._media_list.media_multi_selected.connect(self._on_media_multi_selected)
        self._media_list.apply_series_requested.connect(self._on_manual_apply_series)
        self._media_list.apply_episode_requested.connect(self._on_manual_apply_episode)
        self._media_list._metadata_bar.addWidget(self._library._match_btn)

        self._job_panel = JobPanel()
        self._job_panel.set_connection(self._conn)
        self._output_bar = self._build_output_subbar()

        self._stream_panel = StreamPanel()
        self._stream_panel.set_connection(self._conn)

        self._preset_browser = PresetBrowser()
        self._preset_browser.set_connection(self._conn)
        self._preset_browser.preset_activated.connect(self._select_preset)
        self._preset_browser.manage_requested.connect(self._on_preset_manage_request)

        self._preset_param_panel = PresetParamPanel()
        self._preset_param_panel.set_connection(self._conn)
        self._preset_browser.preset_selected.connect(self._on_preset_selected)
        self._preset_param_panel.preset_saved.connect(self._on_param_panel_saved)
        self._preset_param_panel.configuration_changed.connect(self._on_configuration_changed)
        self._preset_browser.before_delete = lambda pid: (
            self._preset_param_panel.load_preset(None)
            if pid == self._preset_param_panel.current_preset_id() else True
        )

        self._preview_panel = PreviewPanel()
        self._preview_panel.set_connection(self._conn)
        self._preview_panel.exit_requested.connect(lambda: self._show_workspace(0))
        self._preview_panel.clip_requested.connect(self._on_export_clip)
        from src.ui.workspace import build_workspaces
        workspaces = build_workspaces(self)

        central = QWidget()
        central_layout = QVBoxLayout(central)
        central_layout.setContentsMargins(0, 0, 0, 0)
        central_layout.setSpacing(0)
        action_bar = QWidget()
        action_bar.setObjectName("workspaceActionBar")
        action_layout = QHBoxLayout(action_bar)
        action_layout.setContentsMargins(16, 8, 16, 8)
        self._selection_label = ElidedLabel("未选择媒体")
        action_layout.addWidget(self._selection_label, 2)
        action_layout.addWidget(self._output_bar, 5)
        self._process_btn = QPushButton("检查并入队")
        self._process_btn.setIcon(standard_icon(QStyle.StandardPixmap.SP_MediaPlay, "#ffffff"))
        self._process_btn.setProperty("role", "primary")
        self._process_btn.setToolTip("使用当前配置处理所选媒体，不必先保存预设")
        self._process_btn.setEnabled(False)
        self._process_btn.clicked.connect(self._on_process)
        action_layout.addWidget(self._process_btn)
        central_layout.addWidget(workspaces, 1)
        central_layout.addWidget(action_bar)
        self.setCentralWidget(central)

        # 3. 状态栏
        self._status_bar = QStatusBar()
        self.setStatusBar(self._status_bar)
        self._tool_label = QLabel("检测工具中…")
        self._status_bar.addPermanentWidget(self._tool_label)

        # 4. 任务调度器（依赖状态栏）
        self._dispatcher = JobDispatcher(
            window=self,
            conn=self._conn,
            job_queue=self._job_queue,
            job_panel=self._job_panel,
            status_bar=self._status_bar,
        )
        self._job_panel.set_cancel_callback(self._dispatcher.cancel_job)
        self._job_panel.set_start_callback(self._dispatcher.start_pending)
        self._job_panel.set_delete_callback(self._dispatcher.delete_job)
        self._job_panel.set_retry_callback(self._dispatcher.retry_job)
        self._job_panel.set_retry_failed_callback(self._dispatcher.retry_failed)
        self._job_panel.set_bulk_callbacks(
            start_all=self._dispatcher.start_all_pending,
            pause_toggled=self._dispatcher.set_paused,
            cancel_all=self._dispatcher.cancel_all,
            delete_all=self._dispatcher.delete_all,
            clear_finished=self._dispatcher.clear_finished,
        )

    def _build_menubar(self) -> None:
        """精简菜单 — 只保留面板里没有的入口（扫描/添加/设置/关于）。

        预设管理、队列操作、匹配剧集名等都在对应面板里有专门控件，
        不在菜单重复出现。
        """
        mb = self.menuBar()
        mb.setNativeMenuBar(False)

        # 文件
        m_file = mb.addMenu("文件(&F)")
        a = QAction("扫描目录…", self)
        a.setShortcut("Ctrl+O")
        a.triggered.connect(self._on_scan)
        m_file.addAction(a)
        a = QAction("添加文件…", self)
        a.triggered.connect(self._on_add_files)
        m_file.addAction(a)
        m_file.addSeparator()
        a = QAction("退出", self)
        a.setShortcut("Ctrl+Q")
        a.triggered.connect(self.close)
        m_file.addAction(a)

        # 编辑
        m_edit = mb.addMenu("编辑(&E)")
        a = QAction("设置…", self)
        a.triggered.connect(self._on_settings)
        m_edit.addAction(a)

        # 内部仍然保留 _match_action / _process_action 用于其他代码（快捷键 / 状态同步），
        # 但不再挂菜单。
        self._match_action = QAction("匹配剧集名", self)
        self._match_action.triggered.connect(self._on_match_episodes)
        self._match_action.setEnabled(False)
        self._process_action = QAction("处理选中文件", self)
        self._process_action.setShortcut("Ctrl+Return")
        self._process_action.triggered.connect(self._on_process)
        self._process_action.setEnabled(False)
        self.addAction(self._process_action)  # 让 Ctrl+Return 仍然有效

        # 帮助
        m_help = mb.addMenu("帮助(&H)")
        m_help.addAction("重新检测工具", lambda: self._start_tool_detection(force=True))
        m_help.addAction("导出脱敏诊断…", self._on_export_diagnostics)
        m_help.addSeparator()
        a = QAction("关于…", self)
        a.triggered.connect(lambda: QMessageBox.about(
            self, "关于",
            "Film — 影视处理工作台\n"
            "本地媒体批处理工具（FFmpeg / VapourSynth / mkvmerge）"
        ))
        m_help.addAction(a)

    def _select_preset(self, preset_id: int) -> None:
        """由 PresetBrowser 的双击 / 应用按钮触发。"""
        self._preset_browser.set_current_preset(preset_id)
        row = self._conn.execute(
            "SELECT name FROM presets WHERE id=?", (preset_id,)
        ).fetchone()
        if row:
            self._status_bar.showMessage(f"已选预设：{row['name']}", 4000)

    def _on_preset_selected(self, preset_id) -> None:
        """Load parameters without changing the user's selected workspace view."""
        try:
            loaded = self._preset_param_panel.load_preset(preset_id)
            with QSignalBlocker(self._preset_browser):
                self._preset_browser.set_current_preset(self._preset_param_panel.current_preset_id())
            if not loaded:
                return
            self._on_configuration_changed()
            if preset_id is None:
                self._preview_panel.clear()
        except Exception:
            import traceback
            traceback.print_exc()
            QMessageBox.critical(
                self, "预设选中处理失败",
                f"内部错误：\n{traceback.format_exc()}"
            )

    def _on_manual_apply_series(self, new_series: str) -> None:
        """用户在媒体列表顶部输入并点击「应用为剧名」。"""
        self._apply_manual_name(new_series, kind="series")

    def _on_manual_apply_episode(self, new_ep_name: str) -> None:
        """用户在媒体列表顶部输入并点击「应用为集名」。"""
        self._apply_manual_name(new_ep_name, kind="episode")

    def _apply_manual_name(self, text: str, *, kind: str) -> None:
        """把 text 作为剧名（kind="series"）或集名（kind="episode"）应用到当前选中文件。

        解析逻辑：
        - 先尝试解析当前 title（如果已经过 build_title）
        - 否则从文件名解析
        - 都解析不到 SxxExx 时：
            - kind=series → 把 title 整体设为 text
            - kind=episode → 跳过该文件（没有集结构，集名无意义）
        """
        ids = self._selected_media_ids or (
            [self._current_media_id] if self._current_media_id else []
        )
        if not ids:
            self._status_bar.showMessage("请先在列表中选中至少一个文件。", 4000)
            return

        from src.services.episode_matcher import parse_episode_info, build_title
        from src.core.database import update_media_title

        updated = 0
        skipped = 0
        with transaction(self._conn):
            for mid in ids:
                row = self._conn.execute(
                    "SELECT path, title FROM media_files WHERE id=?", (mid,)
                ).fetchone()
                if not row:
                    continue

                cur_title = (row["title"] or "").strip()
                # 先用现有 title 解析，没有就退到文件名
                info = parse_episode_info(cur_title) if cur_title else None
                if not info:
                    info = parse_episode_info(row["path"])

                if not info:
                    if kind == "series":
                        update_media_title(self._conn, mid, text)
                        updated += 1
                    else:
                        skipped += 1
                    continue

                new_info = dict(info)
                ep_name = info.get("embedded_title") or None
                if kind == "series":
                    new_info["series"] = text
                    new_title = build_title(new_info, ep_name)
                else:
                    new_title = build_title(new_info, text)
                update_media_title(self._conn, mid, new_title)
                updated += 1

        kind_label = "剧名" if kind == "series" else "集名"
        msg = f"已把「{text}」作为{kind_label}应用到 {updated} 个文件"
        if skipped:
            msg += f"，跳过 {skipped} 个（无 SxxExx 集结构）"
        self._status_bar.showMessage(msg + "。", 6000)
        self._reload_media_view()
        if self._current_media_id and self._current_media_id in ids:
            self._stream_panel.show_media(self._current_media_id)
        self._update_match_button_label()
        self._refresh_output_preview()

    def _show_workspace(self, index: int) -> None:
        self._view_tabs.setCurrentIndex(index)

    def _refresh_preview_if_active(self) -> None:
        """Refresh the target without rebuilding or overwriting the draft."""
        try:
            config = self._preset_param_panel.current_configuration()
        except ValueError as exc:
            self._preview_panel.clear(str(exc))
            return
        self._preview_panel.set_target(
            media_id=self._current_media_id, operation=config.operation,
            params=config.parameters(), preset_name=self._preset_param_panel.configuration_name(),
        )

    def _on_configuration_changed(self) -> None:
        if self._shutdown_started:
            return
        with QSignalBlocker(self._preset_browser):
            self._preset_browser.set_current_preset(self._preset_param_panel.current_preset_id())
        self._refresh_preview_if_active()
        self._refresh_output_preview()
        self._set_process_enabled(bool(self._selected_media_ids or self._current_media_id))

    def _on_param_panel_saved(self, name: str) -> None:
        """PresetParamPanel 内点"保存"成功后回调。"""
        with QSignalBlocker(self._preset_browser):
            self._preset_browser.refresh()
            self._preset_browser.set_current_preset(self._preset_param_panel.current_preset_id())
        self._status_bar.showMessage(f"预设「{name}」已保存。", 4000)

    def _on_preset_manage_request(self, preset_id, mode: str) -> None:
        """PresetBrowser 的「+」/「✎」按钮点击 — 改为驱动嵌入面板。

        - new：在右侧面板显示空白模板（用户改完点保存即可新建）
        - edit：选中该预设，触发 preset_selected → 嵌入面板加载参数
        """
        if mode == "new":
            self._preset_param_panel.set_media_id(
                getattr(self, "_current_media_id", None))
            if not self._preset_param_panel.load_preset(None, new=True):
                return
            with QSignalBlocker(self._preset_browser):
                self._preset_browser.set_current_preset(None)
            return

        if mode == "edit" and preset_id is not None:
            # 改为选中该预设；preset_selected 信号会触发嵌入面板加载
            self._preset_browser.set_current_preset(preset_id)

    def _wrap_panel(self, title: str, content: QWidget) -> QWidget:
        """给一个内容控件套上 AME 风的标题栏。"""
        container = QWidget()
        container.setObjectName("panelWrap")
        layout = QVBoxLayout(container)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        header = QWidget()
        header.setObjectName("panelHeader")
        header.setFixedHeight(30)
        hl = QHBoxLayout(header)
        hl.setContentsMargins(10, 0, 10, 0)
        hl.setSpacing(8)

        title_lbl = QLabel(title)
        title_lbl.setProperty("role", "panelTitle")
        hl.addWidget(title_lbl, 0, Qt.AlignmentFlag.AlignVCenter)

        hl.addStretch()
        layout.addWidget(header)
        layout.addWidget(content, stretch=1)
        return container

    def _build_output_subbar(self) -> QWidget:
        """Persistent output sample, with explicit root selection/reset actions."""
        bar = QWidget()
        bar.setObjectName("outputSubBar")
        outer = QVBoxLayout(bar)
        outer.setContentsMargins(10, 4, 10, 4)
        outer.setSpacing(2)

        # 行 1：输出目录预览 + 自定义按钮
        row1 = QHBoxLayout()
        row1.setSpacing(6)
        lbl1_key = QLabel("输出目录:")
        lbl1_key.setProperty("role", "key")
        row1.addWidget(lbl1_key, 0, Qt.AlignmentFlag.AlignVCenter)

        self._output_folder_label = ElidedLabel("未选择输出")
        self._output_folder_label.setProperty("role", "value")
        self._output_folder_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        row1.addWidget(self._output_folder_label, 1, Qt.AlignmentFlag.AlignVCenter)

        self._output_root_btn = QToolButton()
        self._output_root_btn.setIcon(standard_icon(QStyle.StandardPixmap.SP_DirOpenIcon))
        self._output_root_btn.setToolTip("输出根目录")
        self._output_root_btn.setAccessibleName("输出根目录")
        self._output_root_btn.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        output_menu = QMenu(self._output_root_btn)
        output_menu.addAction("选择根目录…", self._on_pick_output_root)
        output_menu.addAction("恢复与来源同级", self._reset_output_root)
        self._output_root_btn.setMenu(output_menu)
        row1.addWidget(self._output_root_btn, 0, Qt.AlignmentFlag.AlignVCenter)

        outer.addLayout(row1)

        # 行 2：输出文件名预览
        row2 = QHBoxLayout()
        row2.setSpacing(6)
        lbl2_key = QLabel("输出文件:")
        lbl2_key.setProperty("role", "key")
        row2.addWidget(lbl2_key, 0, Qt.AlignmentFlag.AlignVCenter)

        self._output_file_label = ElidedLabel("—")
        self._output_file_label.setProperty("role", "value")
        self._output_file_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        row2.addWidget(self._output_file_label, 1, Qt.AlignmentFlag.AlignVCenter)
        outer.addLayout(row2)

        return bar

    def _on_pick_output_root(self) -> None:
        """Cancelling a directory picker never changes output routing."""
        current = (get_setting(self._conn, "output_dir") or "").strip()
        from PyQt6.QtWidgets import QFileDialog
        d = QFileDialog.getExistingDirectory(
            self,
            "选择输出根目录",
            current,
        )
        if d:
            with transaction(self._conn):
                set_setting(self._conn, "output_dir", d)
            self._status_bar.showMessage(
                f"输出根目录已设为：{d}", 6000)
        self._refresh_output_preview()

    def _reset_output_root(self) -> None:
        with transaction(self._conn):
            set_setting(self._conn, "output_dir", "")
        self._refresh_output_preview()

    def _refresh_output_preview(self) -> None:
        """根据当前选中文件 + 选中预设刷新输出目录/文件名两行预览。"""
        ids = self._selected_media_ids or ([self._current_media_id] if self._current_media_id else [])
        self._selection_label.setText(self._media_list.selection_summary(ids))
        try:
            config = self._preset_param_panel.current_configuration()
        except ValueError:
            self._output_folder_label.setText("配置未就绪")
            self._output_file_label.setText("—")
            return

        media_row = None
        if config.operation == "remux_bluray":
            from src.services.bluray_source import source_media_record
            try:
                media_row = source_media_record(config.parameters())
            except (OSError, ValueError) as exc:
                self._selection_label.setText("蓝光来源未就绪")
                self._output_folder_label.setText(str(exc))
                self._output_file_label.setText("—")
                return
            self._selection_label.setText("蓝光来源 · " + (media_row["title"] or ""))
        elif ids:
            media_row = self._conn.execute(
                f"SELECT * FROM media_files WHERE id IN ({','.join('?' for _ in ids)}) ORDER BY path LIMIT 1", ids
            ).fetchone()
        if media_row is None:
            self._output_folder_label.setText("未选择媒体")
            self._output_file_label.setText("—")
            return

        folder_name, file_name = self._dispatcher.preview_output(
            media_row, config.operation, config.parameters()
        )
        self._output_folder_label.setText(folder_name or "—")
        self._output_file_label.setText(file_name or "—")

    # ── job queue wiring ───────────────────────────────────────────────────

    def _wire_job_queue(self) -> None:
        self._job_queue.paused_changed.connect(self._job_panel.set_paused)
        self._job_queue.job_started.connect(self._job_panel.on_started)
        self._job_queue.progress_updated.connect(self._job_panel.on_progress)
        self._job_queue.job_finished.connect(self._job_panel.on_finished)
        self._job_queue.job_finished.connect(self._on_job_finished)
        self._job_queue.job_failed.connect(self._job_panel.on_failed)
        self._job_queue.job_failed.connect(self._on_job_failed)
        self._job_queue.job_cancelled.connect(self._job_panel.on_cancelled)

        workers = get_setting(self._conn, "max_workers") or "2"
        self._job_queue.set_max_workers(int(workers) if workers.isdigit() else 2)

    # ── tool detection ─────────────────────────────────────────────────────

    def _start_tool_detection(self, *, force=False) -> None:
        if self._detect_worker is not None and self._detect_worker.isRunning():
            self._status_bar.showMessage("工具检测正在进行。", 3000)
            return
        ffmpeg = get_setting(self._conn, "ffmpeg_path") or ""
        mkvmerge = get_setting(self._conn, "mkvmerge_path") or ""
        mkvpropedit = get_setting(self._conn, "mkvpropedit_path") or ""
        vspipe = get_setting(self._conn, "vspipe_path") or ""
        if os.environ.get("FILM_UI_TEST_MODE") == "1":
            self._tool_status = ToolStatus(
                ffmpeg=ffmpeg,
                mkvmerge=mkvmerge,
                mkvpropedit=mkvpropedit,
                ffmpeg_ok=bool(ffmpeg),
                mkvmerge_ok=bool(mkvmerge),
                mkvpropedit_ok=bool(mkvpropedit),
                av1_nvenc_available=get_setting(self._conn, "av1_nvenc_available") == "1",
                av1_nvenc_tested=True,
                nlmeans_opencl_ok=get_setting(self._conn, "nlmeans_opencl_ok") == "1",
                nlmeans_opencl_tested=True,
                vspipe_path=vspipe,
                vspipe_ok=get_setting(self._conn, "vspipe_ok") == "1",
                vs_source_filter=get_setting(self._conn, "vs_source_filter") or "",
                vs_bm3d_ok=get_setting(self._conn, "vs_bm3d_ok") == "1",
                vs_bm3dcuda_ok=get_setting(self._conn, "vs_bm3dcuda_ok") == "1",
                vs_knlm_ok=get_setting(self._conn, "vs_knlm_ok") == "1",
                vs_mv_ok=get_setting(self._conn, "vs_mv_ok") == "1",
            )
            self._tool_label.setText(status_label(self._tool_status))
            self._status_bar.showMessage("UI 测试模式：已跳过外部工具探测。", 3000)
            return
        self._detect_worker = _ToolDetectWorker(ffmpeg, mkvmerge, mkvpropedit, vspipe,
                                               cache_json=get_setting(self._conn, "capability_cache") or "", force=force)
        worker = self._detect_worker
        worker.done.connect(lambda status: self._on_tools_detected(status, worker.cache_json)
                            if worker is self._detect_worker else None)
        self._detect_worker.start()

    def _on_tools_detected(self, status: ToolStatus, cache_json="") -> None:
        self._tool_status = status
        self._tool_label.setText(status_label(status))
        with transaction(self._conn):
            if cache_json:
                set_setting(self._conn, "capability_cache", cache_json)
            if status.ffmpeg:
                set_setting(self._conn, "ffmpeg_path", status.ffmpeg)
            if status.mkvmerge:
                set_setting(self._conn, "mkvmerge_path", status.mkvmerge)
            if status.mkvpropedit:
                set_setting(self._conn, "mkvpropedit_path", status.mkvpropedit)
            if status.av1_nvenc_tested:
                set_setting(self._conn, "av1_nvenc_available",
                            "1" if status.av1_nvenc_available else "0")
            if status.nlmeans_opencl_tested:
                set_setting(self._conn, "nlmeans_opencl_ok",
                            "1" if status.nlmeans_opencl_ok else "0")
            if status.vspipe_path:
                set_setting(self._conn, "vspipe_path", status.vspipe_path)
            set_setting(self._conn, "vspipe_ok",       "1" if status.vspipe_ok else "0")
            set_setting(self._conn, "vs_source_filter", status.vs_source_filter)
            set_setting(self._conn, "vs_bm3d_ok",     "1" if status.vs_bm3d_ok     else "0")
            set_setting(self._conn, "vs_bm3dcuda_ok", "1" if status.vs_bm3dcuda_ok else "0")
            set_setting(self._conn, "vs_knlm_ok",  "1" if status.vs_knlm_ok  else "0")
            set_setting(self._conn, "vs_mv_ok",    "1" if status.vs_mv_ok    else "0")
        if status.errors:
            self._status_bar.showMessage("工具警告：" + "；".join(status.errors), 8000)

    # ── actions ────────────────────────────────────────────────────────────

    def _on_export_diagnostics(self) -> None:
        from src.services.diagnostics import export_diagnostics
        path, _ = QFileDialog.getSaveFileName(self, "导出脱敏诊断", "Film-diagnostics.json", "JSON (*.json)")
        if not path:
            return
        if not path.lower().endswith(".json"):
            path += ".json"
        try:
            export_diagnostics(self._conn, path, self._tool_status)
            self._status_bar.showMessage("脱敏诊断已导出。", 5000)
        except OSError as exc:
            QMessageBox.warning(self, "诊断导出失败", str(exc))

    def _on_scan(self) -> None:
        directory = QFileDialog.getExistingDirectory(self, "选择要扫描的目录")
        if directory:
            self._run_scan(directory)

    def _on_add_files(self) -> None:
        paths, _ = QFileDialog.getOpenFileNames(
            self, "添加媒体文件", "",
            "媒体文件 (*.mkv *.mp4 *.m4v *.m2ts *.ts *.mov *.avi *.wmv *.flac);;所有文件 (*)"
        )
        if not paths:
            return
        self._run_scan(paths)

    def _on_process(self) -> None:
        """Capture the current draft once; each submitted file gets its own copy."""
        ids = self._selected_media_ids or (
            [self._current_media_id] if self._current_media_id else []
        )
        try:
            config = self._preset_param_panel.current_configuration()
        except ValueError as exc:
            QMessageBox.warning(self, "当前配置无效", str(exc))
            return
        if not ids and config.operation != "remux_bluray":
            return
        self._dispatcher.dispatch_batch(ids, config.operation, config.parameters())

    def _on_export_clip(self, start: float, duration: int) -> None:
        if not self._current_media_id:
            return
        try:
            config = self._preset_param_panel.current_configuration()
            if config.operation in {"set_default_tracks", "remux_bluray"}:
                raise ValueError("当前操作不支持短片段导出")
            params = config.parameters()
            params.update(preview_start=start, preview_duration=duration, preview_seek_mode="accurate")
            self._dispatcher.dispatch_batch([self._current_media_id], config.operation, params)
        except ValueError as exc:
            QMessageBox.warning(self, "片段导出失败", str(exc))

    def _on_manage_preset(self) -> None:
        """打开预设编辑器；选中预设时进入编辑模式，否则新建。"""
        ids = self._selected_media_ids or (
            [self._current_media_id] if self._current_media_id else []
        )
        if not ids:
            any_row = self._conn.execute(
                "SELECT id FROM media_files ORDER BY id LIMIT 1"
            ).fetchone()
            if any_row is None:
                QMessageBox.information(
                    self, "管理预设",
                    "请先添加至少一个媒体文件到库中，再编辑预设（用于预览渲染）。"
                )
                return
            sample_id = any_row["id"]
        else:
            sample_id = ids[0]
        self._presets.open_editor(sample_id, self._presets.current_preset_name())

    def _on_match_episodes(self) -> None:
        """按钮 toggle 入口：选中文件全已匹配时执行还原，否则发起匹配。"""
        ids = self._selected_media_ids or (
            [self._current_media_id] if self._current_media_id else []
        )
        if not ids:
            return

        from src.core.database import count_matched
        matched_count = count_matched(self._conn, ids)
        if matched_count == len(ids) and matched_count > 0:
            self._revert_episode_match(ids)
        else:
            self._start_episode_match(ids)

    def _start_episode_match(self, ids: list[int]) -> None:
        api_key = get_setting(self._conn, "tmdb_api_key") or ""
        if not api_key:
            QMessageBox.warning(
                self, "匹配剧集名",
                "请先在「设置」中填写 TMDB API Key。\n"
                "可在 themoviedb.org/settings/api 免费申请。"
            )
            return
        if self._match_worker and self._match_worker.isRunning():
            QMessageBox.information(self, "匹配剧集名", "已有匹配任务正在进行，请稍候。")
            return

        language = get_setting(self._conn, "tmdb_language") or "zh-CN"
        self._match_action.setEnabled(False)
        self._status_bar.showMessage(f"正在匹配 {len(ids)} 个文件的剧集名…")

        self._match_worker = _EpisodeMatchWorker(
            media_ids=ids,
            conn_path=str(DB_PATH),
            api_key=api_key,
            language=language,
            show_ids=self._tmdb_show_cache,
            show_zh_names=self._tmdb_zh_cache,
        )
        self._match_worker.result.connect(self._on_match_result)
        self._match_worker.error.connect(self._on_match_error)
        self._match_worker.cancelled.connect(self._on_match_cancelled)
        self._match_worker.start()

    def _revert_episode_match(self, ids: list[int]) -> None:
        """把选中文件的 title 还原到匹配前的备份。"""
        from src.core.database import revert_media_title
        reverted = 0
        with transaction(self._conn):
            for mid in ids:
                if revert_media_title(self._conn, mid):
                    reverted += 1
        if reverted == 0:
            self._status_bar.showMessage("所选文件均未匹配过，无需还原。", 4000)
            return
        self._status_bar.showMessage(f"已还原 {reverted} 个剧集名。", 5000)
        self._reload_media_view()
        if self._current_media_id in ids:
            self._stream_panel.show_media(self._current_media_id)
        self._update_match_button_label()

    def _on_match_result(self, titles: dict) -> None:
        self._match_action.setEnabled(True)
        if not titles:
            self._status_bar.showMessage("未找到匹配的剧集信息。", 5000)
            return
        from src.core.database import update_media_title
        with transaction(self._conn):
            for mid, title in titles.items():
                update_media_title(self._conn, mid, title)
        self._status_bar.showMessage(f"已更新 {len(titles)} 个剧集名。", 5000)
        # 只刷新中间栏；保留目录树和当前目录选择，避免跳回根目录
        self._reload_media_view()
        if self._current_media_id in titles:
            self._stream_panel.show_media(self._current_media_id)
        self._update_match_button_label()

    def _on_match_error(self, msg: str) -> None:
        self._match_action.setEnabled(True)
        self._status_bar.showMessage(f"匹配失败：{msg[:80]}", 8000)

    def _on_match_cancelled(self) -> None:
        self._match_action.setEnabled(True)
        self._status_bar.showMessage("剧集名匹配已取消。", 4000)

    def _update_match_button_label(self) -> None:
        """根据当前选中文件的匹配状态切换按钮文字（菜单 action + LibraryPanel 按钮）。"""
        ids = self._selected_media_ids or (
            [self._current_media_id] if self._current_media_id else []
        )
        if not ids:
            self._match_action.setText("匹配剧集名")
            tip = "通过 TMDB 自动匹配选中文件的剧集标题（需配置 API Key）"
            self._match_action.setToolTip(tip)
            self._library.set_match_button(enabled=False, text="匹配剧集名", tooltip=tip)
            return
        from src.core.database import count_matched
        matched = count_matched(self._conn, ids)
        if matched == len(ids):
            tip = "把所选文件的 title 还原到匹配前的原始名，并清空 TMDB 关联"
            self._match_action.setText("还原剧集名")
            self._match_action.setToolTip(tip)
            self._library.set_match_button(enabled=True, text="还原剧集名", tooltip=tip)
        else:
            tip = "通过 TMDB 自动匹配选中文件的剧集标题"
            self._match_action.setText("匹配剧集名")
            self._library.set_match_button(enabled=True, text="匹配剧集名", tooltip=tip)
            self._match_action.setToolTip(
                "通过 TMDB 自动匹配选中文件的剧集标题"
                + (f"（已匹配 {matched} / {len(ids)}，未匹配的将被处理）"
                   if matched else "")
            )

    def _on_settings(self) -> None:
        dlg = SettingsDialog(self._conn, self)
        if dlg.exec():
            workers = get_setting(self._conn, "max_workers") or "2"
            self._job_queue.set_max_workers(int(workers) if workers.isdigit() else 2)
            self._start_tool_detection()

    # ── job dispatch ───────────────────────────────────────────────────────
    # 任务分发、暂停、取消、删除等逻辑已迁移到 controllers/job_dispatcher.py。
    # 主窗口只通过 self._dispatcher 访问。

    # ── job completion ─────────────────────────────────────────────────────

    def _on_job_finished(self, job_id: int, output_path: str) -> None:
        self._status_bar.showMessage(
            format_job_finished_message(job_id, output_path), 6000
        )
        job_row = self._conn.execute(
            "SELECT params FROM processing_jobs WHERE id=?", (job_id,)
        ).fetchone()
        if job_row and output_path:
            try:
                params = json.loads(job_row["params"] or "{}")
                if params.get("preview_autoopen"):
                    os.startfile(output_path)
            except Exception:
                pass

    def _on_job_failed(self, job_id: int, msg: str) -> None:
        self._status_bar.showMessage(f"任务 #{job_id} 失败：{msg[:80]}", 8000)

    # ── selection routing ──────────────────────────────────────────────────

    def _set_process_enabled(self, enabled: bool) -> None:
        """同时切换菜单项与队列面板上的"处理"按钮启用状态。"""
        try:
            config = self._preset_param_panel.current_configuration()
            enabled = enabled or config.operation == "remux_bluray"
        except ValueError:
            enabled = False
        self._process_action.setEnabled(enabled)
        if hasattr(self, "_process_btn"):
            self._process_btn.setEnabled(enabled)

    def _on_library_file_selected(self, media_id: int) -> None:
        # Kept for back-compat; library tree no longer surfaces file nodes.
        self._current_media_id = media_id
        self._set_process_enabled(True)
        self._media_list.show_single(media_id)
        self._stream_panel.show_media(media_id)

    def _on_library_directory_selected(self, directory: str) -> None:
        """Show the contents of the chosen folder in the middle panel."""
        self._current_library_dir = directory
        self._media_list._table.clearSelection()
        self._media_list.load_by_directory(directory)
        self._selected_media_ids = []
        self._current_media_id = None
        self._preset_param_panel.set_media_id(None)
        self._push_selected_paths_to_param_panel()
        self._on_configuration_changed()
        self._set_process_enabled(False)
        self._match_action.setEnabled(False)
        self._stream_panel.clear("未选择媒体")

    def _on_media_selected(self, media_id: int) -> None:
        self._current_media_id = media_id
        self._set_process_enabled(True)
        self._match_action.setEnabled(True)
        self._stream_panel.show_media(media_id)
        self._update_match_button_label()
        self._preset_param_panel.set_media_id(media_id)
        self._push_selected_paths_to_param_panel()
        self._refresh_preview_if_active()
        self._refresh_output_preview()

    def _on_media_multi_selected(self, ids: list) -> None:
        self._selected_media_ids = ids
        self._set_process_enabled(bool(ids))
        self._match_action.setEnabled(bool(ids))
        self._current_media_id = ids[0] if ids else None
        self._preset_param_panel.set_media_id(self._current_media_id)
        if len(ids) != 1:
            self._stream_panel.clear(f"已选 {len(ids)} 个文件" if ids else "未选择媒体")
        self._update_match_button_label()
        self._push_selected_paths_to_param_panel()
        self._refresh_preview_if_active()
        self._refresh_output_preview()

    def _push_selected_paths_to_param_panel(self) -> None:
        """把所有当前选中媒体文件的 ids + paths 推到 PresetParamPanel：
        - paths 用于字幕匹配统计
        - ids 用于默认轨道语言下拉填充
        """
        ids = self._selected_media_ids or (
            [self._current_media_id] if self._current_media_id else []
        )
        if not ids:
            self._preset_param_panel.set_selected_media_paths([])
            self._preset_param_panel.set_selected_media_ids([])
            return
        rows = self._conn.execute(
            f"SELECT path FROM media_files WHERE id IN ({','.join(['?'] * len(ids))})",
            ids,
        ).fetchall()
        self._preset_param_panel.set_selected_media_paths([r["path"] for r in rows])
        self._preset_param_panel.set_selected_media_ids(ids)

    # ── scan ───────────────────────────────────────────────────────────────

    def _run_scan(self, source: str | list[str]) -> None:
        if self._scan_worker and self._scan_worker.isRunning():
            QMessageBox.information(self, "扫描中", "已有扫描任务在进行，请稍候。")
            return
        self._progress_dlg = QProgressDialog("扫描中…", "取消", 0, 0, self)
        self._progress_dlg.setWindowModality(Qt.WindowModality.WindowModal)
        self._progress_dlg.setMinimumDuration(500)
        self._scan_worker = _ScanWorker(source)
        self._progress_dlg.canceled.connect(self._scan_worker.requestInterruption)
        self._scan_worker.progress.connect(self._on_scan_progress)
        self._scan_worker.finished.connect(self._on_scan_finished)
        self._scan_worker.cancelled.connect(self._on_scan_cancelled)
        self._scan_worker.error.connect(self._on_scan_error)
        self._scan_worker.start()

    def _on_scan_progress(self, current: int, total: int, filename: str) -> None:
        if hasattr(self, "_progress_dlg"):
            self._progress_dlg.setMaximum(total)
            self._progress_dlg.setValue(current)
            self._progress_dlg.setLabelText(f"({current}/{total}) {filename}")

    def _on_scan_finished(self, count: int) -> None:
        if hasattr(self, "_progress_dlg"):
            self._progress_dlg.close()
        self._status_bar.showMessage(f"扫描完成，共 {count} 个文件。", 5000)
        self._refresh_all()

    def _on_scan_cancelled(self, count: int) -> None:
        if hasattr(self, "_progress_dlg"):
            self._progress_dlg.close()
        self._status_bar.showMessage(
            f"扫描已取消，已保留本次完成的 {count} 个文件。", 5000
        )
        if count:
            self._refresh_all()

    def _on_scan_error(self, msg: str) -> None:
        if hasattr(self, "_progress_dlg"):
            self._progress_dlg.close()
        QMessageBox.critical(self, "扫描失败", msg)

    # ── helpers ────────────────────────────────────────────────────────────

    def _refresh_all(self) -> None:
        self._library.refresh()
        if self._current_library_dir and not self._library.contains_directory(self._current_library_dir):
            self._current_library_dir = None
        self._reload_media_view()

    def _reload_media_view(self) -> None:
        """只刷新中间栏，保持左侧目录树和当前目录选择不变。

        匹配 / 撤销剧集名只会改 ``media_files.title``，不会动目录结构，所以
        没必要 ``_refresh_all()`` 把视图重置回根目录。
        """
        if self._current_library_dir:
            self._media_list.load_by_directory(self._current_library_dir)
        else:
            self._media_list.load_all()

    def _background_workers(self) -> tuple:
        return self._scan_worker, self._detect_worker, self._match_worker

    def _begin_shutdown(self) -> None:
        self.setEnabled(False)
        self._status_bar.showMessage("正在安全结束后台任务…")
        for worker in self._background_workers():
            request_worker_stop(worker)
        self._preview_panel.cancel_render()
        self._preset_param_panel.cancel_editor_preview()
        self._job_queue.begin_shutdown()
        self._poll_shutdown()

    def _shutdown_is_idle(self) -> bool:
        return (
            all(
                worker is None or not worker.isRunning()
                for worker in self._background_workers()
            )
            and not self._preview_panel.is_rendering()
            and not self._preset_param_panel.is_busy()
            and self._job_queue.is_idle()
        )

    def _poll_shutdown(self) -> None:
        if not self._shutdown_started or self._shutdown_complete:
            return
        if not self._shutdown_is_idle():
            QTimer.singleShot(100, self._poll_shutdown)
            return

        # Give queued completion signals one event-loop turn before closing DB.
        if not self._shutdown_drain_pending:
            self._shutdown_drain_pending = True
            QTimer.singleShot(0, self._poll_shutdown)
            return

        if not (
            self._preview_panel.shutdown(0)
            and self._preset_param_panel.shutdown(0)
            and self._job_queue.shutdown(0)
        ):
            self._shutdown_drain_pending = False
            QTimer.singleShot(100, self._poll_shutdown)
            return

        self._conn.close()
        self._shutdown_complete = True
        self.close()

    def closeEvent(self, event) -> None:
        if self._shutdown_complete:
            super().closeEvent(event)
            return

        event.ignore()
        if not self._shutdown_started:
            if not self._preset_param_panel.confirm_discard():
                return
            self._shutdown_started = True
            self._begin_shutdown()
