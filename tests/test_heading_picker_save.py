from PySide6.QtCore import QCoreApplication, QEvent, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QLineEdit, QWidget


def test_heading_picker_releases_save_pause_for_every_dismissal(main_window, qapp, monkeypatch):
    window = main_window
    window._toc_headings = [{"title": "Page A", "line": 1, "level": 1, "position": 0}]
    window._read_only = False
    window.autosave_timer.setInterval(60000)
    anchor = window.editor.mapToGlobal(window.editor.rect().center())

    for dismissal in ("hide", "close", "escape", "enter", "destroy"):
        window.autosave_timer.start()
        window._show_heading_picker_popup(anchor)
        popup = window._heading_picker
        assert window._heading_picker_is_open()
        assert not window.autosave_timer.isActive()
        if dismissal == "hide":
            popup.hide()  # Qt.Popup's click-outside dismissal is a hide.
        elif dismissal == "close":
            popup.close()
        elif dismissal in ("escape", "enter"):
            QTest.keyClick(popup.findChild(QLineEdit), Qt.Key_Escape if dismissal == "escape" else Qt.Key_Return)
        else:
            popup.deleteLater()
            QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
        assert not window._heading_picker_active
        assert not window._heading_picker_is_open()
        assert window.autosave_timer.isActive()

    # Destroying an old, dismissed picker must not unpause its replacement.
    window._show_heading_picker_popup(anchor)
    old = window._heading_picker
    window._show_heading_picker_popup(anchor)
    current = window._heading_picker
    old.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
    assert window._heading_picker is current
    assert window._heading_picker_is_open()
    current.close()

    # Also recover sessions whose flag was already stale before this fix.
    failures = []
    monkeypatch.setattr(window, "_report_save_failure", failures.append)
    window._merge_dialog_open = True
    for popup in (None, QWidget(window)):
        window._heading_picker = popup
        window._heading_picker_active = True
        window._save_current_file()
        assert not window._heading_picker_active
        assert failures[-1] == "Save is waiting for the open conflict dialog to be resolved."
    window._merge_dialog_open = False
    window.autosave_timer.stop()
