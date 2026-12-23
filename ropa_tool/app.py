"""ROPA Assistant – entry point."""
from __future__ import annotations

import logging
import sys
import traceback
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    __package__ = "ropa_tool"

from ropa_tool.core.config import APP_NAME, setup_logging  # noqa: E402


def _light_theme(app) -> None:
    """Same look on every laptop: ignore Windows dark mode, which would give dark lists with dark text."""
    from PySide6.QtGui import QColor, QPalette
    app.setStyle("Fusion")
    try:
        from PySide6.QtCore import Qt
        app.styleHints().setColorScheme(Qt.ColorScheme.Light)
    except Exception:  # noqa: BLE001 – older Qt
        pass
    pal = QPalette()
    for role, col in ((QPalette.Window, "#F4F6F9"), (QPalette.WindowText, "#1F2937"), (QPalette.Base, "#FFFFFF"),
                      (QPalette.AlternateBase, "#F3F4F6"), (QPalette.Text, "#1F2937"), (QPalette.Button, "#FFFFFF"),
                      (QPalette.ButtonText, "#1F2937"), (QPalette.Highlight, "#1F4E79"), (QPalette.HighlightedText, "#FFFFFF"),
                      (QPalette.ToolTipBase, "#FFFFFF"), (QPalette.ToolTipText, "#1F2937"), (QPalette.PlaceholderText, "#6B7280"),
                      (QPalette.Link, "#1F4E79")):
        pal.setColor(role, QColor(col))
    pal.setColor(QPalette.Disabled, QPalette.Text, QColor("#9CA3AF"))
    pal.setColor(QPalette.Disabled, QPalette.ButtonText, QColor("#9CA3AF"))
    app.setPalette(pal)


def main() -> int:
    test = sys.argv[2:5] if len(sys.argv) >= 4 and sys.argv[1] == "--self-test" else None
    if test:
        from ropa_tool.selftest import isolate
        isolate(test[1])
    log = setup_logging()
    from PySide6.QtWidgets import QApplication, QMessageBox
    from ropa_tool.ui.main_window import MainWindow

    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    _light_theme(app)
    from PySide6.QtGui import QIcon
    from ropa_tool.core.config import resource_dir
    ico = resource_dir() / "app.ico"
    if ico.is_file():
        app.setWindowIcon(QIcon(str(ico)))
    if sys.platform == "win32":
        try:
            import ctypes
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("PiramalFoundation.ROPAAssistant")
        except Exception:  # noqa: BLE001
            pass

    if test:
        from ropa_tool.selftest import run
        return run(app, *test)

    def hook(exc_type, exc, tb):
        log.error("Unhandled error:\n%s", "".join(traceback.format_exception(exc_type, exc, tb)))
        try:
            QMessageBox.critical(None, APP_NAME, f"Something went wrong, but your work is saved.\n\n{exc}\n\nDetails are in the log (Help › Open log folder).")
        except Exception:  # noqa: BLE001
            pass
    sys.excepthook = hook
    w = MainWindow()
    w.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
