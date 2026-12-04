"""One configurable global shortcut that brings a StillPoint editor forward."""
from PySide6.QtCore import QTimer, Qt
from PySide6.QtWidgets import QApplication

from sp.app import config
from .application_activation import activate_application
from .quick_capture_shortcut import QuickCaptureShortcut


class FocusStillpointShortcut(QuickCaptureShortcut):
    action_name = "focus_stillpoint"
    label = "Focus StillPoint"
    description = "Focus StillPoint"
    lock_name = ".stillpoint-focus.lock"
    fallback = "Select StillPoint from the taskbar or Dock."

    def _load_sequence(self):
        return config.load_focus_stillpoint_hotkey()

    def _present(self, window):
        window.setWindowState(window.windowState() & ~Qt.WindowMinimized)
        window.show()
        activate_application()
        target = QApplication.activeModalWidget() or window
        target.raise_()
        target.activateWindow()
        handle = target.windowHandle()
        if handle is not None:
            handle.requestActivate()
        QApplication.setActiveWindow(target)
        self._hotkeys.activate_window(target)
        if target is window:
            self._focus_editor(window)
            QTimer.singleShot(0, window, lambda: self._focus_editor(window))

    @staticmethod
    def _focus_editor(window):
        if not window.isVisible() or QApplication.activeModalWidget() is not None:
            return
        if getattr(window, "_reading_view_enabled", False):
            window.reading_view.focus_reader()
        else:
            window.editor.setFocus(Qt.ActiveWindowFocusReason)

    def _status(self, status):
        self.status = status
        window = self._window()
        if window is not None and window.isActiveWindow() and (
                "unavailable" in status.lower() or "revoked" in status.lower()):
            window.statusBar().showMessage(status, 8000)
