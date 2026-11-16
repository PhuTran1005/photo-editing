"""QApplication bootstrap."""

from __future__ import annotations

import os
import sys

from PySide6.QtCore import QEvent, QObject, Qt, QTimer
from PySide6.QtGui import QGuiApplication, QIcon
from PySide6.QtWidgets import QApplication

from . import APP_NAME, ORG_NAME, __version__, netguard


class _FileOpenFilter(QObject):
    """macOS: photos dropped on the Dock icon or opened with the app arrive as FileOpen events.

    They are never handled while a dialog is open (that would swap the session under it); the latest one
    waits until the dialog closes."""

    def __init__(self, window):
        super().__init__()
        self.window = window
        self.pending: str | None = None
        self.timer = QTimer(self)
        self.timer.setInterval(400)
        self.timer.timeout.connect(self._try_pending)

    def eventFilter(self, obj, ev):
        if ev.type() == QEvent.FileOpen and ev.file():
            self.pending = ev.file()
            self._try_pending()
            return True
        return False

    def _try_pending(self):
        if not self.pending:
            self.timer.stop()
            return
        if QApplication.activeModalWidget() is not None or self.window.editor.busy:
            self.timer.start()
            return
        path, self.pending = self.pending, None
        self.timer.stop()
        self.window.import_photo(path)


def binding_refcount_bug() -> bool:
    """Detect PySide6 builds that drop a reference to None on every void call (seen in 6.12.0).

    Harmless on Python 3.12+, where None is immortal; on older Pythons it aborts the app after a few
    minutes of painting, so we refuse to start with a clear message instead."""
    if sys.version_info >= (3, 12):
        return False
    from PySide6.QtGui import QImage, QPainter

    img = QImage(4, 4, QImage.Format_ARGB32_Premultiplied)
    painter = QPainter(img)
    before = sys.getrefcount(None)
    for _ in range(200):
        painter.setRenderHint(QPainter.Antialiasing)
    after = sys.getrefcount(None)
    painter.end()
    return before - after > 100


def _snapshot(window, path: str) -> None:
    from PySide6.QtGui import QPainter

    pm = window.grab()
    modal = QApplication.activeModalWidget()
    if modal is not None and modal is not window:
        painter = QPainter(pm)
        painter.drawPixmap(0, 0, modal.grab())
        painter.end()
    pm.save(path)
    window.ctx.engine.shutdown()
    os._exit(0)


def run(argv: list[str]) -> int:
    netguard.install("ui")
    QGuiApplication.setHighDpiScaleFactorRoundingPolicy(Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)
    QApplication.setApplicationName(APP_NAME)
    QApplication.setApplicationDisplayName(APP_NAME)
    QApplication.setOrganizationName(ORG_NAME)
    QApplication.setApplicationVersion(__version__)
    app = QApplication(argv)
    app.setStyle("Fusion")
    if binding_refcount_bug():
        from PySide6 import QtCore
        from PySide6.QtWidgets import QMessageBox

        QMessageBox.critical(None, APP_NAME, f"This PySide6 build ({QtCore.__version__}) has a known memory bug "
                             f"with Python {sys.version.split()[0]} that would crash the app.\n\n"
                             "Fix: run ./setup_mac.sh again (it installs a compatible PySide6), or use Python 3.12+.")
        return 1

    from .config import SettingsStore
    from .context import AppContext
    from .ui import icons
    from .ui.main_window import MainWindow
    from .ui.theme import ThemeManager

    app.setWindowIcon(QIcon(icons.app_icon_pixmap(512)))
    settings = SettingsStore()
    theme = ThemeManager(app)
    theme.reduce_motion_pref = settings.data.reduce_motion
    theme.apply(settings.data.theme)
    ctx = AppContext(settings)
    window = MainWindow(ctx)
    file_filter = _FileOpenFilter(window)
    app.installEventFilter(file_filter)
    window.show()
    window.raise_()
    QTimer.singleShot(350, window.first_run)
    snapshot = os.environ.get("LPS_SNAPSHOT")       # test hook: save what a user would see, then quit
    if snapshot:
        QTimer.singleShot(int(os.environ.get("LPS_SNAPSHOT_DELAY", "4000")), lambda: _snapshot(window, snapshot))
    paths = [a for a in argv[1:] if not a.startswith("-") and os.path.isfile(a)]
    if paths:
        window.import_photo(paths[0])
    if settings.load_error:
        window.toast.show_message(settings.load_error, "alert")
    return app.exec()


if __name__ == "__main__":  # pragma: no cover
    sys.exit(run(sys.argv))
