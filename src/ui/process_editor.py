"""Shared parameter editor behavior with explicit widget/dialog ownership."""
from __future__ import annotations

import json
import copy
import os
import subprocess
import sys
import tempfile
from pathlib import Path

import sqlite3
from PyQt6.QtCore import Qt, QTime, pyqtSignal
from PyQt6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QFormLayout,
    QLabel, QComboBox, QSpinBox,
    QCheckBox, QLineEdit, QPushButton, QFileDialog,
    QDialogButtonBox, QWidget, QListWidget, QListWidgetItem,
    QTimeEdit, QInputDialog, QMessageBox, QScrollArea,
    QSplitter, QStackedWidget, QFrame, QToolButton, QStyle,
)

from src.core.database import (
    get_setting, save_preset, get_presets, delete_preset, transaction,
)
# _process_dialog_style.py 已废弃：全局 theme.py 接管全部 QSS
# from ._process_dialog_style import DIALOG_STYLE   # noqa
from src.ui.form_rows import (
    DEFAULT_LABEL_W,
    DEFAULT_ROW_H,
    make_check_row,
    make_combo_row,
    make_slider_row,
)
from src.ui.process_param_collectors import (
    collect_denoise_params,
    collect_output_settings,
    collect_process_params,
)
from src.ui.process_param_applier import apply_process_params, _restore_language_choice
from src.ui.process_modes import (
    derive_operation,
    is_default_tracks_only,
    preset_params_error,
    process_configuration_error,
)
from src.ui.render_params import build_render_params_from_process_params
from src.ui.preview_options import PreviewOptions
from src.ui.preview_assets import PreviewAssets
from src.ui.parameter_pages import ParameterPages
from src.ui.style_roles import set_field_label, set_hint_label, set_status_label
from src.ui.thread_lifecycle import stop_worker
from src.ui.widgets import CollapsibleSection, _SyncView, NoWheelComboBox
from src.services.default_track_coverage import count_matching_media
from src.services.language_codes import LANG_DISPLAY_NAMES
from src.services.preset_loading import read_preset_params
from src.workers.frame_worker import FrameWorker as _FrameWorker

_NO_WINDOW = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0



