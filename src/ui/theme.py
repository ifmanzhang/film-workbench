"""Shared dark utility theme: neutral surfaces, readable hierarchy and semantic states."""
from pathlib import Path

APP_QSS = """
/* ════════════════════════════════════════════════════════════════════════
   ── Base ──
   ═══════════════════════════════════════════════════════════════════════ */
QWidget {
    background-color: #232323;
    color: #d8d8d8;
    font-size: 12px;
    selection-background-color: #1473e6;
    selection-color: #ffffff;
}

QMainWindow,
QMainWindow > QWidget {
    background: #1d1d1d;
}

QStatusBar {
    background: #1d1d1d;
    color: #888888;
    border-top: 1px solid #0d0d0d;
    padding: 2px 8px;
    font-size: 11px;
}
QStatusBar::item { border: none; }

/* ════════════════════════════════════════════════════════════════════════
   ── ToolBar ──  AME 顶栏：扁平、紧凑、按钮无边框、hover 时才出现底色
   ═══════════════════════════════════════════════════════════════════════ */
QToolBar {
    background: #2b2b2b;
    border: none;
    border-bottom: 1px solid #0d0d0d;
    spacing: 4px;
    padding: 4px 6px;
}
QToolBar::separator {
    background: #1a1a1a;
    width: 1px;
    margin: 4px 6px;
}

QToolBar QToolButton {
    background: transparent;
    border: 1px solid transparent;
    border-radius: 2px;
    padding: 3px 10px;
    color: #d8d8d8;
    min-height: 22px;
}
QToolBar QToolButton:hover {
    background: #383838;
    border-color: #4a4a4a;
}
QToolBar QToolButton:pressed { background: #1a1a1a; }
QToolBar QToolButton:disabled { color: #555555; }

/* ════════════════════════════════════════════════════════════════════════
   ── Splitter ──  纯黑分隔线，AME 标志性
   ═══════════════════════════════════════════════════════════════════════ */
QSplitter::handle { background: #303236; }
QSplitter::handle:horizontal { width: 1px; }
QSplitter::handle:vertical   { height: 1px; }

/* ════════════════════════════════════════════════════════════════════════
   ── Push Button ──
   默认：灰底无强调；role=primary：Adobe 蓝主操作；role=danger：暗红描边
   ═══════════════════════════════════════════════════════════════════════ */
QPushButton {
    background: #383838;
    border: 1px solid #4a4a4a;
    border-radius: 2px;
    padding: 4px 14px;
    color: #d8d8d8;
    min-height: 22px;
    min-width: 56px;
}
QPushButton:hover {
    background: #454545;
    border-color: #5a5a5a;
}
QPushButton:pressed {
    background: #2a2a2a;
    border-color: #383838;
}
QPushButton:focus {
    border-color: #1473e6;
    outline: none;
}
QPushButton:disabled {
    background: #2a2a2a;
    color: #555555;
    border-color: #353535;
}
QPushButton:default {
    border-color: #1473e6;
}

/* Primary 主操作（Adobe 蓝）—— role 属性 / 旧 class 都兼容 */
QPushButton[role="primary"],
QPushButton[class="primary"] {
    background: #1473e6;
    border: 1px solid #1473e6;
    color: #ffffff;
}
QPushButton[role="primary"]:hover,
QPushButton[class="primary"]:hover {
    background: #2585f6;
    border-color: #2585f6;
}
QPushButton[role="primary"]:pressed,
QPushButton[class="primary"]:pressed {
    background: #0e5fbd;
    border-color: #0e5fbd;
}
QPushButton[role="primary"]:disabled,
QPushButton[class="primary"]:disabled {
    background: #2a3a4a;
    color: #6a8aac;
    border-color: #2a3a4a;
}

/* Danger（取消 / 删除全部 等破坏性操作）*/
QPushButton[role="danger"] {
    background: #383838;
    border: 1px solid #6a3535;
    color: #d89090;
    padding: 2px 10px;
    min-height: 20px;
    min-width: 0;
}
QPushButton[role="danger"]:hover {
    background: #4a3030;
    border-color: #8a4040;
    color: #ffb0b0;
}

/* Compact —— 紧凑变体，用于 JobPanel 之类信息密度高的区域 */
QPushButton[role="compact"] {
    padding: 2px 10px;
    min-height: 20px;
    min-width: 0;
}
QPushButton[role="compact"]:checked {
    background: #1473e6;
    border-color: #1473e6;
    color: #ffffff;
}
QPushButton[role="presetToolButton"] {
    padding: 0;
    min-width: 0;
    font-size: 14pt;
    font-weight: bold;
    background: #383838;
    border: 1px solid #4a4a4a;
    border-radius: 2px;
    color: #d8d8d8;
}
QPushButton[role="presetToolButton"]:hover {
    background: #454545;
    border-color: #5a5a5a;
    color: #ffffff;
}
QPushButton[role="presetToolButton"]:pressed {
    background: #2a2a2a;
}

QPushButton:flat {
    background: transparent;
    border: none;
}
QPushButton:flat:hover { background: #383838; }

/* ════════════════════════════════════════════════════════════════════════
   ── 工具栏内嵌的 QPushButton / QComboBox / QLineEdit 紧凑变体 ──
   ═══════════════════════════════════════════════════════════════════════ */
QToolBar QPushButton {
    background: transparent;
    border: 1px solid transparent;
    border-radius: 2px;
    padding: 3px 10px;
    min-height: 22px;
    min-width: 0;
}
QToolBar QPushButton:hover {
    background: #383838;
    border-color: #4a4a4a;
}
QToolBar QPushButton:pressed { background: #1a1a1a; }
QToolBar QPushButton[role="primary"] {
    background: #1473e6;
    border-color: #1473e6;
    color: #ffffff;
    padding: 3px 14px;
}
QToolBar QPushButton[role="primary"]:hover {
    background: #2585f6;
    border-color: #2585f6;
}
QToolBar QPushButton[role="primary"]:disabled {
    background: #2a3a4a;
    color: #6a8aac;
    border-color: #2a3a4a;
}
QToolBar QPushButton:disabled {
    background: transparent;
    color: #555555;
    border-color: transparent;
}

QToolBar QComboBox,
QToolBar QLineEdit {
    background: #1a1a1a;
    border: 1px solid #3c3c3c;
    border-radius: 2px;
    padding: 2px 6px;
    min-height: 20px;
    color: #d8d8d8;
}
QToolBar QComboBox:focus,
QToolBar QLineEdit:focus { border-color: #1473e6; }

QToolBar QLabel {
    color: #999999;
    background: transparent;
    padding: 0 4px;
}

/* ════════════════════════════════════════════════════════════════════════
   ── Inputs ──  AME 标志性的"凹陷"输入框
   ═══════════════════════════════════════════════════════════════════════ */
QLineEdit, QTextEdit, QPlainTextEdit {
    background: #1a1a1a;
    border: 1px solid #3c3c3c;
    border-radius: 2px;
    padding: 3px 6px;
    color: #d8d8d8;
    min-height: 20px;
    selection-background-color: #1473e6;
}
QLineEdit:focus, QTextEdit:focus, QPlainTextEdit:focus {
    border-color: #1473e6;
}
QLineEdit:disabled, QTextEdit:disabled, QPlainTextEdit:disabled {
    background: #222222;
    color: #555555;
    border-color: #2c2c2c;
}
QLineEdit:read-only { background: #232323; }

QSpinBox, QDoubleSpinBox {
    background: #1a1a1a;
    border: 1px solid #3c3c3c;
    border-radius: 2px;
    padding: 3px 4px 3px 6px;
    color: #d8d8d8;
    min-height: 20px;
}
QSpinBox:focus, QDoubleSpinBox:focus { border-color: #1473e6; }
QSpinBox::up-button, QDoubleSpinBox::up-button,
QSpinBox::down-button, QDoubleSpinBox::down-button {
    background: #2b2b2b;
    border: none;
    border-left: 1px solid #3c3c3c;
    width: 14px;
}
QSpinBox::up-button:hover, QDoubleSpinBox::up-button:hover,
QSpinBox::down-button:hover, QDoubleSpinBox::down-button:hover {
    background: #383838;
}
QTimeEdit {
    background: #1a1a1a;
    border: 1px solid #3c3c3c;
    border-radius: 2px;
    padding: 3px 4px 3px 6px;
    color: #d8d8d8;
    min-height: 20px;
}
QTimeEdit:focus { border-color: #1473e6; }
QTimeEdit[role="calibration"]:disabled {
    background: #222222;
    color: #777777;
    border-color: #2c2c2c;
}
QTimeEdit::up-button, QTimeEdit::down-button {
    background: #2b2b2b;
    border: none;
    border-left: 1px solid #3c3c3c;
    width: 14px;
}
QTimeEdit::up-button:hover, QTimeEdit::down-button:hover { background: #383838; }
QTimeEdit[role="prominent"] {
    background: #2e2e2e;
    border: 1px solid #4a4a4a;
    border-radius: 0;
    color: #e0e0e0;
    font-size: 15px;
    padding: 4px 8px;
}
QTimeEdit[role="prominent"]:focus { border-color: #4a9eff; }
QTimeEdit[role="prominent"]::up-button,
QTimeEdit[role="prominent"]::down-button {
    background: #3c3c3c;
    border: none;
    border-left: 1px solid #4a4a4a;
    width: 20px;
}

/* ════════════════════════════════════════════════════════════════════════
   ── ComboBox ──
   ═══════════════════════════════════════════════════════════════════════ */
QComboBox {
    background: #1a1a1a;
    border: 1px solid #3c3c3c;
    border-radius: 2px;
    padding: 3px 4px 3px 8px;
    color: #d8d8d8;
    min-height: 20px;
}
QComboBox:hover { border-color: #4a4a4a; }
QComboBox:focus, QComboBox:on { border-color: #1473e6; }
QComboBox:disabled {
    background: #222222;
    color: #555555;
    border-color: #2c2c2c;
}
QComboBox::drop-down {
    background: #2b2b2b;
    border: none;
    border-left: 1px solid #3c3c3c;
    width: 18px;
    subcontrol-origin: padding;
    subcontrol-position: right center;
}
QComboBox::drop-down:hover { background: #383838; }
QComboBox::down-arrow {
    image: url("@ASSETS@/arrow-down.png");
    width: 10px; height: 10px;
}
QSpinBox::up-arrow, QDoubleSpinBox::up-arrow, QTimeEdit::up-arrow {
    image: url("@ASSETS@/arrow-up.png");
    width: 8px; height: 8px;
}
QSpinBox::down-arrow, QDoubleSpinBox::down-arrow, QTimeEdit::down-arrow {
    image: url("@ASSETS@/arrow-down.png");
    width: 8px; height: 8px;
}
QComboBox QAbstractItemView {
    background: #1a1a1a;
    border: 1px solid #3c3c3c;
    color: #d8d8d8;
    selection-background-color: #1473e6;
    selection-color: #ffffff;
    outline: none;
}
QComboBox QAbstractItemView::item {
    min-height: 22px;
    padding: 2px 8px;
}

/* ════════════════════════════════════════════════════════════════════════
   ── CheckBox / RadioButton ──
   ═══════════════════════════════════════════════════════════════════════ */
QCheckBox, QRadioButton {
    color: #d8d8d8;
    spacing: 6px;
    background: transparent;
}
QCheckBox::indicator {
    width: 13px; height: 13px;
    border: 1px solid #4a4a4a;
    border-radius: 1px;
    background: #1a1a1a;
}
QCheckBox::indicator:hover { border-color: #1473e6; }
QCheckBox::indicator:checked {
    background: #1473e6;
    border-color: #1473e6;
    image: url("@ASSETS@/check.png");
}
QCheckBox::indicator:disabled { background: #2a2a2a; border-color: #353535; }

QRadioButton::indicator {
    width: 13px; height: 13px;
    border: 1px solid #4a4a4a;
    border-radius: 7px;
    background: #1a1a1a;
}
QRadioButton::indicator:hover { border-color: #1473e6; }
QRadioButton::indicator:checked {
    background: qradialgradient(cx:0.5, cy:0.5, radius:0.5,
                fx:0.5, fy:0.5, stop:0 #1473e6, stop:0.55 #1473e6, stop:0.6 transparent);
    border-color: #1473e6;
}

/* ════════════════════════════════════════════════════════════════════════
   ── Slider ──
   ═══════════════════════════════════════════════════════════════════════ */
QSlider::groove:horizontal {
    height: 3px;
    background: #3c3c3c;
    border-radius: 1px;
}
QSlider::sub-page:horizontal { background: #1473e6; border-radius: 1px; }
QSlider::handle:horizontal {
    background: #d8d8d8;
    border: none;
    width: 10px; height: 10px;
    margin: -4px 0;
    border-radius: 5px;
}
QSlider::handle:horizontal:hover { background: #ffffff; }
QSlider::handle:horizontal:pressed { background: #1473e6; }

/* ════════════════════════════════════════════════════════════════════════
   ── Label / GroupBox ──
   ═══════════════════════════════════════════════════════════════════════ */
QLabel {
    background: transparent;
    color: #b8b8b8;
    padding: 0;
}
QLabel[role="status"] {
    color: #888888;
    font-size: 11px;
    background: transparent;
}
QLabel[role="status"][state="info"] { color: #4a9eff; }
QLabel[role="status"][state="success"] { color: #4caf50; }
QLabel[role="status"][state="warning"] { color: #ffaa44; }
QLabel[role="status"][state="error"] { color: #f04a4a; }
QLabel[role="status"][emphasis="strong"] { font-weight: bold; }
QLabel[role="hint"] {
    color: #888888;
    font-size: 11px;
    background: transparent;
}
QLabel[role="hint"][variant="normal"] { font-size: 12px; }
QLabel[role="fieldLabel"] {
    color: #aaaaaa;
    font-size: 12px;
    background: transparent;
}
QLabel[role="fieldLabel"][variant="large"] { font-size: 13px; }
QLabel[role="inPlaceTitle"] {
    color: #d8d8d8;
    font-size: 12px;
    font-weight: 600;
    background: transparent;
}
QWidget#collapsibleHeader {
    background: #303030;
    border-top: 1px solid #3a3a3a;
    border-bottom: 1px solid #181818;
    border-left: 2px solid transparent;
}
QWidget#collapsibleHeader:hover { background: #353535; }
QWidget#collapsibleHeader[active="true"] {
    background: #303943;
    border-left-color: #4a9eff;
}
QWidget#collapsibleHeader QLabel,
QWidget#collapsibleHeader QCheckBox {
    background: transparent;
    border: none;
}
QLabel[role="sectionTitle"] {
    color: #9b9b9b;
    font-size: 12px;
    font-weight: 600;
}
QLabel[role="sectionTitle"][state="static"] { color: #c8c8c8; }
QLabel[role="sectionTitle"][state="active"] { color: #79b8ff; }
QLabel[role="sectionArrow"] {
    color: #777777;
    font-size: 11px;
}
QCheckBox[role="sectionToggle"]::indicator {
    width: 13px;
    height: 13px;
    border: 1px solid #606060;
    border-radius: 1px;
    background: #252525;
}
QCheckBox[role="sectionToggle"]::indicator:hover { border-color: #79b8ff; }
QCheckBox[role="sectionToggle"]::indicator:checked {
    background: #1473e6;
    border-color: #2585f6;
    image: url("@ASSETS@/check.png");
}
QWidget#collapsibleBody {
    background: #262626;
    border-bottom: 1px solid #181818;
}
QLabel#hdrWarningBanner {
    background: #3d3000;
    color: #ffcc44;
    border: 1px solid #7a6000;
    padding: 6px 8px;
    margin: 2px 0;
}

QGroupBox {
    background: #2b2b2b;
    border: 1px solid #1a1a1a;
    border-radius: 2px;
    margin-top: 10px;
    padding-top: 6px;
    color: #999999;
    font-weight: bold;
    font-size: 11px;
}
QGroupBox::title {
    subcontrol-origin: margin;
    subcontrol-position: top left;
    padding: 0 6px;
    color: #999999;
    background: #2b2b2b;
}

QFrame[frameShape="4"],  /* HLine */
QFrame[frameShape="5"] { /* VLine */
    color: #1a1a1a;
    background: #1a1a1a;
    max-height: 1px;
    border: none;
}

/* ════════════════════════════════════════════════════════════════════════
   ── Table / Tree / List ──  AME 标志性的隔行变色，无 gridline
   ═══════════════════════════════════════════════════════════════════════ */
QTableView, QTreeView, QListView {
    background: #232323;
    alternate-background-color: #2a2a2a;
    border: 1px solid #1a1a1a;
    color: #d8d8d8;
    gridline-color: transparent;
    selection-background-color: #1473e6;
    selection-color: #ffffff;
    outline: none;
}
QTableView::item, QTreeView::item, QListView::item {
    padding: 3px 6px;
    min-height: 22px;
    border: none;
}
QTreeView#libraryTree {
    padding-left: 0;
}
QTreeView#libraryTree::item {
    padding-left: 0;
    padding-right: 4px;
}
QTableView::item:hover, QTreeView::item:hover, QListView::item:hover {
    background: #303030;
}
QTableView::item:selected, QTreeView::item:selected, QListView::item:selected {
    background: #1473e6;
    color: #ffffff;
}
QTableView::item:selected:!active,
QTreeView::item:selected:!active,
QListView::item:selected:!active {
    background: #2c4a6a;
    color: #d8d8d8;
}

QTreeView::branch {
    background: transparent;
}
QTreeView::branch:has-children:!has-siblings:closed,
QTreeView::branch:closed:has-children:has-siblings {
    image: url("@ASSETS@/arrow-right.png");
    border-image: none;
}
QTreeView::branch:open:has-children:!has-siblings,
QTreeView::branch:open:has-children:has-siblings {
    image: url("@ASSETS@/arrow-down.png");
    border-image: none;
}

QHeaderView {
    background: #2b2b2b;
    border: none;
}
QHeaderView::section {
    background: #2b2b2b;
    color: #999999;
    border: none;
    border-right: 1px solid #1a1a1a;
    border-bottom: 1px solid #1a1a1a;
    padding: 4px 8px;
    font-weight: bold;
    font-size: 11px;
    min-height: 22px;
}
QHeaderView::section:hover { background: #333333; color: #d8d8d8; }
QHeaderView::section:last { border-right: none; }

/* ════════════════════════════════════════════════════════════════════════
   ── Scrollbars ──  细窄，纯灰
   ═══════════════════════════════════════════════════════════════════════ */
QScrollBar:vertical {
    background: #1d1d1d;
    width: 10px;
    margin: 0;
    border: none;
}
QScrollBar::handle:vertical {
    background: #4a4a4a;
    min-height: 28px;
    border-radius: 2px;
    margin: 2px;
}
QScrollBar::handle:vertical:hover { background: #5a5a5a; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical { background: none; }

QScrollBar:horizontal {
    background: #1d1d1d;
    height: 10px;
    margin: 0;
    border: none;
}
QScrollBar::handle:horizontal {
    background: #4a4a4a;
    min-width: 28px;
    border-radius: 2px;
    margin: 2px;
}
QScrollBar::handle:horizontal:hover { background: #5a5a5a; }
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal { width: 0; }
QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal { background: none; }

/* ════════════════════════════════════════════════════════════════════════
   ── Progress bar ──
   ═══════════════════════════════════════════════════════════════════════ */
QProgressBar {
    background: #1a1a1a;
    border: 1px solid #1a1a1a;
    border-radius: 2px;
    color: #d8d8d8;
    text-align: center;
    min-height: 14px;
    font-size: 10px;
}
QProgressBar::chunk {
    background: #1473e6;
    border-radius: 0;
}

/* ════════════════════════════════════════════════════════════════════════
   ── Dialog ──
   ═══════════════════════════════════════════════════════════════════════ */
QDialog {
    background: #232323;
}
QDialogButtonBox QPushButton {
    min-width: 72px;
    min-height: 24px;
}

/* ════════════════════════════════════════════════════════════════════════
   ── Tab widget ──
   ═══════════════════════════════════════════════════════════════════════ */
QTabWidget::pane {
    background: #232323;
    border: 1px solid #1a1a1a;
    top: -1px;
}
QTabBar { background: transparent; qproperty-drawBase: 0; }
QTabBar::tab {
    background: #2b2b2b;
    color: #999999;
    border: 1px solid #1a1a1a;
    border-bottom: none;
    padding: 5px 14px;
    min-width: 60px;
    margin-right: 1px;
}
QTabBar::tab:selected {
    background: #232323;
    color: #d8d8d8;
    border-top: 2px solid #1473e6;
    padding-top: 4px;
}
QTabBar::tab:hover:!selected { background: #333333; color: #d8d8d8; }

/* ════════════════════════════════════════════════════════════════════════
   ── Tooltip ──  AME 风格：纯黑底 + 浅灰文字
   ═══════════════════════════════════════════════════════════════════════ */
QToolTip {
    background: #0d0d0d;
    color: #d8d8d8;
    border: 1px solid #3c3c3c;
    padding: 4px 6px;
    border-radius: 2px;
    font-size: 11px;
}

/* ════════════════════════════════════════════════════════════════════════
   ── App panel bars ──  主窗口面板标题 / 输出预览条 / 预设参数顶栏
   ═══════════════════════════════════════════════════════════════════════ */
QWidget#workspaceNavigation {
    background: #1e2022;
    border-bottom: 1px solid #393c40;
}
QLabel#workspaceBrand {
    background: transparent;
    color: #f2f3f4;
    font-size: 20px;
    font-weight: bold;
}
QTabBar#workspaceTabs::tab {
    background: transparent;
    color: #aeb2b7;
    border: none;
    border-bottom: 2px solid transparent;
    padding: 9px 20px;
    font-size: 13px;
}
QTabBar#workspaceTabs::tab:selected {
    color: #ffffff;
    background: #2a2d30;
    border-bottom: 2px solid #54a5fa;
}
QTabBar#workspaceTabs::tab:hover:!selected { background: #292b2e; }
QWidget#workspaceNavigation QToolButton {
    padding: 6px 12px;
}
QWidget#workspaceActionBar {
    background: #26282b;
    border-top: 1px solid #404348;
}
QToolButton {
    background: #323232;
    border: 1px solid #484848;
    border-radius: 4px;
    padding: 3px;
}
QToolButton:hover { background: #424242; border-color: #686868; }
QToolButton:checked { background: #284968; border-color: #4a9eff; }
QToolButton[activeFilter="true"] { background: #284968; border-color: #4a9eff; }
QToolButton:disabled { background: #272727; border-color: #333333; }
QToolButton[role="danger"] { border-color: #694747; }
QToolButton[role="sectionArrow"] { background: transparent; border: none; }
QToolButton[role="sectionArrow"]:focus { border: 1px solid #54a5fa; }
QWidget#panelWrap {
    background: #1d1d1d;
}
QWidget#panelHeader {
    background: #252729;
    border-bottom: 1px solid #35383c;
}
QWidget#panelHeader QLabel[role="panelTitle"] {
    color: #e8e8e8;
    background: transparent;
    font-weight: bold;
    font-size: 13px;
}
QWidget#panelHeader QLabel[role="panelMenu"] {
    color: #888888;
    background: transparent;
    font-size: 14pt;
}
QWidget#paramTopBar {
    background: #232323;
    border-bottom: 1px solid #35383c;
}
QWidget#outputSubBar {
    background: transparent;
}
QWidget#outputSubBar QLabel[role="key"],
QWidget#paramTopBar QLabel[role="key"] {
    color: #888888;
    font-size: 11px;
    background: transparent;
}
QLabel#paramStatusBar {
    background: #1d1d1d;
    border-top: 1px solid #0d0d0d;
    padding: 4px 10px;
}
QLabel#paramStatusBar[state="error"] {
    color: #c84a4a;
}
QWidget#outputSubBar QLabel[role="value"] {
    color: #d8d8d8;
    font-size: 12px;
    font-family: "Consolas", "Microsoft YaHei UI";
    background: transparent;
}

/* Preview panel */
QWidget#previewEmptyPage {
    background: #1d1d1d;
}
QWidget#previewPanel,
QWidget#previewFramePane {
    background: #1e1e1e;
}
QLabel[role="previewTitle"] {
    color: #d8d8d8;
    font-size: 14pt;
    font-weight: bold;
    background: transparent;
}
QLabel#previewInfoBar {
    background: #252729;
    color: #cccccc;
    padding: 6px 10px;
    border-bottom: 1px solid #0d0d0d;
    font-size: 11px;
}
QLabel[role="previewFrameBar"] {
    background: #252729;
    color: #aeb2b7;
    font-size: 11px;
    border-bottom: 1px solid #1a1a1a;
}
QWidget#previewControlBar {
    background: #252729;
    border-top: 1px solid #35383c;
}
QFrame#dialogSeparator {
    background: #3a3a3a;
    border: none;
    max-height: 1px;
}

/* ════════════════════════════════════════════════════════════════════════
   ── Scroll area / Graphics view ──
   ═══════════════════════════════════════════════════════════════════════ */
QScrollArea {
    background: #232323;
    border: none;
}
QScrollArea#processParamScroll,
QWidget#processParamContainer {
    background: #252525;
}
QStackedWidget#denoiseParamStack {
    background: transparent;
}
QGraphicsView {
    background: #161616;
    border: 1px solid #0d0d0d;
}

/* ════════════════════════════════════════════════════════════════════════
   ── Menu / MenuBar ──
   ═══════════════════════════════════════════════════════════════════════ */
QMenuBar {
    background: #2b2b2b;
    color: #d8d8d8;
    border-bottom: 1px solid #0d0d0d;
    padding: 2px 0;
}
QMenuBar::item:selected { background: #383838; }
QMenu {
    background: #232323;
    border: 1px solid #3c3c3c;
    padding: 3px;
}
QMenu::item {
    padding: 5px 24px 5px 14px;
    color: #d8d8d8;
}
QMenu::item:selected { background: #1473e6; color: #ffffff; }
QMenu::separator {
    background: #1a1a1a;
    height: 1px;
    margin: 4px 6px;
}
""".replace("@ASSETS@", (Path(__file__).resolve().parent / "assets").as_posix())
