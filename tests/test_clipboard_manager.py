from PySide6.QtCore import QEvent, QMimeData, QPoint, QSettings, Qt
from PySide6.QtGui import QColor, QHelpEvent, QImage, QKeySequence, QTextDocumentFragment
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QToolTip

from sp.app.ui import clipboard_manager as manager, recording_hotkeys
from sp.app.ui.recording_hotkeys import native_hotkey, recording_bindings
from sp.app.ui.video_preferences import QMediaDevices, VideoPreferences


def _text_entry(text):
    mime = QMimeData()
    mime.setText(text)
    return manager.ClipboardEntry.capture(mime)


def test_clipboard_skips_unrecognized_data_and_labels_html():
    mime = QMimeData()
    mime.setData("application/x-opaque-data", b"unknown")
    assert manager.ClipboardEntry.capture(mime) is None

    mime.setHtml("<b>Rich text</b>")
    entry = manager.ClipboardEntry.capture(mime)
    assert entry.label == "Rich text"
    assert entry.make_mime().html() == "<b>Rich text</b>"

    mime = QMimeData()
    page_format = "application/x-stillpoint-page-copy"
    mime.setData(page_format, b'{"vault":"vault","path":"/Page"}')
    entry = manager.ClipboardEntry.capture(mime)
    assert entry.label == "StillPoint page or folder"
    assert entry.make_mime().data(page_format) == mime.data(page_format)


def test_pins_survive_eviction_and_reload_with_original_mime(tmp_path, qapp):
    history = manager.ClipboardHistory(tmp_path / "pins")
    mime = QMimeData()
    mime.setText("Rich text")
    mime.setHtml("<b>Rich text</b>")
    mime.setData("application/x-stillpoint-markdown", b"**Rich text**")
    image = QImage(100, 50, QImage.Format_RGB32)
    image.fill(QColor("blue"))
    mime.setImageData(image)
    entry = manager.ClipboardEntry.capture(mime)
    history.add(entry)
    history.set_pinned(entry, True)
    for index in range(17):
        history.add(_text_entry(str(index)))
    assert [clip.text for clip in history.entries] == [str(i) for i in range(16, 1, -1)] + ["Rich text"]

    restored = manager.ClipboardHistory(history.pin_directory)
    restored.load_pins()
    (pinned,) = restored.entries
    assert not pinned.preview().isNull()
    outgoing = pinned.make_mime()
    assert outgoing.text() == "Rich text"
    assert outgoing.html() == "<b>Rich text</b>"
    assert outgoing.data("application/x-stillpoint-markdown") == b"**Rich text**"
    assert outgoing.imageData().pixelColor(0, 0) == QColor("blue")

    history.set_pinned(entry, False)
    assert len(history.entries) == 15
    assert not list(history.pin_directory.glob("*.clip"))


def test_picker_filters_numeric_prefix_and_restores_with_keyboard(qtbot, qapp):
    history = manager.ClipboardHistory()
    for index in reversed(range(1, 16)):
        history.add(_text_entry(f"Clip {index}"))
    selected = []
    picker = manager.ClipboardPicker(history, selected.append)
    qtbot.addWidget(picker)
    bounds = qapp.primaryScreen().availableGeometry()
    picker.present(bounds.bottomRight(), vi_keys=True)
    qapp.processEvents()
    assert bounds.contains(picker.geometry())
    assert picker.rows.currentRow() == 0
    QTest.keyClick(picker.query, Qt.Key_K)
    assert picker.rows.currentRow() == 14
    QTest.keyClick(picker.query, Qt.Key_J)
    assert picker.rows.currentRow() == 0
    QTest.keyClicks(picker.query, "1")
    enabled = [i + 1 for i in range(15) if picker.rows.item(i).flags() & Qt.ItemIsEnabled]
    assert enabled == [1, 10, 11, 12, 13, 14, 15]
    QTest.keyClick(picker.query, Qt.Key_Up)
    assert picker.rows.currentRow() == 14
    QTest.keyClick(picker.query, Qt.Key_Return)
    assert [entry.text for entry in selected] == ["Clip 15"]
    assert not picker.isVisible()

    picker.present(bounds.topLeft(), vi_keys=False)
    QTest.keyClicks(picker.query, "15")
    assert picker.rows.currentRow() == 14
    QTest.keyClick(picker.query, Qt.Key_Escape)
    assert len(selected) == 1
    assert not picker.isVisible()


