"""Desktop recorders with their own macOS application/window identity."""
from types import SimpleNamespace

from PySide6.QtCore import QPoint, QTimer
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QApplication

from .quick_capture_companion import QuickCaptureCompanion, QuickCaptureHost
from .screen_capture_companion import ScreenCaptureCompanion
from .ui.capture_focus import capture_focus_restore


def present_recorder(owner, kind, *, auto_start, anchor):
    app = QApplication.instance()
    attribute = f"_stillpoint_desktop_{kind}_recorder"
    companion = getattr(app, attribute, None)
    if companion is None or companion._exited:
        companion = RecorderCompanion(owner, kind, anchor, auto_start)
        setattr(app, attribute, companion)
        def clear():
            if getattr(app, attribute, None) is companion:
                setattr(app, attribute, None)
        companion.exited.connect(clear)
    if companion.channel is not None:
        companion.channel.send(dict(type="present", auto_start=auto_start))
    else:
        companion.present()
    return companion


class RecorderCompanion(ScreenCaptureCompanion):
    def __init__(self, owner, kind, anchor, auto_start):
        self._restore_focus = capture_focus_restore()
        self._state = "starting"
        self.recorder = SimpleNamespace(state="starting")
        state = dict(kind=kind, anchor=[anchor.x(), anchor.y()], auto_start=auto_start)
        QuickCaptureCompanion.__init__(self, owner, state, capture=lambda: None,
            undo=lambda: None, open_capture=lambda: None, select_vault=lambda: None, _kind="recorder")
        self._label = "Desktop recorder"
        self.callbacks = {}
        self.process.started.connect(self._remember_process)

    def _message(self, message):
        if message.get("type") == "recording_state":
            self._state = self.recorder.state = message["state"]
        else:
            super()._message(message)


class RecorderHost(QuickCaptureHost):
    def build(self, state):
        from .ui.diagram_editor_icons import configure_diagram_editor_application
        from .ui.theme import apply_qt_palette
        apply_qt_palette(self.app)
        configure_diagram_editor_application(self.app, "recorder")
        self.kind = state["kind"]
        anchor = QPoint(*state["anchor"])
        if self.kind == "screen":
            from .ui.screen_record_dialog import ScreenRecordDialog
            self.window = ScreenRecordDialog(None, "", None, launch_position=anchor)
        else:
            from .ui.voice_note_dialog import VoiceNoteDialog
            self.window = VoiceNoteDialog(None, "", None)
        self.window.finished.connect(lambda _result: self._closed())
        screen = QGuiApplication.screenAt(anchor) or QGuiApplication.primaryScreen()
        if screen is not None:
            self.window.setScreen(screen)
            bounds = screen.availableGeometry()
            self.window.resize(min(self.window.width(), bounds.width()),
                               min(self.window.height(), bounds.height()))
            self.window.move(bounds.center() - self.window.rect().center())
        self._present()
        self._state_timer = QTimer(self, interval=100)
        self._state_timer.timeout.connect(self._report_state)
        self._state_timer.start()
        self.channel.send(dict(type="ready"))
        if state["auto_start"]:
            QTimer.singleShot(0, self.window, self.window._record)

    def _report_state(self):
        state = self.window._state if self.kind == "screen" else self.window.recorder.state
        self.channel.send(dict(type="recording_state", state=state))

    def _present(self):
        from .ui.application_activation import activate_application
        self.window.show()
        self.window.raise_()
        self.window.activateWindow()
        activate_application()

    def message(self, message):
        if message.get("type") == "present" and self.window is not None:
            self._present()
            idle = self.window._state == "idle" if self.kind == "screen" else self.window.recorder.state == "idle"
            if message.get("auto_start") and idle:
                QTimer.singleShot(0, self.window, self.window._record)
        else:
            super().message(message)
