import warnings

from PySide6.QtGui import QCloseEvent


def test_repeated_close_disconnects_only_the_window_focus_handler(main_window, monkeypatch):
    editor = main_window.editor
    notifications = []
    editor.focusLost.connect(lambda: notifications.append(True))

    with warnings.catch_warnings(record=True) as emitted:
        warnings.simplefilter("always", RuntimeWarning)
        assert main_window.close()
        event = QCloseEvent()
        main_window.closeEvent(event)
        assert event.isAccepted()

    assert not any("focusLost()" in str(warning.message) for warning in emitted)
    saves = []
    monkeypatch.setattr(main_window, "_remember_history_cursor", lambda: saves.append(True))
    notifications.clear()
    editor.focusLost.emit()
    assert notifications == [True]
    assert not saves
