"""预设参数编辑面板（嵌入预设浏览器右侧）。

使用独立 ProcessEditor 控件，与弹窗共享参数逻辑且分别拥有自己的控件树。

外部交互：
- ``set_connection(conn)``：注入数据库连接
- ``load_preset(preset_id)``：把指定预设加载到表单
- ``set_media_id(media_id | None)``：注入当前媒体 ID（影响某些字段的默认值）
- 信号 ``preset_saved(str)``：保存成功后发出新预设名
"""
from __future__ import annotations

import sqlite3
import json
from typing import Optional

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QPushButton,
    QStackedWidget, QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox,
    QCheckBox, QListWidget, QMessageBox, QStyle, QToolButton, QMenu,
)

from src.core.database import save_preset, transaction
from src.core.process_configuration import ProcessConfiguration
from src.ui.process_modes import process_configuration_error, preset_params_error
from src.ui.style_roles import set_hint_label, set_status_label
from src.ui.icons import standard_icon


class PresetParamPanel(QWidget):
    """Owned parameter editor, draft state and preset persistence."""

    preset_saved = pyqtSignal(str)
    configuration_changed = pyqtSignal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._conn: sqlite3.Connection | None = None
        self._current_preset_id: int | None = None
        self._current_preset_name: str = ""
        self._current_media_id: int | None = None
        # 主窗口同步过来的"当前选中文件路径"列表，给嵌入 editor 字幕状态统计用
        self._selected_paths_cache: list[str] = []
        self._selected_ids_cache: list[int] = []
        # 当前嵌入的 ProcessDialog（每次 load 重建，避免旧 controller 残留状态）
        self._editor = None
        self._loading = False
        self._baseline = None
        self._last_state = None
        self._draft_cache = None
        self._configuration_cache = None
        self._setup_ui()

    # ── UI ──────────────────────────────────────────────────────────────────

    def _setup_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        self._stack = QStackedWidget(self)
        outer.addWidget(self._stack)

        # Page 0：空状态
        self._empty_page = self._build_empty_page()
        self._stack.addWidget(self._empty_page)

        # Page 1：编辑容器（每次加载预设时，把新建的 editor.params_widget 放进 self._editor_slot）
        self._editor_page = QWidget()
        editor_lay = QVBoxLayout(self._editor_page)
        editor_lay.setContentsMargins(0, 0, 0, 0)
        editor_lay.setSpacing(0)

        # 顶部条：预设名 + 操作按钮
        top_bar = QWidget()
        top_bar.setObjectName("paramTopBar")
        top_lay = QHBoxLayout(top_bar)
        top_lay.setContentsMargins(10, 6, 10, 6)
        top_lay.setSpacing(6)

        self._template_button = QToolButton()
        self._template_button.setIcon(standard_icon(QStyle.StandardPixmap.SP_FileDialogDetailedView))
        self._template_button.setToolTip("工作流模板")
        self._template_button.setAccessibleName("工作流模板")
        self._template_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        menu = QMenu(self._template_button)
        from src.services.workflow_templates import TEMPLATES
        for key, (name, _, _) in TEMPLATES.items():
            action = menu.addAction(name)
            action.triggered.connect(lambda _checked=False, k=key: self.load_template(k))
        self._template_button.setMenu(menu)
        top_lay.addWidget(self._template_button)

        name_label = QLabel("预设名")
        name_label.setProperty("role", "key")
        top_lay.addWidget(name_label, 0, Qt.AlignmentFlag.AlignVCenter)
        self._name_edit = QLineEdit()
        self._name_edit.setFixedHeight(26)
        self._name_edit.setPlaceholderText("为该预设命名…")
        top_lay.addWidget(self._name_edit, 1, Qt.AlignmentFlag.AlignVCenter)

        self._draft_label = QLabel("")
        top_lay.addWidget(self._draft_label)
        self._save_btn = QToolButton()
        self._save_btn.setIcon(standard_icon(QStyle.StandardPixmap.SP_DialogSaveButton))
        self._save_btn.setToolTip("保存为预设")
        self._save_btn.setAccessibleName("保存为预设")
        self._save_btn.setFixedSize(30, 26)
        self._save_btn.setProperty("role", "compact")
        self._save_btn.clicked.connect(self._on_save)
        top_lay.addWidget(self._save_btn, 0, Qt.AlignmentFlag.AlignVCenter)

        editor_lay.addWidget(top_bar)

        # 参数 widget 槽位 —— editor.params_widget 装这里
        self._editor_slot = QWidget()
        slot_lay = QVBoxLayout(self._editor_slot)
        slot_lay.setContentsMargins(0, 0, 0, 0)
        slot_lay.setSpacing(0)
        editor_lay.addWidget(self._editor_slot, stretch=1)

        # 状态条
        self._status_lbl = QLabel("")
        self._status_lbl.setObjectName("paramStatusBar")
        set_status_label(self._status_lbl, "error")
        self._status_lbl.setWordWrap(True)
        editor_lay.addWidget(self._status_lbl)

        self._stack.addWidget(self._editor_page)
        self._stack.setCurrentIndex(0)
        self._name_edit.textChanged.connect(self._on_draft_changed)

    def _build_empty_page(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(20, 20, 20, 20)
        lay.addStretch()
        hint = QLabel("暂无配置")
        set_hint_label(hint, size="normal")
        hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        hint.setWordWrap(True)
        lay.addWidget(hint)
        create = QPushButton("新建配置")
        create.clicked.connect(lambda: self.load_preset(None, new=True))
        lay.addWidget(create, alignment=Qt.AlignmentFlag.AlignCenter)
        lay.addStretch()
        return w

    # ── public API ──────────────────────────────────────────────────────────

    def set_connection(self, conn: sqlite3.Connection) -> None:
        self._conn = conn

    def set_media_id(self, media_id: int | None) -> None:
        """注入当前选中的媒体 ID（影响默认文件名等字段，没选可为 None）。"""
        self._current_media_id = media_id
        self._invalidate_configuration()
        if self._editor is not None:
            self._editor.set_media_id(media_id)
        self._update_actions()

    def set_selected_media_paths(self, paths: list[str]) -> None:
        """转发选中文件路径给嵌入的 ProcessDialog，用于字幕匹配状态统计。"""
        self._selected_paths_cache = list(paths)
        if self._editor and hasattr(self._editor, "update_subtitle_match_status"):
            self._editor.update_subtitle_match_status(paths)

    def set_selected_media_ids(self, ids: list[int]) -> None:
        """转发选中文件 ids 给嵌入的 ProcessDialog，用于默认轨道语言下拉填充。"""
        self._selected_ids_cache = list(ids)
        self._invalidate_configuration()
        if self._editor and hasattr(self._editor, "update_available_languages"):
            self._editor.update_available_languages(ids)
        self._update_actions()

    def load_preset(self, preset_id: int | None, *, new: bool = False) -> bool:
        if self._editor is not None and preset_id is not None and preset_id == self._current_preset_id and not new:
            return True
        if not self.confirm_discard():
            return False
        self._loading = True
        loaded = False
        self._invalidate_configuration()
        try:
            loaded = self._load_preset(preset_id, new=new)
            return loaded
        finally:
            self._loading = False
            self._invalidate_configuration()
            if loaded:
                self._baseline = self._draft_state()
                self._last_state = object()
                self._on_draft_changed()

    def _load_preset(self, preset_id: int | None, *, new: bool = False) -> bool:
        """加载指定预设。preset_id=None 切回空状态。

        ``new=True`` 时表示新建预设：preset_id 应为 None，会显示空模板。
        """
        if self._conn is None:
            self._stack.setCurrentIndex(0)
            return False
        if not new and preset_id is None:
            if not self._dispose_editor():
                self._status_lbl.setText("旧预览仍在退出，请稍候再切换预设。")
                return False
            self._current_preset_id = None
            self._current_preset_name = ""
            self._name_edit.clear()
            self._stack.setCurrentIndex(0)
            return True

        preset_name = ""
        if preset_id is not None:
            row = self._conn.execute(
                "SELECT name FROM presets WHERE id=?", (preset_id,)
            ).fetchone()
            if row is None:
                self._status_lbl.setText("预设已不存在。")
                self._status_lbl.show()
                return False
            preset_name = row["name"] or ""

        candidate = None
        try:
            from src.ui.process_editor import ProcessEditor
            candidate = ProcessEditor(
                conn=self._conn,
                media_id=self._current_media_id,
                parent=self,
                tool_status=None,
                preset_name=preset_name,
            )
            candidate.hide()
            candidate.update_subtitle_match_status(self._selected_paths_cache)
            candidate.update_available_languages(self._selected_ids_cache)
            if not self._dispose_editor():
                candidate.close()
                candidate.deleteLater()
                self._status_lbl.setText("旧预览仍在退出，请稍候再切换预设。")
                self._status_lbl.show()
                return False
            self._editor = candidate
            self._current_preset_id = preset_id
            self._current_preset_name = preset_name
            self._name_edit.setText(preset_name)
            self._status_lbl.clear()
            slot_lay = self._editor_slot.layout()
            slot_lay.addWidget(self._editor)
            candidate.show()
            self._wire_draft_changes()
        except Exception as e:
            if candidate is not None and candidate is not self._editor:
                candidate.close()
                candidate.deleteLater()
            self._status_lbl.setText(f"加载参数面板失败：{e}")
            self._status_lbl.show()
            return False

        self._stack.setCurrentIndex(1)
        return True

    def current_preset_id(self) -> Optional[int]:
        return self._current_preset_id

    def load_template(self, key: str) -> bool:
        from src.services.workflow_templates import workflow_template

        name, _, params = workflow_template(key)
        if not self.load_preset(None, new=True):
            return False
        self._loading = True
        try:
            self._name_edit.setText(name)
            self._editor._apply_params(params)
        finally:
            self._loading = False
        self._on_draft_changed()
        return True

    # ── handlers ────────────────────────────────────────────────────────────

    def _on_save(self) -> bool:
        if self._editor is None or self._conn is None:
            return False
        name = self._name_edit.text().strip()
        if not name:
            self._status_lbl.setText("预设名不能为空。")
            return False
        try:
            config = self.current_configuration()
            existing = self._conn.execute("SELECT id FROM presets WHERE name=?", (name,)).fetchone()
            if existing and existing["id"] != self._current_preset_id:
                answer = QMessageBox.question(self, "保存预设", f"预设“{name}”已存在，是否覆盖？",
                                              QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                                              QMessageBox.StandardButton.No)
                if answer != QMessageBox.StandardButton.Yes:
                    return False
            with transaction(self._conn):
                save_preset(self._conn, name, config.operation, config.params_json)
            self._current_preset_id = self._conn.execute(
                "SELECT id FROM presets WHERE name=?", (name,)).fetchone()[0]
            self._current_preset_name = name
            self._baseline = self._draft_state()
            self._on_draft_changed()
            self.preset_saved.emit(name)
            return True
        except Exception as e:
            import traceback
            traceback.print_exc()
            self._status_lbl.setText(f"保存失败：{e}")
            return False

    def current_configuration(self) -> ProcessConfiguration:
        if self._editor is None:
            raise ValueError("请先选择预设或新建配置。")
        if self._configuration_cache is not None:
            return self._configuration_cache
        error = process_configuration_error(self._editor)
        _, operation, encoded = self._draft_state()
        params = json.loads(encoded)
        error = error or preset_params_error(operation, params)
        if error:
            raise ValueError(error)
        self._configuration_cache = ProcessConfiguration.capture(operation, params)
        return self._configuration_cache

    def configuration_name(self) -> str:
        return self._name_edit.text().strip() or "当前配置"

    def _draft_state(self):
        if self._editor is None:
            return None
        if self._draft_cache is None:
            self._draft_cache = (self._name_edit.text().strip(), self._editor._derive_operation(),
                                 json.dumps(self._editor._collect_params(), sort_keys=True, ensure_ascii=False))
        return self._draft_cache

    def _invalidate_configuration(self):
        self._draft_cache = None
        self._configuration_cache = None

    def is_dirty(self) -> bool:
        return self._editor is not None and self._draft_state() != self._baseline

    def confirm_discard(self) -> bool:
        if not self.is_dirty():
            return True
        answer = QMessageBox.question(self, "未保存的修改", "当前配置已修改，是否保存为预设？",
                                      QMessageBox.StandardButton.Save | QMessageBox.StandardButton.Discard |
                                      QMessageBox.StandardButton.Cancel, QMessageBox.StandardButton.Cancel)
        if answer == QMessageBox.StandardButton.Save:
            return self._on_save()
        return answer == QMessageBox.StandardButton.Discard

    def _wire_draft_changes(self) -> None:
        widget = self._editor._params_widget
        self._editor.parameters_changed.connect(self._on_draft_changed)
        for kind, signal in ((QLineEdit, "textChanged"), (QComboBox, "currentIndexChanged"),
                             (QSpinBox, "valueChanged"), (QDoubleSpinBox, "valueChanged"),
                             (QCheckBox, "toggled")):
            for child in widget.findChildren(kind):
                getattr(child, signal).connect(self._on_draft_changed)
        for child in widget.findChildren(QListWidget):
            for signal in ("rowsInserted", "rowsRemoved", "dataChanged", "modelReset"):
                getattr(child.model(), signal).connect(self._on_draft_changed)

    def _on_draft_changed(self, *_args) -> None:
        self._invalidate_configuration()
        if self._loading:
            return
        dirty = self.is_dirty()
        self._draft_label.setText("未保存" if dirty or self._current_preset_id is None else "已保存")
        set_status_label(self._draft_label, "warning" if dirty else "info")
        self._update_actions()
        state = self._draft_state()
        if state != self._last_state:
            self._last_state = state
            self.configuration_changed.emit()

    def _update_actions(self) -> None:
        try:
            self.current_configuration()
            self._status_lbl.clear()
        except ValueError as exc:
            self._status_lbl.setText(str(exc) if self._editor is not None else "")
        self._save_btn.setEnabled(self._editor is not None)
        self._status_lbl.setVisible(bool(self._status_lbl.text()))

    def cancel_editor_preview(self) -> None:
        if self._editor is not None:
            self._editor.cancel_preview()

    def is_busy(self) -> bool:
        return bool(
            self._editor is not None and self._editor.is_preview_running()
        )

    def shutdown(self, timeout_ms: int = 5000) -> bool:
        return self._dispose_editor(timeout_ms)

    def _dispose_editor(self, timeout_ms: int = 5000) -> bool:
        """Stop workers before releasing the editor's entire owned widget tree."""
        if self._editor is None:
            return True
        if not self._editor._prepare_to_close(timeout_ms):
            return False
        try:
            slot_lay = self._editor_slot.layout()
            self._editor.hide()
            if slot_lay:
                slot_lay.removeWidget(self._editor)
            self._editor.close()
            self._editor.deleteLater()
        except Exception:
            return False
        self._editor = None
        return True
