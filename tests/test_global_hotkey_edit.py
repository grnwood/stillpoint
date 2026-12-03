import pytest
from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QKeyEvent, QKeySequence
from PySide6.QtWidgets import QApplication, QLineEdit

from sp.app.ui import global_hotkey_edit
from sp.app.ui.global_hotkey_edit import GlobalHotkeyEdit
from sp.app.ui.quick_capture_shortcut import quick_capture_hotkey_error


@pytest.mark.parametrize("internal", [False, True])
@pytest.mark.parametrize("native_key,qt_key,expected", [(45, Qt.Key_Dead_Tilde, "N"), (0, Qt.Key_Aring, "A"), (1, ord("ß"), "S")])
@pytest.mark.parametrize("command", [Qt.ControlModifier, Qt.MetaModifier])
def test_option_letter_records_physical_key_on_mac(qtbot, monkeypatch, internal, native_key, qt_key, expected, command):
    monkeypatch.setattr(global_hotkey_edit.sys, "platform", "darwin")
    editor = GlobalHotkeyEdit()
    qtbot.addWidget(editor)
    target = editor.findChild(QLineEdit) if internal else editor
    modifiers = command | Qt.AltModifier | Qt.ShiftModifier
    for event_type in (QEvent.KeyPress, QEvent.KeyRelease):
        event = QKeyEvent(event_type, qt_key, modifiers, 0, native_key, 0xA0000, "˜")
        QApplication.sendEvent(target, event)
    keys = editor.keySequence()
    assert keys[0].key() == ord(expected)
    assert keys[0].keyboardModifiers() == modifiers
    assert not quick_capture_hotkey_error(keys)
    saved = keys.toString(QKeySequence.PortableText)
    assert QKeySequence.fromString(saved, QKeySequence.PortableText) == keys


def test_non_mac_and_synthetic_events_keep_qt_key(qtbot, monkeypatch):
    event = QKeyEvent(QEvent.KeyPress, Qt.Key_AsciiTilde, Qt.AltModifier, 0, 45, 1, "~")
    monkeypatch.setattr(global_hotkey_edit.sys, "platform", "linux")
    assert global_hotkey_edit._physical_option_event(event) is event
    monkeypatch.setattr(global_hotkey_edit.sys, "platform", "darwin")
    synthetic = QKeyEvent(QEvent.KeyPress, Qt.Key_N, Qt.AltModifier, "n")
    assert global_hotkey_edit._physical_option_event(synthetic) is synthetic


def test_focus_hotkey_records_control_shift_tilde(qtbot):
    editor = GlobalHotkeyEdit()
    qtbot.addWidget(editor)
    modifiers = Qt.MetaModifier | Qt.ShiftModifier
    for kind in (QEvent.KeyPress, QEvent.KeyRelease):
        QApplication.sendEvent(editor, QKeyEvent(kind, Qt.Key_AsciiTilde, modifiers, "~"))
    keys = editor.keySequence()
    assert keys[0].key() == Qt.Key_AsciiTilde
    assert keys[0].keyboardModifiers() & Qt.MetaModifier
    assert not quick_capture_hotkey_error(keys)
