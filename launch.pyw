"""Film launcher — runs under pythonw.exe (no console).
Catches startup AND runtime errors and writes them to film_crash.log.
"""
import sys
import traceback
from pathlib import Path

# Ensure the project root is on sys.path
root = Path(__file__).parent
sys.path.insert(0, str(root))

log_path = root / "film_crash.log"

def _log_exc(prefix: str = "") -> None:
    with open(log_path, "a", encoding="utf-8") as f:
        if prefix:
            f.write(prefix + "\n")
        traceback.print_exc(file=f)
        f.write("\n" + "=" * 60 + "\n")

# 全局未捕获异常 hook（PyQt 槽函数里的异常默认会被吞，加这个能捕获）
def _excepthook(exc_type, exc_value, exc_tb):
    import datetime
    with open(log_path, "a", encoding="utf-8") as f:
        f.write(f"\n[{datetime.datetime.now().isoformat()}] uncaught exception\n")
        traceback.print_exception(exc_type, exc_value, exc_tb, file=f)
        f.write("=" * 60 + "\n")
    sys.__excepthook__(exc_type, exc_value, exc_tb)

sys.excepthook = _excepthook

try:
    from PyQt6.QtWidgets import QApplication
    from PyQt6.QtCore import Qt
    from src.ui.main_window import MainWindow
    from src.ui.theme import APP_QSS

    app = QApplication(sys.argv)
    app.setApplicationName("Film")
    app.setOrganizationName("Film")
    app.setStyleSheet(APP_QSS)
    app.setHighDpiScaleFactorRoundingPolicy(
        Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
    )
    window = MainWindow()
    window.show()
    sys.exit(app.exec())

except Exception:
    with open(log_path, "w", encoding="utf-8") as f:
        traceback.print_exc(file=f)
    # Show a minimal error dialog so the user isn't left wondering
    try:
        from PyQt6.QtWidgets import QApplication, QMessageBox
        _app = QApplication.instance() or QApplication(sys.argv)
        msg = QMessageBox()
        msg.setIcon(QMessageBox.Icon.Critical)
        msg.setWindowTitle("Film — 启动失败")
        msg.setText(f"程序启动时发生错误，详情已写入：\n{log_path}")
        msg.setDetailedText(traceback.format_exc())
        msg.exec()
    except Exception:
        pass
