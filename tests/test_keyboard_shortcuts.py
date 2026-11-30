from PySide6.QtCore import Qt
import pytest

from sp.app.ui import keyboard_shortcuts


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
