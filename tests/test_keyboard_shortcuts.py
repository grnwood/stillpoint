from PySide6.QtCore import QSettings, Qt
from PySide6.QtGui import QKeySequence, QTextTable, QTextCursor
from PySide6.QtWidgets import QApplication, QListWidget, QMainWindow, QTextBrowser
import pytest

from sp.app.ui import keyboard_shortcuts


def test_shortcut_search_filters_rows_and_categories_and_restores_all(qtbot):
    from sp.app.ui.keyboard_shortcuts_dialog import KeyboardShortcutsDialog
    window = QMainWindow()
    qtbot.addWidget(window)
    dialog = KeyboardShortcutsDialog(window, groups={
        "Pages": [("Save page", "Ctrl+S", ""), ("Open page", "Ctrl+O", "")],
        "Tasks": [("Complete task", "Space", "Space"), ("Task history", "h", "h")],
    })
    qtbot.addWidget(dialog)
    dialog.search_edit.setText("TASK complete")
    assert dialog.categories.count() == 1
    assert dialog.categories.item(0).text() == "Tasks"
    assert "Complete task" in dialog.browser.toPlainText()
    assert "Task history" not in dialog.browser.toPlainText()
    assert "Save page" not in dialog.browser.toPlainText()
    dialog.search_edit.setText("Space")
    assert "Complete task" in dialog.browser.toPlainText()
    dialog.search_edit.setText("<unmatched>")
    assert dialog.categories.count() == 0
    assert "No shortcuts match" in dialog.browser.toPlainText()
    dialog.search_edit.clear()
    assert dialog.categories.count() == 2
    assert "Save page" in dialog.browser.toPlainText()


@pytest.mark.parametrize("system,modifier,alternate", [("Darwin", "Cmd", "Option"), ("Windows", "Ctrl", "Alt"), ("Linux", "Ctrl", "Alt")])
def test_shortcut_hints_use_platform_names_without_changing_physical_control(monkeypatch, system, modifier, alternate):
    monkeypatch.setattr(keyboard_shortcuts.platform, "system", lambda: system)
    hint = keyboard_shortcuts.shortcut_hint
    assert hint("Ctrl-Enter saves") == f"{modifier}-Enter saves"
    assert hint("Ctrl/Cmd+Enter saves · Ctrl+Shift+S saves as") == f"{modifier}+Enter saves · {modifier}+Shift+S saves as"
    assert hint("Cmd/Ctrl+Alt+T") == f"{modifier}+{alternate}+T"
    assert hint("Control+Option+Space · Esc closes") == "Control+Option+Space · Esc closes"
    assert keyboard_shortcuts.shortcut_modifiers_label() == {
        "Darwin": "Cmd, Option, or Control", "Windows": "Ctrl, Alt, or Windows", "Linux": "Ctrl, Alt, or Super"
    }[system]


def test_vi_navigation_chord_uses_command_without_shift_on_macos(monkeypatch) -> None:
    monkeypatch.setattr(keyboard_shortcuts.platform, "system", lambda: "Darwin")

    assert keyboard_shortcuts.vi_navigation_sequences() == ("Meta+J", "Meta+K")
    assert keyboard_shortcuts.is_vi_navigation_chord(Qt.MetaModifier)
    # An incidental Shift (Windows/Linux muscle memory) is tolerated on macOS.
    assert keyboard_shortcuts.is_vi_navigation_chord(Qt.MetaModifier | Qt.ShiftModifier)
    # Physical Cmd (Qt.ControlModifier on macOS) must never match, to avoid
    # colliding with the Cmd+J "Jump to Page" shortcut.
    assert not keyboard_shortcuts.is_vi_navigation_chord(Qt.ControlModifier)


def test_vi_navigation_chord_uses_control_shift_on_windows_linux(monkeypatch) -> None:
    monkeypatch.setattr(keyboard_shortcuts.platform, "system", lambda: "Linux")

    assert keyboard_shortcuts.vi_navigation_sequences() == ("Ctrl+Shift+J", "Ctrl+Shift+K")
    assert keyboard_shortcuts.is_vi_navigation_chord(Qt.ControlModifier | Qt.ShiftModifier)
    assert not keyboard_shortcuts.is_vi_navigation_chord(Qt.MetaModifier)


def test_shortcut_window_reads_all_configured_global_keys_on_open(qtbot, monkeypatch, tmp_path):
    from sp.app import config
    from sp.app.ui import clipboard_manager, recording_hotkeys, screen_capture_hotkeys
    from sp.app.ui.keyboard_shortcuts_dialog import KeyboardShortcutsDialog

    settings = QSettings(str(tmp_path / "shortcuts.ini"), QSettings.IniFormat)
    for module in (clipboard_manager, recording_hotkeys, screen_capture_hotkeys):
        monkeypatch.setattr(module, "QSettings", lambda *args: settings)
    monkeypatch.setattr(config, "GLOBAL_CONFIG", tmp_path / "global.json")
    monkeypatch.setattr(recording_hotkeys.sys, "platform", "linux")
    settings.setValue(screen_capture_hotkeys.CAPTURE_HOTKEY_KEY, "Ctrl+Alt+G")
    settings.setValue("screenRecording/startHotkey", "F6")
    settings.setValue("screenRecording/pauseHotkey", "")
    settings.setValue("screenRecording/stopHotkey", "F8")
    settings.setValue(clipboard_manager.ENABLED_KEY, True)
    settings.setValue(clipboard_manager.HOTKEY_KEY, "F9")
    config.save_quick_capture_app_hotkey("F10")
    config.save_focus_stillpoint_hotkey("F11")
    config.save_audio_settings({"recording_hotkey": "F5"})
    window = QMainWindow()
    qtbot.addWidget(window)

    def global_rows():
        dialog = KeyboardShortcutsDialog(window)
        categories = dialog.findChild(QListWidget)
        browser = dialog.findChild(QTextBrowser)
        assert categories.item(0).text() == "Global shortcuts"
        display_category = next(row for row in range(categories.count()) if categories.item(row).text() == "Panels and display")
        assert "even when another app has focus" in browser.toPlainText()
        dialog.show()
        QApplication.processEvents()
        categories.setCurrentRow(display_category)
        assert browser.verticalScrollBar().value() > 0
        table = next(frame for frame in browser.document().rootFrame().childFrames() if isinstance(frame, QTextTable))

        def cell_text(row, column):
            cell = table.cellAt(row, column)
            cursor = cell.firstCursorPosition()
            cursor.setPosition(cell.lastCursorPosition().position(), QTextCursor.KeepAnchor)
            return cursor.selectedText()

        rows = {
            cell_text(row, 0): cell_text(row, 1)
            for row in range(1, table.rows())
        }
        dialog.deleteLater()
        return rows

    capture = QKeySequence.fromString("Ctrl+Alt+G", QKeySequence.PortableText).toString(QKeySequence.NativeText)
    assert global_rows() == {
        "Capture screen region": capture,
        "Record audio": "F5",
        "Start screen recording": "F6",
        "Pause/resume screen recording": "Disabled",
        "Stop screen recording and review": "F8",
        "Show clipboard history": "F9",
        "Open Quick Capture": "F10",
        "Focus StillPoint": "F11",
    }
    settings.setValue(clipboard_manager.ENABLED_KEY, False)
    settings.setValue(screen_capture_hotkeys.CAPTURE_HOTKEY_KEY, "")
    updated = global_rows()
    assert updated["Show clipboard history"] == updated["Capture screen region"] == "Disabled"
