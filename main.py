import sys
import traceback
import datetime
from pathlib import Path

# Make sure `src` package is importable when running from project root.
_ROOT = Path(__file__).parent
sys.path.insert(0, str(_ROOT))

# 启动诊断日志：每次启动覆盖写，记录到哪一步卡住 / 抛错
_LOG = _ROOT / "startup.log"
def _log(msg: str) -> None:
    try:
        with open(_LOG, "a", encoding="utf-8") as f:
            f.write(f"[{datetime.datetime.now():%H:%M:%S.%f}] {msg}\n")
    except Exception:
        pass

# 覆盖式启动日志（每次启动重置）
try:
    _LOG.write_text("", encoding="utf-8")
except Exception:
    pass

# 兜底异常 hook：未捕获异常写到日志（pythonw 没 stderr，否则会静默死）
def _excepthook(exc_type, exc_value, exc_tb):
    _log("UNCAUGHT EXCEPTION:")
    with open(_LOG, "a", encoding="utf-8") as f:
        traceback.print_exception(exc_type, exc_value, exc_tb, file=f)
sys.excepthook = _excepthook

_log("0. main.py starting")

from PyQt6.QtWidgets import QApplication
from PyQt6.QtCore import Qt
from PyQt6.QtGui import QFont
_log("1. PyQt6 imported")

from src.ui.main_window import MainWindow
from src.ui.theme import APP_QSS
_log("2. MainWindow/APP_QSS imported")


def main() -> None:
    _log("3. main() called")
    app = QApplication(sys.argv)
    app.setApplicationName("Film")
    app.setOrganizationName("Film")

    # 全局字体（AME 风：Segoe UI / Microsoft YaHei UI 11pt）
    font = QFont()
    font.setFamilies(["Segoe UI", "Microsoft YaHei UI", "Microsoft YaHei"])
    font.setPointSize(9)   # AME 中文环境实际显示约 11px，9pt 在 Win 上等价
    app.setFont(font)

    app.setStyleSheet(APP_QSS)

    # Enable high-DPI scaling
    app.setHighDpiScaleFactorRoundingPolicy(
        Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
    )

    _log("4. QApplication / font / style set, creating MainWindow...")
    window = MainWindow()
    _log("5. MainWindow created")
    # 临时强制 stays-on-top + 居中 + 最大化，确保用户能看到窗口；显示后再清除 top hint
    from PyQt6.QtGui import QGuiApplication
    screen = QGuiApplication.primaryScreen().availableGeometry()
    window.move(
        max(0, screen.center().x() - window.width() // 2),
        max(0, screen.center().y() - window.height() // 2),
    )
    flags = window.windowFlags()
    window.setWindowFlags(flags | Qt.WindowType.WindowStaysOnTopHint)
    window.show()
    window.raise_()
    window.activateWindow()
    _log(f"6. show()+raise() done; visible={window.isVisible()} geom={window.geometry()}")

    # 进入 event loop 后再撤销 stays-on-top，避免一直挡在所有窗口前面
    from PyQt6.QtCore import QTimer
    def _clear_topmost():
        window.setWindowFlags(flags)
        window.show()
        _log("7. cleared StaysOnTopHint")
    QTimer.singleShot(800, _clear_topmost)

    _log("8. entering app.exec()...")
    rc = app.exec()
    _log(f"9. app.exec() returned {rc}")
    sys.exit(rc)


if __name__ == "__main__":
    main()