def test_picker_pin_hit_target_does_not_copy(qtbot, qapp):
    history = manager.ClipboardHistory()
    entry = _text_entry("Pin this")
    history.add(entry)
    history.add(_text_entry("More recent"))
    selected = []
    picker = manager.ClipboardPicker(history, selected.append)
    qtbot.addWidget(picker)
    picker.present(QPoint(100, 100), vi_keys=False)
    qapp.processEvents()
    item = picker.rows.item(1)
    target = picker.rows.pin_rect(picker.rows.visualItemRect(item)).center()
    QTest.mouseMove(picker.rows.viewport(), target)
    QTest.mouseClick(picker.rows.viewport(), Qt.LeftButton, pos=target)
    assert entry.pinned
    assert picker.isVisible()
    assert picker.rows.item(0).text() == "Pin this"
    target = picker.rows.pin_rect(picker.rows.visualItemRect(picker.rows.item(0))).center()
    QTest.mouseClick(picker.rows.viewport(), Qt.LeftButton, pos=target)
    assert not entry.pinned
    assert picker.rows.item(0).text() == "More recent"
    assert not selected


def test_picker_hover_previews_plain_text_and_keeps_the_pin_tooltip(qtbot, qapp, monkeypatch):
    history = manager.ClipboardHistory()
    text = "<sample>\n" + "A longer line for more context. " * 250
    entry = _text_entry(text)
    history.add(entry)
    history.set_pinned(entry, True)
    picker = manager.ClipboardPicker(history, lambda entry: None)
    qtbot.addWidget(picker)
    picker.present(QPoint(100, 100), vi_keys=False)
    tips = []
    monkeypatch.setattr(QToolTip, "showText", lambda _position, text, *_args: tips.append(text))
    viewport = picker.rows.viewport()
    row = picker.rows.visualItemRect(picker.rows.item(0))

    position = row.center()
    qapp.sendEvent(viewport, QHelpEvent(QEvent.ToolTip, position, viewport.mapToGlobal(position)))
    preview = QTextDocumentFragment.fromHtml(tips.pop()).toPlainText()
    assert preview.startswith("<sample>\nA longer line")
    assert len(preview) > 700
    assert preview.endswith("…")
    assert len(preview) < len(text)

    position = picker.rows.pin_rect(row).center()
    qapp.sendEvent(viewport, QHelpEvent(QEvent.ToolTip, position, viewport.mapToGlobal(position)))
    assert tips == ["Unpin"]


def test_buffer_preview_preserves_full_text_and_code_spacing():
    text = "<buffer> & text\n\n    indented = True\n" + "short line\n" * 20
    preview = QTextDocumentFragment.fromHtml(manager._text_preview_tooltip(text)).toPlainText()
    assert preview == text.rstrip("\n")

    text = "x" * 1200
    preview = QTextDocumentFragment.fromHtml(manager._text_preview_tooltip(text)).toPlainText()
    assert preview.replace("\n", "") == text
    assert not preview.endswith("…")


def test_buffer_preview_marks_line_and_character_limits():
    for text in ("line\n" * 100, "x" * 8000):
        preview = QTextDocumentFragment.fromHtml(manager._text_preview_tooltip(text)).toPlainText()
        assert preview.endswith("\n…")
        assert len(preview.splitlines()) <= 33
        assert len(preview) < len(text)


def test_picker_caps_pins_and_recent_clips_at_two_pages(qtbot):
    history = manager.ClipboardHistory()
    for number in range(16):
        entry = _text_entry(f"Pin {number}")
        history.add(entry)
        history.set_pinned(entry, True)
    for number in range(15):
        history.add(_text_entry(f"Recent {number}"))

    picker = manager.ClipboardPicker(history, lambda entry: None)
    qtbot.addWidget(picker)
    picker.present(QPoint(100, 100), vi_keys=False)
    assert picker.page_label.text() == "Page 1 of 2"
    assert [picker.rows.item(i).text() for i in range(15)] == [f"Pin {n}" for n in range(15, 0, -1)]
    picker.next.click()
    assert [picker.rows.item(i).text() for i in range(15)] == ["Pin 0"] + [f"Recent {n}" for n in range(14, 0, -1)]
    assert not picker.next.isEnabled()


def test_history_makes_room_for_new_copies_after_unpinning():
    history = manager.ClipboardHistory()
    for number in range(30):
        entry = _text_entry(f"Pin {number}")
        history.add(entry)
        history.set_pinned(entry, True)

    assert history.full_of_pins
    history.add(_text_entry("No free slot"))
    assert len(history.entries) == 30
    assert all(entry.pinned for entry in history.entries)
    history.set_pinned(history.entries[-1], False)
    history.add(_text_entry("New copy"))
    assert [entry.text for entry in history.entries if not entry.pinned] == ["New copy"]
    assert len(history.entries) == 30


def test_pins_saved_before_the_cap_return_when_a_slot_opens(tmp_path, monkeypatch):
    directory = tmp_path / "pins"
    with monkeypatch.context() as old_release:
        old_release.setattr(manager, "MAX_ENTRIES", 31)
        history = manager.ClipboardHistory(directory)
        for number in range(31):
            entry = _text_entry(f"Pin {number}")
            history.add(entry)
            history.set_pinned(entry, True)

    history = manager.ClipboardHistory(directory)
    history.load_pins()
    assert len(history.entries) == 30
    assert len(list(directory.glob("*.clip"))) == 31
    assert history.entries[-1].text == "Pin 1"
    history.set_pinned(history.entries[0], False)
    assert len(history.entries) == 30
    assert history.entries[-1].text == "Pin 0"
    assert all(entry.pinned for entry in history.entries)


