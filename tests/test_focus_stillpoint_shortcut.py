from types import SimpleNamespace

import pytest
from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtGui import QKeySequence
from PySide6.QtWidgets import QDialog, QLineEdit, QMainWindow, QPlainTextEdit, QStackedWidget, QVBoxLayout

from sp.app import config
from sp.app.ui import quick_capture_shortcut as capture_module
from sp.app.ui.focus_stillpoint_shortcut import FocusStillpointShortcut
from sp.app.ui.quick_capture_shortcut import QuickCaptureShortcut, quick_capture_hotkey_error


@pytest.mark.parametrize("system,default", [("Darwin", "Meta+Shift+~"), ("Linux", "Ctrl+Shift+~"), ("Windows", "Ctrl+Shift+~")])
def test_focus_hotkey_default_persistence_and_disable(monkeypatch, tmp_path, system, default):
    monkeypatch.setattr(config, "GLOBAL_CONFIG", tmp_path / "preferences.json")
    monkeypatch.setattr(config.platform, "system", lambda: system)
    assert config.load_focus_stillpoint_hotkey() == default
    assert not quick_capture_hotkey_error(QKeySequence(default))
    config.save_focus_stillpoint_hotkey("F8")
    assert config.load_focus_stillpoint_hotkey() == "F8"
    config.save_focus_stillpoint_hotkey("")
    assert config.load_focus_stillpoint_hotkey() == ""


@pytest.fixture
def fake_registrations(monkeypatch, tmp_path, qapp):
    monkeypatch.setattr(config, "GLOBAL_CONFIG", tmp_path / "preferences.json")
    monkeypatch.setattr(qapp, "_stillpoint_windows", [], raising=False)
    instances = []

    class FakeHotkeys(QObject):
        activated = Signal(str)
        statusChanged = Signal(str)

        def __init__(self, parent, *, bindings, fallback):
            super().__init__(parent)
            self.bindings = bindings
            self.activation_token = ""
            self.closed = False
            self.activation_targets = []
            instances.append(self)

        def start(self):
            self.statusChanged.emit("Global shortcuts registered")

        def close(self):
            self.closed = True

        def activate_window(self, window):
            self.activation_targets.append(window)

    monkeypatch.setattr(capture_module, "RecordingHotkeys", FakeHotkeys)
    return instances


@pytest.mark.parametrize("system,platform", [("Darwin", "darwin"), ("Linux", "linux")])
def test_focus_registration_uses_physical_control_and_reconfigures(qapp, monkeypatch, fake_registrations, system, platform):
    monkeypatch.setattr(config.platform, "system", lambda: system)
    monkeypatch.setattr("sp.app.ui.recording_hotkeys.sys.platform", platform)
    controller = FocusStillpointShortcut(qapp)
    try:
        controller.refresh()
        first = fake_registrations[-1]
        assert first.bindings == (("focus_stillpoint", "Ctrl+Shift+~", "Focus StillPoint"),)
        config.save_focus_stillpoint_hotkey("F8")
        controller.refresh()
        assert first.closed
        assert fake_registrations[-1].bindings[0][:2] == ("focus_stillpoint", "F8")
        config.save_focus_stillpoint_hotkey("")
        controller.refresh()
        assert controller._hotkeys is None
        assert not controller._lock.isLocked()
    finally:
        controller.close()
        controller.deleteLater()


def test_focus_has_one_process_owner_and_separate_capture_lock(qapp, fake_registrations):
    first, second = FocusStillpointShortcut(qapp), FocusStillpointShortcut(qapp)
    capture = QuickCaptureShortcut(qapp)
    try:
        first.refresh()
        second.refresh()
        capture.refresh()
        assert first._hotkeys is not None
        assert second._hotkeys is None
        assert capture._hotkeys is not None
        first.close()
        second.refresh()
        assert second._hotkeys is not None
    finally:
        for controller in (first, second, capture):
            controller.close()
            controller.deleteLater()


@pytest.mark.parametrize("mode", ["edit", "reading"])
@pytest.mark.parametrize("state", ["minimized", "hidden"])
def test_global_focus_restores_window_and_focuses_editor(qapp, qtbot, monkeypatch, fake_registrations, mode, state):
    window = QMainWindow()
    stack = QStackedWidget()
    window.editor = QPlainTextEdit()
    reader = QPlainTextEdit()
    stack.addWidget(window.editor)
    stack.addWidget(reader)
    window.setCentralWidget(stack)
    window._reading_view_enabled = mode == "reading"
    window.reading_view = SimpleNamespace(focus_reader=lambda: reader.setFocus())
    stack.setCurrentWidget(reader if mode == "reading" else window.editor)
    qtbot.addWidget(window)
    if state == "minimized":
        window.showMinimized()
    else:
        window.hide()
    qapp.processEvents()
    controller = FocusStillpointShortcut(qapp)
    monkeypatch.setattr(controller, "_window", lambda: window)
    try:
        controller.refresh()
        controller._hotkeys.activated.emit("focus_stillpoint")
        qapp.processEvents()
        assert window.isVisible()
        assert not window.isMinimized()
        assert controller._hotkeys.activation_targets == [window]
        assert (reader if mode == "reading" else window.editor).hasFocus()
    finally:
        controller.close()
        controller.deleteLater()


def test_quick_capture_still_routes_activation_to_capture(qapp, monkeypatch, fake_registrations):
    captured = []
    window = SimpleNamespace(_show_quick_capture_overlay=lambda: captured.append(True))
    controller = QuickCaptureShortcut(qapp)
    try:
        controller.refresh()
        monkeypatch.setattr(controller, "_window", lambda: window)
        controller._hotkeys.activated.emit("quick_capture")
        assert captured == [True]
    finally:
        controller.close()
        controller.deleteLater()


def test_focus_hotkey_preserves_an_open_modal_dialog(qapp, qtbot, monkeypatch, fake_registrations):
    window = QMainWindow()
    window.editor = QPlainTextEdit()
    window.setCentralWidget(window.editor)
    qtbot.addWidget(window)
    modal = QDialog(window)
    modal.setModal(True)
    field = QLineEdit()
    QVBoxLayout(modal).addWidget(field)
    qtbot.addWidget(modal)
    field.setFocus()
    controller = FocusStillpointShortcut(qapp)
    monkeypatch.setattr(controller, "_window", lambda: window)
    try:
        controller.refresh()
        controller._hotkeys.activated.emit("focus_stillpoint")
        qapp.processEvents()
        assert modal.isVisible()
        assert modal.isActiveWindow()
        assert controller._hotkeys.activation_targets == [modal]
        assert field.hasFocus()
        assert not window.editor.hasFocus()
    finally:
        modal.reject()
        controller.close()
        controller.deleteLater()
