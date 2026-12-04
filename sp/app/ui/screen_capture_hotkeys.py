"""One configurable desktop capture shortcut per process."""
import weakref
from PySide6.QtCore import QCoreApplication, QSettings, QTimer, Qt
from PySide6.QtGui import QKeySequence
from PySide6.QtWidgets import QApplication
from .recording_hotkeys import RecordingStartShortcut, native_hotkey


CAPTURE_HOTKEY_KEY = "screenCapture/hotkey"


def capture_hotkey(settings=None):
    if settings is None:
        settings = QSettings("StillPoint", "StillPoint")
    # Existing settings store physical modifiers. Use Qt's spelling for display.
    return native_hotkey(settings.value(CAPTURE_HOTKEY_KEY, "Alt+Shift+S", type=str))


class CaptureShortcut(RecordingStartShortcut):
    def __init__(self, app):
        # Reuse window routing without registering the recording chord.
        super().__init__(app)
        self.hotkeys.activated.disconnect()
        self.hotkeys.activated.connect(self._activate)
        self.sequence = None

    def refresh(self):
        sequence = capture_hotkey()
        if sequence != self.sequence:
            self.hotkeys.close()
            self.sequence = sequence
            self.hotkeys._bindings = (("capture", native_hotkey(sequence), "Capture screen region"),) if sequence else ()
            if sequence:
                QTimer.singleShot(0, self.hotkeys.start)
        for window in self._live_windows():
            action = window._capture_region_action
            action.setShortcut(QKeySequence.fromString(sequence, QKeySequence.PortableText)
                               if "unavailable" in self.hotkeys.status.lower() else QKeySequence())
            action.setShortcutContext(Qt.ApplicationShortcut)

    def _status_changed(self, status):
        status = status.replace("Use the recording bar or tray.", "Use Capture Region in the command palette.")
        self.refresh()
        for window in self._live_windows():
            window._capture_region_action.setToolTip("Capture and annotate a screen region\n" + status)

    def _activate(self, action):
        if action != "capture" or QApplication.activeModalWidget() is not None:
            return
        target, global_only = self._capture_target(self._live_windows())
        if target is not None:
            target._capture_screen(global_only=global_only)


def register_capture_shortcut(window):
    app = QCoreApplication.instance()
    controller = getattr(app, "_stillpoint_capture_shortcut", None)
    if controller is None:
        controller = CaptureShortcut(app)
        app._stillpoint_capture_shortcut = controller
    if not any(ref() is window for ref in controller._windows):
        controller._windows.append(weakref.ref(window))
    controller._last_window = weakref.ref(window)
    controller.refresh()