class ProcessEditorMixin:

    _DENOISE_ALGO_PAGE = {
        "hqdn3d": 0, "nlmeans_opencl": 1,
        "bm3d_basic": 2, "bm3d_final": 2,   # shared FFmpeg BM3D page
        "vbm3d": 3, "knlm_cl": 4, "mvtools": 5, "bm3d": 6,
    }

    def __init__(self, conn: sqlite3.Connection, media_id: int | None = None,
                 parent=None, tool_status=None, preset_name: str = "",
                 embedded: bool = False) -> None:
        super().__init__(parent)
        self._conn        = conn
        initial_params = None
        if preset_name:
            row = conn.execute("SELECT operation, params FROM presets WHERE name=?", (preset_name,)).fetchone()
            if row is None:
                raise ValueError("Preset no longer exists")
            initial_params = read_preset_params(row["operation"], row["params"])
        self._media_id    = media_id
        self._tool_status = tool_status
        self._result_op   = ""
        self._result_params: dict = {}
        self._worker: _FrameWorker | None = None
        self._tmp_dir = tempfile.mkdtemp(prefix="film_proc_")
        self._assets = PreviewAssets(self._tmp_dir, self)
        self._assets.ready.connect(self._on_difference_ready)
        self._assets.error.connect(self._on_difference_error)
        self._render_seq = 0
        self._preview_cleanup_done = False
        self._last_proc: str = ""
        self._last_diff: str = ""
        self._initial_preset_name = preset_name
        self._embedded = embedded
        self._track_rules = []
        self._selected_playlist = None
        self._preset_extras = {"config_version": 2}

        self.set_media_id(media_id)
        self._av1_ok = get_setting(conn, "av1_nvenc_available") == "1"

        if not embedded:
            title_suffix = preset_name if preset_name else "新建预设"
            self.setWindowTitle(f"处理预设 — {title_suffix}")
            self.setMinimumSize(1100, 620)
        self._setup_ui()

        # If editing an existing preset, pre-fill params from it.
        if initial_params is not None:
            try:
                self._apply_params(initial_params)
            except Exception:
                self._prepare_to_close()
                self.deleteLater()
                raise

    def set_media_id(self, media_id: int | None) -> None:
        """Update source context without altering the current configuration."""
        if self._media_id != media_id:
            self.cancel_preview()
            if hasattr(self, "_diff_btn"):
                self._diff_btn.setEnabled(False)
                self._diff_btn.setChecked(False)
                self._last_proc = self._last_diff = ""
                self._orig_view.set_placeholder("尚无预览")
                self._proc_view.set_placeholder("渲染后画面将显示在此")
                self._refresh_btn.setEnabled(True)
        self._media_id = media_id
        self._media_row = self._conn.execute(
            "SELECT * FROM media_files WHERE id=?", (media_id,),
        ).fetchone()
        hdr = self._conn.execute(
            "SELECT hdr_format FROM media_streams WHERE media_id=? AND stream_type='video' "
            "AND hdr_format IS NOT NULL AND hdr_format != '' LIMIT 1", (media_id,),
        ).fetchone()
        self._hdr_format = hdr["hdr_format"] if hdr else None
        self._default_output_stem = Path(self._media_row["path"]).stem if self._media_row else ""
        if hasattr(self, "_out_stem_edit"):
            self._out_stem_edit.setPlaceholderText(self._default_output_stem or "留空 = 用匹配后的剧集名 / 源文件名")
        if hasattr(self, "_hdr_label"):
            self._refresh_hdr_banner()

    def _refresh_hdr_banner(self) -> None:
        target = "SDR (BT.709) 副本" if hasattr(self, "_hdr_mode") and self._hdr_mode.currentData() == "sdr" else "保留源动态范围"
        self._hdr_label.setText(f"来源：{self._hdr_format}  |  输出：{target}")
        self._hdr_label.setVisible(bool(self._hdr_format))

    # ── layout ─────────────────────────────────────────────────────────────

    # ── dark theme applied to the whole dialog ─────────────────────────────
    # 全局 theme.py 已统一接管 QSS，对话框不再覆盖样式。

    def _setup_ui(self) -> None:
        if self._embedded:
            # 嵌入模式：只创建参数面板 + 预设名 QLineEdit（不显示）+ 不创建预览面板和 footer
            self._preset_name_edit = QLineEdit(self)
            self._preset_name_edit.hide()
            self._preset_name_edit.setPlaceholderText("为该预设命名…")
            self._preset_name_edit.setText(self._initial_preset_name)
            self._params_widget = self._build_right_panel()
            root = QVBoxLayout(self)
            root.setContentsMargins(0, 0, 0, 0)
            root.addWidget(self._params_widget)
            return

        root = QVBoxLayout(self)
        root.setContentsMargins(6, 6, 6, 6)
        root.setSpacing(4)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.addWidget(self._build_preview_panel())
        self._params_widget = self._build_right_panel()
        splitter.addWidget(self._params_widget)
        splitter.setSizes([660, 420])
        splitter.setChildrenCollapsible(False)
        root.addWidget(splitter, stretch=1)

        sep = QFrame()
        sep.setObjectName("dialogSeparator")
        sep.setFrameShape(QFrame.Shape.HLine)
        root.addWidget(sep)

        # Custom save-preset footer: [预设名: ___] [取消] [保存预设]
        footer = QHBoxLayout()
        footer.setContentsMargins(10, 8, 10, 8)
        footer.setSpacing(8)
        footer.addWidget(QLabel("预设名"))
        self._preset_name_edit = QLineEdit()
        self._preset_name_edit.setPlaceholderText("为该预设命名…")
        self._preset_name_edit.setText(self._initial_preset_name)
        self._preset_name_edit.setMinimumWidth(240)
        footer.addWidget(self._preset_name_edit, stretch=1)

        cancel_btn = QPushButton("取消")
        cancel_btn.clicked.connect(self.reject)
        save_btn = QPushButton("保存预设")
        save_btn.setProperty("role", "primary")
        save_btn.setDefault(True)
        save_btn.clicked.connect(self._on_accept)
        footer.addWidget(cancel_btn)
        footer.addWidget(save_btn)
        root.addLayout(footer)

    # ── left preview panel ─────────────────────────────────────────────────

    def _build_preview_panel(self) -> QWidget:
        panel = QWidget()
        panel.setObjectName("previewPanel")
        lay = QVBoxLayout(panel)
        lay.setContentsMargins(0, 0, 3, 0)
        lay.setSpacing(3)
        self._preview_options = PreviewOptions(panel)
        lay.addWidget(self._preview_options)

        view_splitter = QSplitter(Qt.Orientation.Vertical, panel)

        def _view_with_bar(text: str) -> tuple[QWidget, _SyncView, QLabel]:
            w = QWidget()
            w.setObjectName("previewFramePane")
            wl = QVBoxLayout(w)
            wl.setContentsMargins(0, 0, 0, 0)
            wl.setSpacing(0)
            bar = QLabel(text, alignment=Qt.AlignmentFlag.AlignCenter)
            bar.setFixedHeight(20)
            bar.setProperty("role", "previewFrameBar")
            wl.addWidget(bar)
            view = _SyncView(w)    # parent = w → never a top-level window
            wl.addWidget(view, stretch=1)
            return w, view, bar

        orig_w, self._orig_view, _orig_bar    = _view_with_bar("渲 染 前")
        proc_w, self._proc_view, self._proc_bar = _view_with_bar("渲 染 后")
        self._orig_view.set_partner(self._proc_view)
        self._proc_view.set_partner(self._orig_view)
        self._orig_view.set_placeholder("尚无预览")
        self._proc_view.set_placeholder("尚无处理结果")
        for view in (self._orig_view, self._proc_view):
            view.setToolTip("滚轮缩放；拖拽平移；两侧视图同步")
        view_splitter.addWidget(orig_w)
        view_splitter.addWidget(proc_w)
        lay.addWidget(view_splitter, stretch=1)

        from src.ui.preview_controls import build_preview_controls
        lay.addWidget(build_preview_controls(self, self._on_refresh_preview, status_name="_preview_status"))
        return panel

    # ── right accordion panel ──────────────────────────────────────────────

    def _build_right_panel(self) -> QWidget:
        pages = ParameterPages()

        # 1. 输出设置 — 最顶部，始终展开
        self._sec_output = CollapsibleSection("输出设置", expanded=True, activatable=False)
        self._build_output_section(self._sec_output)

        # 2. HDR 警告（always visible if applicable）
        self._hdr_label = QLabel()
        self._hdr_label.setObjectName("hdrWarningBanner")
        self._hdr_label.setWordWrap(True)
        self._refresh_hdr_banner()
        pages.set_banner(self._hdr_label)

        # 3. Remux — activatable
        self._sec_remux = CollapsibleSection("音轨与保留内容 / Remux", expanded=False, activatable=True)
        self._build_remux_section(self._sec_remux)

        # 4. 编码器 — activatable
        self._sec_encoder = CollapsibleSection("编码器（转码）", expanded=False, activatable=True)
        self._build_encoder_section(self._sec_encoder)

        # 5. 降噪 — activatable
        self._sec_denoise = CollapsibleSection("降噪", expanded=False, activatable=True)
        self._build_denoise_section(self._sec_denoise)

        # 6. 降采样 — activatable
        self._sec_downsample = CollapsibleSection("降采样", expanded=False, activatable=True)
        self._build_downsample_section(self._sec_downsample)

        # 7. 字幕合并 — activatable
        self._sec_subtitle = CollapsibleSection("字幕合并", expanded=False, activatable=True)
        self._build_subtitle_section(self._sec_subtitle)

        # 8. 蓝光 Remux — activatable
        self._sec_bluray = CollapsibleSection("蓝光 Remux", expanded=False, activatable=True)
        self._build_bluray_section(self._sec_bluray)

        # 9. 默认轨道（按语言批量配，mkvpropedit 改元数据，不重编码）
        self._sec_default_tracks = CollapsibleSection(
            "默认轨道", expanded=False, activatable=True)
        self._build_default_tracks_section(self._sec_default_tracks)

        # 9. 参数预设 — load/delete only.  Saving is via the footer "保存预设" button.
        self._sec_preset = CollapsibleSection("参数预设", expanded=False, activatable=False)
        preset_row = QHBoxLayout()
        load_btn = QPushButton("加载预设…")
        load_btn.clicked.connect(self._on_load_preset)
        del_btn = QPushButton("删除预设…")
        del_btn.clicked.connect(self._on_delete_preset)
        preset_row.addWidget(load_btn)
        preset_row.addWidget(del_btn)
        preset_row.addStretch()
        self._sec_preset.add_layout(preset_row)
        pages.add_page("常用", [self._sec_output, self._sec_encoder, self._sec_downsample])
        pages.add_page("轨道", [self._sec_remux, self._sec_subtitle, self._sec_default_tracks])
        pages.add_page("高级", [self._sec_denoise, self._sec_bluray, self._sec_preset])
        self._sec_preset.setVisible(not self._embedded)

        self._wire_output_mode_state()

        return pages

    # ── output settings ────────────────────────────────────────────────────

    def _active_feature_tags(self) -> list[str]:
        """Return tag strings for all currently active sections."""
        tags: list[str] = []
        mapping = [
            ("_sec_remux",      "Remux"),
            ("_sec_encoder",    "转码"),
            ("_sec_denoise",    "降噪"),
            ("_sec_downsample", "降采样"),
            ("_sec_subtitle",   "字幕"),
            ("_sec_bluray",     "蓝光Remux"),
        ]
        for attr, label in mapping:
            sec = getattr(self, attr, None)
            if sec and sec.is_active():
                tags.append(label)
        return tags

    # 旧的 _compute_default_output_dir / _update_output_dir_default 已删除。
    # 现在输出目录由主界面顶部的「输出目录」栏统一指定（保存到 app_settings.output_dir），
    # 子目录与处理标签由 :class:`JobDispatcher._resolve_output_dir` 在 dispatch 时拼接。

    def _build_output_section(self, sec: CollapsibleSection) -> None:
        """文件名设置（输出目录已迁到主界面顶部统一管理）。"""
        file_page = QWidget()
        form = QFormLayout(file_page)
        form.setContentsMargins(0, 0, 0, 0)
        form.setSpacing(6)

        # 留空（默认） → 处理时自动用 media_files.title（匹配剧集名后的中文标题）；
        # 没匹配过才回退到源文件名。只有用户主动输入才会被保存到预设里。
        self._out_stem_edit = QLineEdit()
        placeholder = self._default_output_stem or "留空 = 用匹配后的剧集名 / 源文件名"
        self._out_stem_edit.setPlaceholderText(placeholder)
        self._out_stem_edit.setToolTip(
            "输出文件名（不含扩展名）。普通媒体优先使用媒体标题；\n"
            "没有标题时使用此名称，否则回退到源文件名。蓝光使用此名称或光盘名称。"
        )
        form.addRow("文件名:", self._out_stem_edit)

        self._hdr_mode = NoWheelComboBox()
        self._hdr_mode.addItem("保留源动态范围", "preserve")
        self._hdr_mode.addItem("SDR 副本 (BT.709)", "sdr")
        self._hdr_mode.setToolTip("SDR 转换需要启用编码；Dolby Vision 转 SDR 不受支持。")
        self._hdr_mode.currentIndexChanged.connect(self._refresh_hdr_banner)
        form.addRow("动态范围:", self._hdr_mode)


        in_place_page = QWidget()
        in_place_lay = QVBoxLayout(in_place_page)
        in_place_lay.setContentsMargins(0, 0, 0, 0)
        in_place_lay.setSpacing(6)
        title = QLabel("原地修改源文件，不创建输出文件。")
        title.setObjectName("inPlaceOutputTitle")
        title.setProperty("role", "inPlaceTitle")
        title.setWordWrap(True)
        in_place_lay.addWidget(title)
        detail = QLabel(
            "默认轨道任务使用 mkvpropedit 更新轨道默认 flag；"
            "输出目录和文件名设置不会用于此任务。"
        )
        set_hint_label(detail)
        detail.setWordWrap(True)
        in_place_lay.addWidget(detail)

        self._output_pages = (file_page, in_place_page)
        sec.add_widget(file_page)
        sec.add_widget(in_place_page)

    def _is_in_place_only_operation(self) -> bool:
        return is_default_tracks_only(self)

    def _refresh_output_mode_state(self) -> None:
        if not hasattr(self, "_output_pages"):
            return
        in_place = self._is_in_place_only_operation()
        for index, page in enumerate(self._output_pages):
            page.setVisible(index == int(in_place))
        self._out_stem_edit.setEnabled(not in_place)

    def _wire_output_mode_state(self) -> None:
        for attr in (
            "_sec_bluray", "_sec_remux", "_sec_encoder",
            "_sec_denoise", "_sec_downsample", "_sec_subtitle",
            "_sec_default_tracks",
        ):
            check = getattr(getattr(self, attr, None), "_check", None)
            if check is not None:
                check.toggled.connect(lambda _checked: self._refresh_output_mode_state())
        self._refresh_output_mode_state()

    # ── section content builders ───────────────────────────────────────────

    def _build_encoder_section(self, sec: CollapsibleSection) -> None:
        form_w = QWidget()
        form = QFormLayout(form_w)
        form.setContentsMargins(0, 0, 0, 0)
        form.setSpacing(6)

        self._codec_combo = NoWheelComboBox()
        self._codec_combo.addItem("H.265 NVENC", "hevc_nvenc")
        self._codec_combo.addItem("H.265 CPU (x265)", "libx265")
        if self._av1_ok:
            self._codec_combo.addItem("AV1 NVENC", "av1_nvenc")
        else:
            self._codec_combo.addItem("AV1 NVENC（GPU 不支持）", "av1_nvenc")
            self._codec_combo.model().item(self._codec_combo.count() - 1).setEnabled(False)
        self._codec_combo.currentIndexChanged.connect(self._update_cq_default)
        form.addRow("编码格式:", self._codec_combo)

        self._cq_spin = QSpinBox()
        self._cq_spin.setRange(0, 51)
        self._cq_spin.setValue(26)
        form.addRow("质量值 (CQ/CRF):", self._cq_spin)
        if get_setting(self._conn, "use_gpu") == "0":
            self._codec_combo.setCurrentIndex(self._codec_combo.findData("libx265"))
        self._update_cq_default()

        sec.add_widget(form_w)

    # ── slider + spinbox helper ───────────────────────────────────────────────

    # ── shared constants for all row helpers ─────────────────────────────────
    _ROW_H   = DEFAULT_ROW_H   # uniform row height across slider / check / combo rows
    _LABEL_W = DEFAULT_LABEL_W  # uniform label column width

    def _make_slider_row(self, label: str, lo: float, hi: float, default: float,
                         decimals: int = 0, tooltip: str = ""):
        """Return (row_widget, spinbox). Compact single-line slider+spinbox row."""
        return make_slider_row(
            label, lo, hi, default, decimals, tooltip,
            row_h=self._ROW_H, label_w=self._LABEL_W,
        )

    def _make_check_row(self, label: str, default: bool = True,
                        tooltip: str = "") -> tuple:
        """Return (row_widget, QCheckBox)."""
        return make_check_row(
            label, default, tooltip,
            row_h=self._ROW_H, label_w=self._LABEL_W,
        )

    def _make_combo_row(self, label: str, items: list[tuple[str, object]],
                        tooltip: str = ""):
        """Return (row_widget, combobox)."""
        return make_combo_row(
            label, items, tooltip,
            row_h=self._ROW_H, label_w=self._LABEL_W,
        )

    # ── unified denoising section ─────────────────────────────────────────────

    def _build_denoise_section(self, sec: CollapsibleSection) -> None:
        ts  = self._tool_status
        _gs = lambda k: get_setting(self._conn, k)
        def ok(ts_attr, db_key):
            return bool(getattr(ts, ts_attr, False)) if ts else (_gs(db_key) == "1")

        self._denoise_combo = NoWheelComboBox()
        for label, data in [
            ("hqdn3d（快速）",                "hqdn3d"),
            ("nlmeans OpenCL（GPU）",         "nlmeans_opencl"),
            ("BM3D 基础（FFmpeg CPU）",        "bm3d_basic"),
            ("BM3D 双程（FFmpeg CPU，精准）",  "bm3d_final"),
            ("V-BM3D CUDA（VapourSynth）",    "vbm3d"),
            ("KNLMeansCL（VapourSynth GPU）", "knlm_cl"),
            ("MVTools MDegrain（VS）",         "mvtools"),
            ("BM3D CPU（VapourSynth）",        "bm3d"),
        ]:
            self._denoise_combo.addItem(label, data)

        if not ok("nlmeans_opencl_ok", "nlmeans_opencl_ok"):
            idx = self._denoise_combo.findData("nlmeans_opencl")
            if idx >= 0:
                self._denoise_combo.model().item(idx).setEnabled(False)
                self._denoise_combo.model().item(idx).setToolTip("当前 FFmpeg 不支持 OpenCL")

        vspipe_ok = ok("vspipe_ok", "vspipe_ok")
        for algo, ts_attr, db_key, tip in [
            ("vbm3d",   "vs_bm3dcuda_ok", "vs_bm3dcuda_ok", "需要 bm3dcuda 插件（未检测到，渲染可能失败）"),
            ("knlm_cl", "vs_knlm_ok",     "vs_knlm_ok",     "需要 knlm 插件（未检测到，渲染可能失败）"),
            ("mvtools", "vs_mv_ok",        "vs_mv_ok",       "需要 MVTools 插件（未检测到，渲染可能失败）"),
            ("bm3d",    "vs_bm3d_ok",     "vs_bm3d_ok",     "需要 vs-bm3d 插件（未检测到，渲染可能失败）"),
        ]:
            if not vspipe_ok or not ok(ts_attr, db_key):
                idx = self._denoise_combo.findData(algo)
                if idx >= 0:
                    item = self._denoise_combo.model().item(idx)
                    item.setToolTip("需要安装 VapourSynth" if not vspipe_ok else tip)

        self._denoise_combo.setCurrentIndex(0)
        self._denoise_combo.currentIndexChanged.connect(self._on_denoise_algo_changed)
        # 包一层 "降噪算法:" 标签，方便用户识别
        algo_row = QWidget()
        algo_row.setFixedHeight(self._ROW_H)
        algo_hl = QHBoxLayout(algo_row)
        algo_hl.setContentsMargins(0, 0, 0, 0)
        algo_hl.setSpacing(6)
        algo_lbl = QLabel("降噪算法:")
        algo_lbl.setFixedWidth(70)
        algo_hl.addWidget(algo_lbl)
        algo_hl.addWidget(self._denoise_combo, 1)
        sec.add_widget(algo_row)

        self._denoise_stack = QStackedWidget()
        self._denoise_stack.setObjectName("denoiseParamStack")

        # Row metrics must match _make_slider_row / _make_check_row / _make_combo_row
        _ROW = self._ROW_H    # 28
        _GAP = 4              # spacing between rows
        _MT, _MB = 4, 2       # top / bottom margin of each page

        def _page(*rows):
            p = QWidget()
            pl = QVBoxLayout(p)
            pl.setContentsMargins(0, _MT, 0, _MB)
            pl.setSpacing(_GAP)
            for r in rows:
                pl.addWidget(r)
            # Pin the page to its exact content height so QStackedWidget
            # doesn't inflate smaller pages to the tallest page's size.
            p.setFixedHeight(_MT + _MB + len(rows) * _ROW + max(0, len(rows) - 1) * _GAP)
            return p

        def _update_stack_height(idx: int = -1) -> None:
            cw = self._denoise_stack.currentWidget()
            if cw is not None:
                self._denoise_stack.setFixedHeight(cw.minimumHeight())

        # Page 0: hqdn3d — 4 params
        wa, self._dn_ls = self._make_slider_row("空域亮度", 0.0, 20.0, 4.0, decimals=1,
            tooltip="单帧内亮度通道平滑强度。越大越模糊，建议从 3–5 开始")
        wb, self._dn_cs = self._make_slider_row("空域色度", 0.0, 20.0, 3.0, decimals=1,
            tooltip="单帧内色度通道平滑强度，通常略小于空域亮度值")
        wc, self._dn_lt = self._make_slider_row("时域亮度", 0.0, 20.0, 6.0, decimals=1,
            tooltip="跨帧亮度时域平滑，值越高画面越稳定，但快速运动区域可能出现拖影")
        wd, self._dn_ct = self._make_slider_row("时域色度", 0.0, 20.0, 4.5, decimals=1,
            tooltip="跨帧色度时域平滑，过高可能导致色彩滞后")
        self._denoise_stack.addWidget(_page(wa, wb, wc, wd))

        # OpenCL exposes one shared strength for luma and chroma.
        w1a, self._dn_opencl_s = self._make_slider_row("降噪强度 s", 1.0, 30.0, 1.0, decimals=1,
            tooltip="亮度与色度共用的降噪强度。建议从 1–2 调整")
        w1c, self._dn_opencl_p  = self._make_slider_row("亮度块大小 p", 1, 15, 7,
            tooltip="亮度比较块的边长，单位为像素，默认 7")
        w1d, self._dn_opencl_pc = self._make_slider_row("色度块大小 pc", 1, 15, 7,
            tooltip="色度比较块的边长，单位为像素，默认 7")
        w1e, self._dn_opencl_r  = self._make_slider_row("亮度搜索窗口 r", 1, 30, 15,
            tooltip="亮度候选块搜索窗口的边长，单位为像素，默认 15")
        w1f, self._dn_opencl_rc = self._make_slider_row("色度搜索窗口 rc", 1, 30, 15,
            tooltip="色度候选块搜索窗口的边长，单位为像素，默认 15")
        self._denoise_stack.addWidget(_page(w1a, w1c, w1d, w1e, w1f))

        # Page 2: bm3d_basic / bm3d_final — shared FFmpeg BM3D params
        # Both presets share the same three knobs; the only difference is the
        # pipeline (single-pass -vf vs dual-pass -filter_complex).
        w2x_a, self._dn_bm3d_ffmpeg_sigma = self._make_slider_row(
            "降噪强度 sigma", 1, 20, 3,
            tooltip="BM3D 噪点标准差，越大去噪越强，细节损失越多。建议从 2–5 开始。默认 3")
        w2x_b, self._dn_bm3d_ffmpeg_block = self._make_combo_row(
            "块大小 block",
            [("8（默认）", 8), ("16（精细·慢）", 16)],
            tooltip="BM3D 处理块的像素尺寸，16 能捕捉更大纹理但速度更慢。默认 8")
        w2x_c, self._dn_bm3d_ffmpeg_bstep = self._make_combo_row(
            "步长 bstep",
            [("8（快速）", 8), ("4（均衡）", 4), ("2（精细）", 2), ("1（最精细）", 1)],
            tooltip="搜索网格步长，越小块重叠越多、块状痕迹越少，速度越慢。默认 4")
        self._dn_bm3d_ffmpeg_bstep.setCurrentIndex(1)  # default bstep=4
        note_lbl = QLabel("FFmpeg BM3D 使用 8-bit；HDR 来源会在检查时阻止处理。")
        note_lbl.setWordWrap(True)
        set_status_label(note_lbl, "warning")
        note_lbl.setFixedHeight(32)
        bm3d_ffmpeg_page = QWidget()
        bm3d_ffmpeg_lay = QVBoxLayout(bm3d_ffmpeg_page)
        bm3d_ffmpeg_lay.setContentsMargins(0, _MT, 0, _MB)
        bm3d_ffmpeg_lay.setSpacing(_GAP)
        for w in (w2x_a, w2x_b, w2x_c, note_lbl):
            bm3d_ffmpeg_lay.addWidget(w)
        bm3d_ffmpeg_page.setFixedHeight(_MT + _MB + 3 * _ROW + 32 + 3 * _GAP)
        self._denoise_stack.addWidget(bm3d_ffmpeg_page)

        # Page 3: vbm3d — full bm3dcuda R2 parameters  (was page 2)
        w2a, self._dn_vbm3d_sigma = self._make_slider_row(
            "亮度 sigma", 1, 50, 5,
            tooltip="亮度/R 通道噪点标准差，越大去噪越强，细节损失越多。建议从 3–8 开始")
        w2b, self._dn_vbm3d_sigma_uv = self._make_slider_row(
            "色度 sigma", 0, 50, 0,
            tooltip="G/B 通道 sigma。0 = 与亮度 sigma 相同（RGB 模式下对应 G/B 平面）。默认 0")
        w2c, self._dn_vbm3d_radius = self._make_slider_row(
            "时域半径", 0, 6, 0,
            tooltip="参考前后 radius 帧做时域 BM3D。0 = 纯空域，≥1 显著增加显存和耗时。默认 0")
        w2d, self._dn_vbm3d_block_size = self._make_combo_row(
            "块步长 block_step",
            [("步长 8（快速）", 8), ("步长 4（均衡）", 4), ("步长 2（精细）", 2)],
            tooltip="处理块之间的步长，值越小块重叠越多，块状痕迹越少，但速度下降。默认 8",
        )
        self._dn_vbm3d_block_size.setCurrentIndex(1)
        w2e, self._dn_vbm3d_bm_range = self._make_slider_row(
            "匹配范围 bm_range", 1, 32, 9,
            tooltip="块匹配搜索半径（像素），越大能找到更相似的参考块，质量更高，速度更慢。默认 9")
        w2f, self._dn_vbm3d_ps_num = self._make_slider_row(
            "预测候选 ps_num", 1, 8, 2,
            tooltip="Final pass 预测搜索候选块数量，越多质量越高，速度越慢。默认 2")
        w2g, self._dn_vbm3d_ps_range = self._make_slider_row(
            "预测范围 ps_range", 1, 16, 4,
            tooltip="预测搜索半径，控制 ps_num 候选块的搜索窗口大小。默认 4")
        w2h, self._dn_vbm3d_chroma = self._make_check_row(
            "色度 CBM3D", True,
            tooltip="启用 CBM3D 联合色度降噪（chroma=True）。关闭则只处理亮度/R 平面。默认开启")
        w2i, self._dn_vbm3d_fast = self._make_check_row(
            "快速模式 fast", True,
            tooltip="fast=True 降低显存消耗并加快速度，质量略有折损。关闭以获取最高质量。默认开启")
        w2j, self._dn_vbm3d_device_id = self._make_slider_row(
            "GPU 编号", 0, 7, 0,
            tooltip="使用的 CUDA 设备编号，多 GPU 系统下可指定。默认 0")
        self._denoise_stack.addWidget(
            _page(w2a, w2b, w2c, w2d, w2e, w2f, w2g, w2h, w2i, w2j))

        # Page 4: knlm_cl — full params  (was page 3)
        w3a, self._dn_knlm_h = self._make_slider_row("滤波强度 h", 0.1, 10.0, 1.2, decimals=1,
            tooltip="降噪强度，越大越模糊。建议从 0.8–2.0 开始，过高会损失细节")
        w3b, self._dn_knlm_d = self._make_slider_row("时域半径 d", 0, 5, 2,
            tooltip="参考前后各 d 帧进行时域搜索。d=0 为纯空域降噪，越大去噪越强但更慢")
        w3c, self._dn_knlm_a = self._make_slider_row("空域搜索半径 a", 1, 8, 2,
            tooltip="空域搜索窗口半径，搜索窗口 = 2a+1 像素。越大匹配越精准，速度明显下降。默认 2")
        w3d, self._dn_knlm_s = self._make_slider_row("空域权重 s", 0, 10, 4,
            tooltip="空域像素相似度权重。越大越重视空域距离，越小越纯靠强度阈值。默认 4")
        w3e, self._dn_knlm_channels = self._make_combo_row(
            "处理通道",
            [("YUV（全部）", "YUV"), ("Y（仅亮度）", "Y"), ("UV（仅色度）", "UV")],
            tooltip="选择降噪作用的通道。YUV=全部，Y=仅亮度，UV=仅色度。默认 YUV")
        w3f, self._dn_knlm_wmode = self._make_combo_row(
            "权重模式 wmode",
            [("均值 mean (0)", 0), ("加权均值 (1)", 1),
             ("加权均值+ (2)", 2), ("曼哈顿距离 (3)", 3)],
            tooltip="0=均值，1=距离加权，2=距离加权增强，3=曼哈顿距离权重。默认 0")
        w3g, self._dn_knlm_wref = self._make_slider_row(
            "参考权重 wref", 0.0, 1.0, 1.0, decimals=2,
            tooltip="参考帧（当前帧）在加权中的权重比例 [0.0–1.0]。默认 1.0（与其他帧等权）")
        w3h, self._dn_knlm_device_id = self._make_slider_row(
            "GPU 编号", 0, 7, 0,
            tooltip="使用的 OpenCL 设备编号，多 GPU 系统下可指定。默认 0")
        self._denoise_stack.addWidget(_page(w3a, w3b, w3c, w3d, w3e, w3f, w3g, w3h))

        # Page 5: mvtools — full params  (was page 4)
        w4a, self._dn_mv_level = self._make_slider_row("MDegrain 级别", 1, 3, 2,
            tooltip="Degrain1/2/3，参考帧数 = 2×级别。级别越高去噪越强，但速度越慢")
        w4b, self._dn_mv_thsad = self._make_slider_row("亮度阈值 thSAD", 50, 2000, 400,
            tooltip="亮度运动向量 SAD 阈值，越小对运动估计越严格，减少鬼影但去噪效果降低。默认 400")
        w4ba, self._dn_mv_thsadc = self._make_slider_row("色度阈值 thSADC", 0, 2000, 0,
            tooltip="色度 SAD 阈值。0 = 与亮度 thSAD 相同（推荐），独立设置可分别控制色度去噪强度")
        w4c, self._dn_mv_blksize = self._make_combo_row(
            "块大小 blksize",
            [("4（精细·慢）", 4), ("8（默认·均衡）", 8),
             ("16（粗糙·快）", 16), ("32（最粗·最快）", 32)],
            tooltip="运动估计块大小，越小细节越精准但计算量激增。默认 8",
        )
        self._dn_mv_blksize.setCurrentIndex(1)
        w4d, self._dn_mv_pel = self._make_combo_row(
            "运动精度 pel",
            [("1 — 整像素（快）", 1), ("2 — 半像素（均衡）", 2), ("4 — 四分像素（慢）", 4)],
            tooltip="运动估计子像素精度，值越大精度越高，速度越慢。默认 2（半像素）",
        )
        self._dn_mv_pel.setCurrentIndex(1)
        w4e, self._dn_mv_overlap = self._make_slider_row("块重叠 overlap", 0, 16, 2,
            tooltip="运动向量块重叠像素数（需 ≤ blksize/2），越大过渡越平滑，计算量倍增。默认 2")
        w4f, self._dn_mv_search = self._make_combo_row(
            "搜索算法 search",
            [("Exhaustive — 穷举（最精准）", 3),
             ("UMH — 不均衡多六边形（速度+质量）", 5),
             ("HEX2 — 六边形（快速）", 4),
             ("Logarithmic — 对数（极速）", 2)],
            tooltip="运动搜索算法，Exhaustive 质量最高，Logarithmic 最快。默认 Exhaustive(3)",
        )
        w4g, self._dn_mv_thscd1 = self._make_slider_row("场景切换 thSCD1", 0, 1000, 400,
            tooltip="场景切换检测块 SAD 阈值，值越小越敏感。默认 400")
        w4h, self._dn_mv_thscd2 = self._make_slider_row("场景切换 thSCD2", 0, 255, 130,
            tooltip="场景切换检测比例阈值（百分比，0–255），默认 130（约 51%）")
        self._denoise_stack.addWidget(
            _page(w4a, w4b, w4ba, w4c, w4d, w4e, w4f, w4g, w4h))

        # Page 6: bm3d CPU (vs-bm3d) — Basic+Final 两遍  (was page 5)
        w5a, self._dn_bm3d_sigma_y = self._make_slider_row(
            "亮度 sigma", 1, 50, 10,
            tooltip="亮度/Y 通道噪点标准差，越大去噪越强，细节损失越多。建议从 5–15 开始")
        w5b, self._dn_bm3d_sigma_uv = self._make_slider_row(
            "色度 sigma", 0, 50, 0,
            tooltip="色度 U/V 通道 sigma。0 = 与亮度 sigma 相同。默认 0")
        w5c, self._dn_bm3d_profile = self._make_combo_row(
            "质量模式 profile",
            [("fast（极速）", "fast"), ("lc（低复杂度）", "lc"),
             ("np（正则化）", "np"), ("high（高质量）", "high")],
            tooltip="fast=最快，lc=低复杂度，np=正则化主分量，high=最高质量（最慢）。默认 fast")
        w5d, self._dn_bm3d_block_size = self._make_combo_row(
            "块大小 block_size",
            [("8×8（默认）", 8), ("16×16（精细·慢）", 16)],
            tooltip="BM3D 处理块大小，16 能捕捉更大纹理，但速度更慢。默认 8")
        w5e, self._dn_bm3d_block_step = self._make_combo_row(
            "滑动步长 block_step",
            [("8（快速）", 8), ("4（均衡）", 4), ("2（精细）", 2), ("1（最精细）", 1)],
            tooltip="搜索网格步长（像素），越小块重叠越多，块状痕迹越少，速度越慢。默认 4")
        self._dn_bm3d_block_step.setCurrentIndex(1)
        w5f, self._dn_bm3d_group_size = self._make_combo_row(
            "组大小 group_size",
            [("8（紧凑·快）", 8), ("16（默认）", 16), ("32（宽松·慢）", 32)],
            tooltip="每组相似块的数量，越大去噪越彻底，显存占用和耗时随之上升。默认 16")
        self._dn_bm3d_group_size.setCurrentIndex(1)
        w5g, self._dn_bm3d_bm_range = self._make_slider_row(
            "匹配范围 bm_range", 1, 32, 9,
            tooltip="块匹配搜索半径（像素），越大能找到更相似的参考块，质量更高，速度更慢。默认 9")
        self._denoise_stack.addWidget(
            _page(w5a, w5b, w5c, w5d, w5e, w5f, w5g))

        # Update stack height whenever the page changes, and set initial height
        self._denoise_stack.currentChanged.connect(_update_stack_height)
        _update_stack_height()

        sec.add_widget(self._denoise_stack)

    def _build_downsample_section(self, sec: CollapsibleSection) -> None:
        form_w = QWidget()
        form = QFormLayout(form_w)
        form.setContentsMargins(0, 0, 0, 0)
        form.setSpacing(6)

        self._ds_preset = NoWheelComboBox()
        for label, wv, hv in [
            ("1920×1080 (1080p)", 1920, 1080),
            ("1280×720  (720p)",  1280, 720),
            ("3840×2160 (4K)",    3840, 2160),
            ("2560×1440 (1440p)", 2560, 1440),
            ("自定义",            -1,   -1),
        ]:
            self._ds_preset.addItem(label, (wv, hv))
        self._ds_preset.currentIndexChanged.connect(self._on_ds_preset_changed)
        form.addRow("快捷预设:", self._ds_preset)

        w_row = QHBoxLayout()
        self._ds_w = QSpinBox(); self._ds_w.setRange(128, 7680); self._ds_w.setValue(1920)
        self._ds_w_auto = QCheckBox("自动")
        self._ds_w_auto.toggled.connect(self._on_ds_auto_changed)
        w_row.addWidget(self._ds_w); w_row.addWidget(self._ds_w_auto)
        form.addRow("宽度 (px):", w_row)

        h_row = QHBoxLayout()
        self._ds_h = QSpinBox(); self._ds_h.setRange(128, 4320); self._ds_h.setValue(1080)
        self._ds_h_auto = QCheckBox("自动")
        self._ds_h_auto.toggled.connect(self._on_ds_auto_changed)
        h_row.addWidget(self._ds_h); h_row.addWidget(self._ds_h_auto)
        form.addRow("高度 (px):", h_row)

        self._ds_use_gpu_scale = QCheckBox("GPU 缩放 (scale_cuda)")
        self._ds_use_gpu_scale.setChecked(True)
        form.addRow("", self._ds_use_gpu_scale)
        self._only_downscale = QCheckBox("仅缩小，不放大来源")
        form.addRow("", self._only_downscale)

        sec.add_widget(form_w)

    def _build_subtitle_section(self, sec: CollapsibleSection) -> None:
        self._sub_mode = NoWheelComboBox()
        self._sub_mode.addItem("硬编（烧录进画面，需重编码）", "hard")
        self._sub_mode.addItem("软字幕（轨道嵌入，无损）", "soft")
        mode_row = QWidget()
        mode_hl = QHBoxLayout(mode_row)
        mode_hl.setContentsMargins(0, 0, 0, 0)
        mode_hl.setSpacing(6)
        mode_lbl = QLabel("字幕模式:")
        mode_lbl.setFixedWidth(70)
        mode_hl.addWidget(mode_lbl)
        mode_hl.addWidget(self._sub_mode, 1)
        sec.add_widget(mode_row)

        # 匹配状态提示：根据外部传入的"当前选中文件 paths"统计能匹配到字幕的数量
        self._sub_match_status = QLabel("（字幕功能未激活）")
        set_status_label(self._sub_match_status)
        self._sub_match_status.setWordWrap(True)
        sec.add_widget(self._sub_match_status)
        self._sub_selected_paths: list[str] = []
        self._subtitle_overrides = {}
        self._embedded_subtitle_timing = {}
        self._sub_anchor_timing = None
        # section 激活状态变化时刷新
        if self._sec_subtitle._check is not None:
            self._sec_subtitle._check.toggled.connect(
                lambda _: self.update_subtitle_match_status(self._sub_selected_paths)
            )

        # 字幕文件夹（批量处理多集时按 SxxExx 自动匹配每个文件）
        folder_w = QWidget()
        folder_h = QHBoxLayout(folder_w)
        folder_h.setContentsMargins(0, 0, 0, 0)
        folder_h.setSpacing(4)
        folder_h.addWidget(QLabel("字幕文件夹:"))
        self._sub_folder_edit = QLineEdit()
        self._sub_folder_edit.setPlaceholderText(
            "可选 — 指定字幕文件夹，批量处理时按 SxxExx 给每个文件匹配字幕"
        )
        self._sub_folder_edit.textChanged.connect(
            lambda _: self.update_subtitle_match_status(self._sub_selected_paths)
        )
        self._sub_folder_edit.setToolTip(
            "选一个文件夹（推荐整季所在目录或一个集中存放字幕的文件夹）。\n"
            "处理时核对剧名与季集号。不确定的匹配需逐集确认。\n"
            "逐集选择优先；预览和输出使用同一份字幕。"
        )
        folder_h.addWidget(self._sub_folder_edit, 1)
        folder_browse = QPushButton("浏览…")
        folder_browse.setFixedWidth(56)
        folder_browse.clicked.connect(self._browse_subtitle_folder)
        folder_h.addWidget(folder_browse)
        sec.add_widget(folder_w)

        self._sub_list = QListWidget()
        self._sub_list.setMaximumHeight(100)
        self._sub_list.setToolTip(
            "通用字幕列表。已确认的逐集选择或字幕文件夹优先，预览与输出一致。"
        )
        sec.add_widget(self._sub_list)

        btn_w = QWidget()
        btn_row = QHBoxLayout(btn_w)
        btn_row.setContentsMargins(0, 0, 0, 0)
        btn_row.setSpacing(4)
        auto_btn = QPushButton("逐集确认…")
        auto_btn.setToolTip("核对每个媒体文件的字幕候选")
        auto_btn.clicked.connect(self._auto_match_subtitles)
        add_btn  = QPushButton("手动添加…")
        add_btn.clicked.connect(self._add_subtitle_files)
        rm_btn   = QPushButton("移除选中")
        rm_btn.clicked.connect(lambda: [
            self._sub_list.takeItem(self._sub_list.row(i))
            for i in self._sub_list.selectedItems()
        ])
        btn_row.addWidget(auto_btn); btn_row.addWidget(add_btn); btn_row.addWidget(rm_btn)
        text_btn = QToolButton()
        from src.ui.icons import standard_icon
        text_btn.setIcon(standard_icon(QStyle.StandardPixmap.SP_FileDialogContentsView))
        text_btn.setToolTip("字幕文本、字符编码与时间校准")
        text_btn.setAccessibleName("字幕文本")
        text_btn.setFixedSize(32, 30)
        text_btn.setEnabled(False)
        self._sub_list.currentItemChanged.connect(lambda current, _: text_btn.setEnabled(current is not None))
        text_btn.clicked.connect(self._edit_subtitle_text)
        self._sub_list.itemDoubleClicked.connect(lambda _: self._edit_subtitle_text())
        btn_row.addWidget(text_btn)
        sec.add_widget(btn_w)
        embedded_row = QWidget()
        embedded_layout = QHBoxLayout(embedded_row)
        embedded_layout.setContentsMargins(0, 0, 0, 0)
        self._embedded_status = QLabel("未设置内嵌字幕校准")
        self._embedded_status.setWordWrap(True)
        set_status_label(self._embedded_status)
        embedded_layout.addWidget(self._embedded_status, 1)
        embedded_button = QPushButton("内嵌文本…")
        embedded_button.clicked.connect(self._edit_embedded_subtitles)
        embedded_layout.addWidget(embedded_button)
        sec.add_widget(embedded_row)

        lang_w = QWidget()
        lang_f = QFormLayout(lang_w); lang_f.setContentsMargins(0, 0, 0, 0)
        self._sub_lang_edit = QLineEdit("chi")
        self._sub_lang_edit.setToolTip("ISO 639-2，如 chi/eng/jpn")
        lang_f.addRow("默认语言:", self._sub_lang_edit)
        sec.add_widget(lang_w)

        self._sub_offset = QSpinBox()
        self._sub_offset.setRange(-86_400_000, 86_400_000)
        self._sub_offset.setSuffix(" ms")
        self._sub_offset.setToolTip("仅校正外部文本字幕；正数延后、负数提前，不修改原字幕文件。")
        lang_f.addRow("字幕偏移:", self._sub_offset)
        rate_row = QHBoxLayout()
        self._sub_fps_in = QLineEdit()
        self._sub_fps_out = QLineEdit()
        for field, label in ((self._sub_fps_in, "原字幕帧率"), (self._sub_fps_out, "目标帧率")):
            field.setPlaceholderText(label)
            field.setAccessibleName(label)
            field.setMaxLength(32)
            field.setMinimumWidth(0)
            field.setToolTip("两项同时留空时不调整帧率。支持 23.976、24000/1001；先按原/目标帧率缩放时间，再加字幕偏移。")
        rate_row.addWidget(self._sub_fps_in, 1)
        rate_row.addWidget(QLabel("→"))
        rate_row.addWidget(self._sub_fps_out, 1)
        lang_f.addRow("帧率校正:", rate_row)
        self._sub_timing_status = QLabel()
        self._sub_timing_status.setWordWrap(True)
        set_status_label(self._sub_timing_status, "error")
        sec.add_widget(self._sub_timing_status)
        self._sub_timing_status.hide()
        self._sub_offset.valueChanged.connect(self._update_subtitle_timing_status)
        self._sub_fps_in.textChanged.connect(self._update_subtitle_timing_status)
        self._sub_fps_out.textChanged.connect(self._update_subtitle_timing_status)

    def _update_subtitle_timing_status(self, *_):
        self._sub_anchor_timing = None
        from src.services.subtitle_timing import parse_timing
        try:
            parse_timing({"offset_ms": self._sub_offset.value(),
                          "fps_in": self._sub_fps_in.text(), "fps_out": self._sub_fps_out.text()})
            message = ""
        except ValueError as exc:
            message = str(exc)
        self._sub_timing_status.setText(message)
        self._sub_timing_status.setVisible(bool(message))

    def _refresh_embedded_status(self):
        records = self._embedded_subtitle_timing
        count = sum(len(v) for v in records.values())
        self._embedded_status.setText(f"内嵌校准 {count} 轨 / {len(records)} 个文件" if count else "未设置内嵌字幕校准")
        set_status_label(self._embedded_status, "success" if count else "muted")

    def _edit_embedded_subtitles(self):
        from src.processors.base import BaseProcessor
        from src.services.subtitle_matching import source_key
        from src.ui.dialogs.embedded_subtitle_dialog import EmbeddedSubtitleDialog
        path = self._media_row["path"] if self._media_row else ""
        if not path or Path(path).suffix.lower() != ".mkv":
            QMessageBox.information(self, "内嵌字幕校准", "请先选择一个 MKV 文件。")
            return
        dialog = EmbeddedSubtitleDialog(path, BaseProcessor.find_tool("ffmpeg_path", "ffmpeg"), self._collect_params(), self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self._embedded_subtitle_timing = {k: v for k, v in self._embedded_subtitle_timing.items() if source_key(k) != source_key(path)}
            if dialog.records:
                self._embedded_subtitle_timing[source_key(path)] = dialog.records
            self._refresh_embedded_status()
            self.parameters_changed.emit()

    def _browse_subtitle_folder(self) -> None:
        from PyQt6.QtWidgets import QFileDialog
        current = self._sub_folder_edit.text().strip()
        d = QFileDialog.getExistingDirectory(self, "选择字幕文件夹", current)
        if d:
            self._sub_folder_edit.setText(d)

    def update_subtitle_match_status(self, media_paths: list[str]) -> None:
        """根据当前字幕文件夹 + 选中媒体文件路径列表，统计能匹配的字幕数。

        颜色规则：
        - 字幕 section 未激活 → 灰色 "（字幕功能未激活）"
        - 全部命中 → 蓝色 "已匹配字幕 (n/n)"
        - 部分命中或全 0 → 红色 "已匹配字幕 (m/n)"
        - 没设字幕文件夹且 section 激活 → 灰色提示填字幕文件夹
        """
        self._sub_selected_paths = list(media_paths)

        if not self._sec_subtitle.is_active():
            self._sub_match_status.setText("（字幕功能未激活）")
            set_status_label(self._sub_match_status)
            return

        folder = self._sub_folder_edit.text().strip()
        total = len(media_paths)

        if not folder:
            self._sub_match_status.setText(
                "通用字幕列表 / 已确认的逐集选择"
            )
            set_status_label(self._sub_match_status)
            return

        if total == 0:
            self._sub_match_status.setText(
                f"字幕文件夹：{folder}（请先选中媒体文件以查看匹配统计）"
            )
            set_status_label(self._sub_match_status)
            return

        from src.services.subtitle_matching import source_key
        saved = {source_key(p) for p in self._subtitle_overrides}
        matched = sum(source_key(p) in saved for p in media_paths)

        state = (
            "success" if matched == total else "error" if matched == 0 else "warning"
        )
        self._sub_match_status.setText(f"逐集确认（{matched}/{total}）")
        set_status_label(self._sub_match_status, state, strong=True)

    def _build_bluray_section(self, sec: CollapsibleSection) -> None:
        row_w = QWidget()
        hl = QHBoxLayout(row_w); hl.setContentsMargins(0, 0, 0, 0); hl.setSpacing(4)
        self._bdmv_dir_edit = QLineEdit()
        self._bdmv_dir_edit.textChanged.connect(self._clear_playlist)
        self._bdmv_dir_edit.setPlaceholderText("选择 BDMV 根目录，或无加密 Blu-ray ISO")
        dir_btn = QPushButton("目录…")
        dir_btn.setFixedWidth(56)
        dir_btn.clicked.connect(self._browse_bdmv)
        iso_btn = QPushButton("ISO…")
        iso_btn.setFixedWidth(56)
        iso_btn.clicked.connect(self._browse_bluray_iso)
        hl.addWidget(self._bdmv_dir_edit); hl.addWidget(dir_btn); hl.addWidget(iso_btn)
        form_w = QWidget()
        form = QFormLayout(form_w); form.setContentsMargins(0, 0, 0, 0)
        form.addRow("BDMV / ISO:", row_w)
        playlist_row = QHBoxLayout()
        self._playlist_label = QLabel("未选择播放列表")
        self._playlist_label.setWordWrap(True)
        playlist_row.addWidget(self._playlist_label, 1)
        select = QPushButton("选择播放列表")
        select.clicked.connect(self._select_playlist)
        playlist_row.addWidget(select)
        form.addRow(playlist_row)
        sec.add_widget(form_w)

    def _clear_playlist(self):
        self._selected_playlist = None
        if hasattr(self, "_playlist_label"):
            self._playlist_label.setText("未选择播放列表")

    def _select_playlist(self):
        from dataclasses import asdict
        from src.services.bluray_source import bluray_source_params, find_source_playlists
        from src.ui.dialogs.playlist_dialog import PlaylistDialog

        params = bluray_source_params(self._bdmv_dir_edit.text())
        if not params:
            QMessageBox.warning(self, "蓝光来源", "请先选择 BDMV 目录或 ISO。")
            return False
        try:
            playlists = find_source_playlists(params)
            dialog = PlaylistDialog(playlists, self)
            if dialog.exec() != QDialog.DialogCode.Accepted or dialog.selected_playlist() is None:
                return False
            self._selected_playlist = asdict(dialog.selected_playlist())
            self._playlist_label.setText(Path(self._selected_playlist["playlist_path"]).name)
            self.parameters_changed.emit()
            return True
        except Exception as exc:
            QMessageBox.warning(self, "蓝光来源", str(exc))
            return False

    def _build_default_tracks_section(self, sec: CollapsibleSection) -> None:
        """默认音轨 / 字幕语言（mkvpropedit in-place 改元数据，不重编码、不复制）。

        音轨/字幕下拉列表从外部传入的"当前选中文件们"的 media_streams 实际语言
        中动态填充，避免用户瞎填语言码 / 填了找不到。
        """
        w = QWidget()
        vl = QVBoxLayout(w)
        vl.setContentsMargins(0, 0, 0, 0)
        vl.setSpacing(4)

        info = QLabel(
            "调用 mkvpropedit 直接修改文件元数据，不重编码。\n"
            "从所选文件的实际轨道里选语言，批量处理时每个文件自动匹配。"
        )
        info.setWordWrap(True)
        set_hint_label(info)
        vl.addWidget(info)

        form_w = QWidget()
        form = QFormLayout(form_w)
        form.setContentsMargins(0, 0, 0, 0)
        form.setSpacing(6)

        self._default_audio_combo = NoWheelComboBox()
        self._default_audio_combo.setToolTip(
            "选择批量处理时要设为默认的音轨语言。\n"
            "下拉项是从当前选中文件的实际音频流里扫描出来的。"
        )
        # 初始项；扫描后会被替换
        self._default_audio_combo.addItem("（不修改默认音轨）", "")
        form.addRow("默认音轨:", self._default_audio_combo)

        self._default_sub_combo = NoWheelComboBox()
        self._default_sub_combo.setToolTip(
            "选择批量处理时要设为默认的字幕语言；\n"
            "选「关闭默认字幕」会清空所有字幕的默认 flag。"
        )
        self._default_sub_combo.addItem("（不修改默认字幕）", "")
        self._default_sub_combo.addItem("（关闭默认字幕）", "none")
        form.addRow("默认字幕:", self._default_sub_combo)

        # 状态提示（覆盖率：1/14 个文件能匹配上）
        self._default_tracks_status = QLabel("")
        set_status_label(self._default_tracks_status)
        self._default_tracks_status.setWordWrap(True)
        vl.addWidget(form_w)
        vl.addWidget(self._default_tracks_status)
        sec.add_widget(w)

        # 缓存：用户选择 / 当前选中文件 ids（外部推送）
        self._selected_media_ids_cache: list[int] = []
        # section 激活变化 / 下拉选择变化时刷新覆盖率
        if self._sec_default_tracks._check is not None:
            self._sec_default_tracks._check.toggled.connect(
                lambda _: self._refresh_default_tracks_coverage()
            )
        self._default_audio_combo.currentIndexChanged.connect(
            lambda _: self._refresh_default_tracks_coverage()
        )
        self._default_sub_combo.currentIndexChanged.connect(
            lambda _: self._refresh_default_tracks_coverage()
        )

    # ── 语言代码 → 中文显示名（仅用于下拉项可读性，userData 仍是 ISO 639 码）
    _LANG_DISPLAY_NAMES = LANG_DISPLAY_NAMES

    def update_available_languages(self, media_ids: list[int]) -> None:
        """根据外部传入的 media_ids 列表扫描其 media_streams，更新两个下拉列表的可选语言。

        被 ``PresetParamPanel.set_selected_media_ids`` 转发调用。
        """
        self._selected_media_ids_cache = list(media_ids)
        if not media_ids or self._conn is None:
            # 恢复成默认空状态
            self._fill_lang_combo(self._default_audio_combo, [], audio=True)
            self._fill_lang_combo(self._default_sub_combo, [], audio=False)
            self._refresh_default_tracks_coverage()
            return

        placeholders = ",".join(["?"] * len(media_ids))
        rows = self._conn.execute(
            f"SELECT DISTINCT stream_type, language FROM media_streams "
            f"WHERE media_id IN ({placeholders})",
            media_ids,
        ).fetchall()
        audio_langs: list[str] = []
        sub_langs: list[str] = []
        for r in rows:
            stype = r["stream_type"]
            lang = (r["language"] or "").strip().lower()
            if stype == "audio" and lang not in audio_langs:
                audio_langs.append(lang)
            elif stype == "subtitle" and lang not in sub_langs:
                sub_langs.append(lang)

        self._fill_lang_combo(self._default_audio_combo, audio_langs, audio=True)
        self._fill_lang_combo(self._default_sub_combo, sub_langs, audio=False)
        self._refresh_default_tracks_coverage()

    def _fill_lang_combo(self, combo, langs: list[str], *, audio: bool) -> None:
        """填充语言下拉列表，保留当前选择。"""
        current = combo.currentData()
        combo.blockSignals(True)
        combo.clear()
        combo.setProperty("availableLanguages", list(langs))
        combo.addItem(
            "（不修改默认音轨）" if audio else "（不修改默认字幕）", "")
        if not audio:
            combo.addItem("（关闭默认字幕）", "none")
        for lang in langs:
            label_zh = self._LANG_DISPLAY_NAMES.get(lang, "")
            text = f"{label_zh} ({lang})" if label_zh and lang else (label_zh or lang or "未指定")
            combo.addItem(text, lang)
        # 尝试恢复之前的选择
        if current is not None:
            _restore_language_choice(combo, current)
        combo.blockSignals(False)

    def _refresh_default_tracks_coverage(self) -> None:
        """显示"将命中 X/Y 个文件"统计，颜色按全/部分/未匹配区分。"""
        if not getattr(self, "_sec_default_tracks", None):
            return
        if not self._sec_default_tracks.is_active():
            self._default_tracks_status.setText("（默认轨道功能未激活）")
            set_status_label(self._default_tracks_status)
            return
        audio_lang = (self._default_audio_combo.currentData() or "")
        sub_lang   = (self._default_sub_combo.currentData() or "")
        if not audio_lang and not sub_lang:
            self._default_tracks_status.setText(
                "未选择任何目标语言 — 处理时不会修改任何 flag"
            )
            set_status_label(self._default_tracks_status)
            return
        ids = self._selected_media_ids_cache
        total = len(ids)
        if total == 0:
            self._default_tracks_status.setText("（请先选中媒体文件）")
            set_status_label(self._default_tracks_status)
            return

        placeholders = ",".join(["?"] * len(ids))
        rows = self._conn.execute(
            f"SELECT media_id, stream_type, language FROM media_streams "
            f"WHERE media_id IN ({placeholders})",
            ids,
        ).fetchall()
        matched, total = count_matching_media(
            ids, rows, audio_lang=audio_lang, subtitle_lang=sub_lang
        )

        state = "success" if matched == total else ("error" if matched == 0 else "warning")
        self._default_tracks_status.setText(
            f"目标语言命中 {matched}/{total} 个文件"
        )
        set_status_label(self._default_tracks_status, state, strong=True)

    def _build_remux_section(self, sec: CollapsibleSection) -> None:
        """Options for lossless MKV remux via mkvmerge."""
        w = QWidget()
        vl = QVBoxLayout(w)
        vl.setContentsMargins(0, 0, 0, 0)
        vl.setSpacing(4)

        info = QLabel("保留内容")
        info.setWordWrap(True)
        set_hint_label(info)
        vl.addWidget(info)

        self._remux_keep_subs  = QCheckBox("包含字幕轨道")
        self._remux_keep_attach = QCheckBox("包含附件（嵌入字体等）")
        self._remux_keep_chapters = QCheckBox("包含章节信息")
        for cb in (self._remux_keep_subs, self._remux_keep_attach, self._remux_keep_chapters):
            cb.setChecked(True)
            vl.addWidget(cb)

        audio_row, self._audio_mode = self._make_combo_row("音频输出:", [
            ("保留原音轨", "copy"), ("AAC 双声道 (192 kb/s)", "aac_stereo")])
        vl.addWidget(audio_row)
        self._require_subtitles = QCheckBox("输出无字幕时需确认")
        vl.addWidget(self._require_subtitles)
        tracks_row = QHBoxLayout()
        self._track_status = QLabel("原始轨道顺序与标记")
        self._track_status.setWordWrap(True)
        tracks_row.addWidget(self._track_status, 1)
        edit = QPushButton("编辑轨道")
        edit.clicked.connect(self._edit_tracks)
        tracks_row.addWidget(edit)
        reset = QToolButton()
        reset.setIcon(self.style().standardIcon(QStyle.StandardPixmap.SP_BrowserReload))
        reset.setToolTip("恢复原始轨道选择与标记")
        reset.clicked.connect(lambda: self.set_track_rules([]))
        tracks_row.addWidget(reset)
        vl.addLayout(tracks_row)

        sec.add_widget(w)

    def set_track_rules(self, rules):
        self._track_rules = copy.deepcopy(rules)
        self._track_status.setText(f"已配置 {len(rules)} 条轨道" if rules else "原始轨道顺序与标记")
        if rules:
            self._sec_remux._check.setChecked(True)
        self.parameters_changed.emit()

    def _edit_tracks(self):
        from src.processors.base import BaseProcessor
        from src.services.media_probe import ffprobe_for
        from src.ui.dialogs.track_dialog import TrackDialog

        if self._sec_bluray.is_active() and not self._selected_playlist and not self._select_playlist():
            return
        if not self._media_row and not self._sec_bluray.is_active():
            QMessageBox.warning(self, "输出轨道", "请先选择一个参考媒体文件。")
            return
        params = self._collect_params()
        params["track_rules"] = copy.deepcopy(self._track_rules)
        dialog = TrackDialog(self._media_row["path"] if self._media_row else "",
                             ffprobe_for(BaseProcessor.find_tool("ffmpeg_path", "ffmpeg")), params,
                             mkvmerge=BaseProcessor.find_tool("mkvmerge_path", "mkvmerge"), parent=self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.set_track_rules(dialog.rules)

    # ── slot handlers ──────────────────────────────────────────────────────

    def _derive_operation(self) -> str:
        return derive_operation(self)

    def _on_denoise_algo_changed(self) -> None:
        self._denoise_stack.setCurrentIndex(
            self._DENOISE_ALGO_PAGE.get(self._denoise_combo.currentData(), 0)
        )

    def _update_cq_default(self) -> None:
        codec = self._codec_combo.currentData()
        key, default = {
            "libx265": ("default_x265_crf", 26),
            "av1_nvenc": ("default_av1_nvenc_cq", 28),
        }.get(codec, ("default_hevc_nvenc_cq", 26))
        try:
            value = int(get_setting(self._conn, key) or str(default))
        except ValueError:
            value = default
        self._cq_spin.setRange(0, 63 if codec == "av1_nvenc" else 51)
        self._cq_spin.setValue(value)

    def _on_ds_preset_changed(self) -> None:
        wv, hv = self._ds_preset.currentData()
        if wv == -1:
            return
        self._ds_w.setValue(wv); self._ds_h.setValue(hv)
        self._ds_w_auto.setChecked(False); self._ds_h_auto.setChecked(False)

    def _on_ds_auto_changed(self) -> None:
        if self._ds_w_auto.isChecked() and self._ds_h_auto.isChecked():
            sender = self.sender()
            (self._ds_h_auto if sender is self._ds_w_auto else self._ds_w_auto).setChecked(False)
        self._ds_w.setEnabled(not self._ds_w_auto.isChecked())
        self._ds_h.setEnabled(not self._ds_h_auto.isChecked())

    # ── resolution helpers ─────────────────────────────────────────────────

    @staticmethod
    def _ceil_even_dim(x: float) -> int:
        """Round x up to nearest even integer."""
        n = int(x)
        if x > n:
            n += 1
        return n if n % 2 == 0 else n + 1

    def _probe_src_dims(self, video: str, ffmpeg: str) -> tuple[int, int]:
        """Return (width, height) of source via ffprobe; returns (0,0) on failure."""
        ffprobe = str(Path(ffmpeg).parent / "ffprobe.exe")
        if not Path(ffprobe).exists():
            ffprobe = "ffprobe"
        try:
            r = subprocess.run(
                [ffprobe, "-v", "quiet", "-select_streams", "v:0",
                 "-show_entries", "stream=width,height",
                 "-of", "csv=p=0", video],
                capture_output=True, text=True, timeout=10,
                creationflags=_NO_WINDOW,
            )
            parts = r.stdout.strip().split(",")
            if len(parts) >= 2:
                return int(parts[0]), int(parts[1])
        except Exception:
            pass
        return 0, 0

    # ── preview ────────────────────────────────────────────────────────────

    def _on_refresh_preview(self) -> None:
        if self.is_preview_running():
            return
        video = self._media_row["path"] if self._media_row else ""
        if not video:
            return
        ffmpeg   = get_setting(self._conn, "ffmpeg_path") or "ffmpeg"
        t        = self._time_edit.time()
        time_sec = float(t.hour() * 3600 + t.minute() * 60 + t.second())

        try:
            render = build_render_params_from_process_params(
                self._conn, self._derive_operation(), self._collect_params()
            )
            frame_dir = self._assets.begin()
        except Exception as exc:
            QMessageBox.warning(self, "预览构造失败", f"无法构造渲染参数：{exc}")
            return

        self._refresh_btn.setEnabled(False)
        self._diff_btn.setChecked(False)
        self._diff_btn.setEnabled(False)
        self._last_proc = self._last_diff = ""
        self._preview_status.setText("渲染中…")
        set_status_label(self._preview_status, "info", strong=True)

        tags = render["tags"]
        if tags:
            bar_text = "渲 染 后  [" + "  →  ".join(tags) + "]"
        else:
            bar_text = "渲 染 后  [无滤镜]"
        self._proc_bar.setText(bar_text)

        self._render_seq += 1
        seq = self._render_seq
        self._worker = self._create_frame_worker(
            ffmpeg=ffmpeg, video=video, time_sec=time_sec,
            tmp_dir=frame_dir, filter_str=render["filter_str"],
            vs_params=render["vs_params"],
            encoder_params=render["encoder_params"],
            subtitle_filter=render["subtitle_filter"],
            render_seq=self._render_seq,
            processing_request=render["processing_request"],
            preview_mode=self._preview_options.render_mode(),
            lazy_diff=True,
        )
        self._worker.finished.connect(lambda *paths: self._on_preview_done(*paths) if seq == self._render_seq else None)
        self._worker.error.connect(lambda msg: self._on_preview_error(msg) if seq == self._render_seq else None)
        self._worker.cancelled.connect(lambda: self._on_preview_cancelled() if seq == self._render_seq else None)
        self._worker.start()

    def _on_preview_done(self, orig: str, proc: str, diff: str) -> None:
        self._last_proc = proc
        self._last_diff = diff
        self._assets.publish(orig, proc, diff)

        preserve_view = self._orig_view._item is not None and not self._orig_view._fit_mode
        if preserve_view:
            saved_t  = self._orig_view.transform()
            saved_hs = self._orig_view.horizontalScrollBar().value()
            saved_vs = self._orig_view.verticalScrollBar().value()

        self._orig_view.set_image(orig)
        self._proc_view.set_image(proc)

        if preserve_view:
            for v in (self._orig_view, self._proc_view):
                v._syncing = True
            self._orig_view.setTransform(saved_t)
            self._proc_view.setTransform(saved_t)
            self._orig_view.horizontalScrollBar().setValue(saved_hs)
            self._orig_view.verticalScrollBar().setValue(saved_vs)
            self._proc_view.horizontalScrollBar().setValue(saved_hs)
            self._proc_view.verticalScrollBar().setValue(saved_vs)
            for v in (self._orig_view, self._proc_view):
                v._syncing = False

        # Reset diff toggle to "proc" view
        self._diff_btn.setChecked(False)
        self._diff_btn.setEnabled(True)
        self._proc_bar.setText("渲 染 后")

        self._preview_status.setText("完成")
        set_status_label(self._preview_status, "success", strong=True)
        self._refresh_btn.setEnabled(True)

    def _on_toggle_diff(self, checked: bool) -> None:
        if checked and not self._last_diff:
            self._refresh_btn.setEnabled(False)
            self._diff_btn.setEnabled(False)
            self._preview_status.setText("计算中")
            set_status_label(self._preview_status, "info", strong=True)
            self._assets.request_difference(get_setting(self._conn, "ffmpeg_path") or "ffmpeg")
            return
        if checked and self._last_diff and Path(self._last_diff).exists():
            self._proc_view.set_image(self._last_diff, fit=False)
            self._proc_bar.setText("渲 染 后  [差异图 ×25 — 白=有变化]")
        else:
            self._diff_btn.setChecked(False)
            if self._last_proc and Path(self._last_proc).exists():
                self._proc_view.set_image(self._last_proc, fit=False)
            self._proc_bar.setText("渲 染 后")

    def _on_difference_ready(self, path: str) -> None:
        self._last_diff = path
        self._refresh_btn.setEnabled(True)
        self._diff_btn.setEnabled(True)
        self._preview_status.setText("完成")
        set_status_label(self._preview_status, "success", strong=True)
        self._on_toggle_diff(self._diff_btn.isChecked())

    def _on_difference_error(self, message: str) -> None:
        self._diff_btn.setChecked(False)
        self._diff_btn.setEnabled(True)
        self._refresh_btn.setEnabled(True)
        self._preview_status.setText("错误")
        set_status_label(self._preview_status, "error", strong=True)
        QMessageBox.warning(self, "差异计算失败", message)

    def _on_preview_error(self, msg: str) -> None:
        self._preview_status.setText("错误")
        set_status_label(self._preview_status, "error", strong=True)
        self._refresh_btn.setEnabled(True)
        QMessageBox.critical(self, "渲染预览失败", msg)

    def _on_preview_cancelled(self) -> None:
        self._preview_status.setText("已取消")
        set_status_label(self._preview_status, strong=True)
        self._refresh_btn.setEnabled(True)

    # ── subtitle helpers ───────────────────────────────────────────────────

    def _auto_match_subtitles(self) -> None:
        from src.ui.dialogs.subtitle_match_dialog import SubtitleMatchDialog
        paths = self._sub_selected_paths or ([self._media_row["path"]] if self._media_row else [])
        if not paths:
            QMessageBox.information(self, "逐集字幕确认", "请先选择媒体文件。")
            return
        dialog = SubtitleMatchDialog(paths, self._sub_folder_edit.text().strip(), self._subtitle_overrides, parent=self,
                                      inherited_timing=self._collect_params().get("subtitle_timing"))
        if dialog.exec() == dialog.DialogCode.Accepted:
            self._subtitle_overrides = dialog.overrides
            self.update_subtitle_match_status(paths)
            self.parameters_changed.emit()

    def _add_subtitle_files(self) -> None:
        paths, _ = QFileDialog.getOpenFileNames(
            self, "选择字幕文件", "",
            "字幕文件 (*.srt *.ass *.ssa *.vtt *.sub *.idx);;所有文件 (*)"
        )
        for p in paths:
            item = QListWidgetItem(Path(p).name)
            item.setData(Qt.ItemDataRole.UserRole, p)
            self._sub_list.addItem(item)

    def _edit_subtitle_text(self):
        from src.ui.dialogs.subtitle_text_dialog import SubtitleTextDialog
        item = self._sub_list.currentItem()
        if item is None:
            return
        track = {**(item.data(Qt.ItemDataRole.UserRole + 2) or {}),
                 "path": item.data(Qt.ItemDataRole.UserRole),
                 "language": item.data(Qt.ItemDataRole.UserRole + 1) or self._sub_lang_edit.text().strip() or "und"}
        dialog = SubtitleTextDialog(track, parent=self, inherited_timing=self._collect_params().get("subtitle_timing"))
        if dialog.exec() == dialog.DialogCode.Accepted:
            item.setData(Qt.ItemDataRole.UserRole + 2, {k: v for k, v in dialog.track.items() if k not in {"path", "language"}})
            item.setToolTip(f"{track['path']}\n{dialog.track['encoding'].upper()}")
            self.parameters_changed.emit()

    def _browse_bdmv(self) -> None:
        path = QFileDialog.getExistingDirectory(self, "选择 BDMV 目录")
        if path:
            self._bdmv_dir_edit.setText(path)

    def _browse_bluray_iso(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "选择蓝光 ISO 镜像", "", "ISO 镜像 (*.iso);;所有文件 (*)"
        )
        if path:
            self._bdmv_dir_edit.setText(path)

    # ── method params ──────────────────────────────────────────────────────

    def _get_denoise_params(self) -> dict:
        return collect_denoise_params(self)

    # ── presets ────────────────────────────────────────────────────────────

    def _on_load_preset(self) -> None:
        # Show all presets regardless of current op
        rows = get_presets(self._conn, None)
        if not rows:
            QMessageBox.information(self, "加载预设", "暂无已保存的预设。")
            return
        names = [f"{r['name']} ({r['operation']})" for r in rows]
        chosen, ok = QInputDialog.getItem(self, "加载预设", "选择预设:", names, 0, False)
        if not ok:
            return
        idx = names.index(chosen)
        row = rows[idx]
        try:
            self._apply_loaded_params(read_preset_params(row["operation"], row["params"]))
            # Sync the footer name so "保存" overwrites the loaded preset by default
            self._preset_name_edit.setText(row["name"])
            self._initial_preset_name = row["name"]
        except Exception as e:
            QMessageBox.warning(self, "加载预设", f"读取预设失败：{e}")

    def _on_delete_preset(self) -> None:
        rows = get_presets(self._conn, None)
        if not rows:
            QMessageBox.information(self, "删除预设", "暂无已保存的预设。")
            return
        names = [f"{r['name']} ({r['operation']})" for r in rows]
        chosen, ok = QInputDialog.getItem(self, "删除预设", "选择要删除的预设:", names, 0, False)
        if not ok:
            return
        idx = names.index(chosen)
        target = rows[idx]["name"]
        r = QMessageBox.question(
            self, "删除预设",
            f"确认删除预设 “{target}”？此操作不可撤销。",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if r != QMessageBox.StandardButton.Yes:
            return
        with transaction(self._conn):
            delete_preset(self._conn, target)
        if self._preset_name_edit.text().strip() == target:
            self._preset_name_edit.clear()
            self._initial_preset_name = ""

    def _apply_params(self, params: dict) -> None:
        apply_process_params(self, params)
        # Non-widget fields (track overrides, fingerprints) also invalidate snapshots.
        if hasattr(self, "parameters_changed"):
            self.parameters_changed.emit()

    def _apply_loaded_params(self, params: dict) -> None:
        previous = self._collect_params()
        try:
            self._apply_params(params)
        except Exception:
            self._apply_params(previous)
            raise

    # ── collect ────────────────────────────────────────────────────────────

    def _output_settings(self) -> dict:
        """只返回 output_stem。空字符串不保存 — 让 dispatcher fallback 到
        media_row.title（匹配剧集名后的中文标题），避免预设把英文源名硬绑死。"""
        return collect_output_settings(self)

    def _collect_params(self) -> dict:
        """Collect params from all active sections."""
        return collect_process_params(self)

    def _on_accept(self) -> None:
        """Save the current configuration as a named preset, then close."""
        name = self._preset_name_edit.text().strip()
        if not name:
            QMessageBox.information(self, "保存预设", "请先填写预设名。")
            self._preset_name_edit.setFocus()
            return

        selection_error = process_configuration_error(self)
        if selection_error:
            QMessageBox.warning(self, "预设组合无效", selection_error)
            return

        op     = self._derive_operation()
        params = self._collect_params()
        params_error = preset_params_error(op, params)
        if params_error:
            QMessageBox.warning(self, "预设组合无效", params_error)
            return

        # Overwrite confirmation if a preset with that name already exists
        existing = self._conn.execute(
            "SELECT 1 FROM presets WHERE name=?", (name,)
        ).fetchone()
        if existing and name != self._initial_preset_name:
            r = QMessageBox.question(
                self, "保存预设",
                f"预设 “{name}” 已存在，是否覆盖？",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if r != QMessageBox.StandardButton.Yes:
                return

        try:
            with transaction(self._conn):
                save_preset(self._conn, name, op, json.dumps(params, ensure_ascii=False))
        except Exception as e:
            QMessageBox.warning(self, "保存预设", f"保存失败：{e}")
            return

        self._result_op     = op
        self._result_params = params
        self.preset_saved.emit(name)
        self.accept()

    def operation(self) -> str:
        return self._result_op

    def params(self) -> dict:
        return self._result_params

    def _load_preset_by_name(self, name: str) -> None:
        """Load a saved preset's params into the UI (called on edit-mode open)."""
        row = self._conn.execute(
            "SELECT operation, params FROM presets WHERE name=?", (name,)
        ).fetchone()
        if not row:
            return
        self._apply_loaded_params(read_preset_params(row["operation"], row["params"]))

    # ── cleanup ────────────────────────────────────────────────────────────

    def cancel_preview(self) -> None:
        self._render_seq += 1
        self._assets.cancel()
        if self._worker and self._worker.isRunning():
            self._worker.cancel()

    def _create_frame_worker(self, *args, **kwargs):
        return _FrameWorker(*args, **kwargs)

    def is_preview_running(self) -> bool:
        return bool(self._worker and self._worker.isRunning()) or self._assets.is_running()

    def _prepare_to_close(self, timeout_ms: int = 5000) -> bool:
        """Stop preview work before its temporary directory is removed."""
        self._render_seq += 1
        if not stop_worker(self._worker, timeout_ms) or not self._assets.shutdown(timeout_ms):
            self._preview_status.setText("正在取消…")
            set_status_label(self._preview_status, "info", strong=True)
            return False
        if not self._preview_cleanup_done:
            import shutil
            shutil.rmtree(self._tmp_dir, ignore_errors=True)
            self._preview_cleanup_done = True
        return True

    def accept(self) -> None:
        if self._prepare_to_close():
            super().accept()

    def reject(self) -> None:
        if self._prepare_to_close():
            super().reject()

    def closeEvent(self, event) -> None:
        if not self._prepare_to_close():
            event.ignore()
            return
        super().closeEvent(event)


class ProcessEditor(ProcessEditorMixin, QWidget):
    """Reusable parameter widget; it is never a hidden QDialog."""

    preset_saved = pyqtSignal(str)
    parameters_changed = pyqtSignal()

    def __init__(self, conn, media_id=None, parent=None, tool_status=None, preset_name=""):
        super().__init__(conn, media_id, parent, tool_status, preset_name, embedded=True)

    def accept(self) -> None:
        self.close()

    def reject(self) -> None:
        self.close()