def test_clipboard_manager_tracks_changes_without_readding_restored_items(qapp, monkeypatch, tmp_path):
    settings = QSettings(str(tmp_path / "preferences.ini"), QSettings.IniFormat)
    settings.setValue(manager.ENABLED_KEY, True)
    monkeypatch.setattr(manager.config, "GLOBAL_CONFIG", tmp_path / "preferences.json")
    monkeypatch.setattr(manager, "QSettings", lambda *args: settings)
    monkeypatch.setattr(recording_hotkeys.QGuiApplication, "platformName", lambda: "xcb")
    monkeypatch.setattr(recording_hotkeys.sys, "platform", "linux")

    class Backend:
        def __init__(self, callback, _parent, bindings):
            assert [(action, key) for action, key, _ in bindings] == [("clipboard_manager", "Ctrl+Shift+Z")]
            self.callback = callback

        def activate_window(self, _window):
            pass

        def close(self):
            pass

    monkeypatch.setattr(recording_hotkeys, "_X11Hotkeys", Backend)
    clipboard = qapp.clipboard()
    clipboard.clear()
    service = manager.ClipboardManager(qapp)
    try:
        service.refresh()
        clipboard.setText("First")
        clipboard.setText("Second")
        service._hotkeys._backend.callback("clipboard_manager")
        picker = service._picker
        assert picker.isVisible()
        QTest.keyClicks(picker.query, "2")
        QTest.keyClick(picker.query, Qt.Key_Return)
        assert clipboard.text() == "First"
        assert [item.text for item in service._history.entries] == ["Second", "First"]
        service.show_from_tray(QPoint(100, 100))
        assert picker.isVisible()
        pinned = service._history.entries[0]
        service._history.set_pinned(pinned, True)
        QTest.mouseClick(picker.clear_button, Qt.LeftButton)
        assert not clipboard.text()
        assert service._history.entries == [pinned]
        assert picker.rows.count() == 1
        assert picker.rows.item(0).text() == "Second"
        assert picker.isVisible()
        QTest.keyClick(picker.query, Qt.Key_Return)
        assert clipboard.text() == "Second"
        settings.setValue(manager.ENABLED_KEY, False)
        service.refresh()
        clipboard.setText("Ignored")
        assert not service._history.entries
    finally:
        service.close()
        service.deleteLater()


def test_video_preferences_save_all_three_global_hotkeys(qtbot, tmp_path, monkeypatch):
    monkeypatch.setattr(QMediaDevices, "audioInputs", lambda: [])
    settings = QSettings(str(tmp_path / "recording.ini"), QSettings.IniFormat)
    prefs = VideoPreferences(settings=settings)
    qtbot.addWidget(prefs)
    for action, sequence in {"start": "Ctrl+Shift+1", "pause": "", "stop": "F8"}.items():
        prefs.hotkeys[action].setKeySequence(QKeySequence(sequence))
    prefs.save()

    assert [(action, key) for action, key, _ in recording_bindings(("start",), settings)] == [
        ("start", native_hotkey("Ctrl+Shift+1"))
    ]
    assert [(action, key) for action, key, _ in recording_bindings(("pause", "stop"), settings)] == [("stop", "F8")]


def test_general_preferences_enable_and_configure_clipboard_picker(qtbot, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QDialog, QMessageBox
    from sp.app.ui import preferences_dialog, screen_capture, video_preferences

    settings = QSettings(str(tmp_path / "preferences.ini"), QSettings.IniFormat)
    for module in (manager, preferences_dialog, screen_capture, video_preferences):
        monkeypatch.setattr(module, "QSettings", lambda *args: settings)
    monkeypatch.setattr(manager.config, "GLOBAL_CONFIG", tmp_path / "preferences.json")
    monkeypatch.setattr(manager.config, "has_active_vault", lambda: False)
    monkeypatch.setattr(QMessageBox, "warning", lambda *args: None)
    monkeypatch.setattr(QMediaDevices, "audioInputs", lambda: [])

    dialog = preferences_dialog.PreferencesDialog()
    qtbot.addWidget(dialog)
    assert not dialog.clipboard_manager_checkbox.isChecked()
    assert dialog.clipboard_hotkey_edit.keySequence() == QKeySequence("Ctrl+Shift+Z")
    dialog.clipboard_manager_checkbox.setChecked(True)
    dialog.clipboard_hotkey_edit.setKeySequence(QKeySequence("F8"))
    dialog.accept()
    assert dialog.result() == QDialog.Accepted
    assert manager.clipboard_manager_enabled()
    assert manager.clipboard_manager_hotkey() == "F8"
