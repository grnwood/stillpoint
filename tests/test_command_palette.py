import pytest
from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QAction
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog, QLineEdit, QVBoxLayout, QWidget

from sp.app.ui.main_window import MenuCommandBar
from sp.app.ui.markdown_editor import MarkdownEditor
from sp.app.ui.jump_dialog import JumpToPageDialog
from sp.app.ui.picker_dialog import PickerDialog


@pytest.mark.parametrize("kind", ["dialog", "popup"])
@pytest.mark.parametrize("activation", ["keyboard", "mouse"])
def test_palette_dismisses_before_opening_any_command_ui(qtbot, qapp, kind, activation):
    host = QWidget()
    qtbot.addWidget(host)
    host.activateWindow()
    bar = MenuCommandBar(host)
    action = QAction("Open destination", host)
    context, observed, events = {}, {}, []

    def closed():
        events.append("closed")
        context.clear()

    def launch():
        events.append("command")
        observed["hidden_before_command"] = not bar.isVisible()
        observed["context"] = context.get("selection")
        target = QDialog(host) if kind == "dialog" else PickerDialog(host)
        target.setWindowTitle("Destination")
        field = QLineEdit()
        QVBoxLayout(target).addWidget(field)

        def operate():
            observed["hidden_while_open"] = not bar.isVisible()
            observed["palette_not_active_popup"] = QApplication.activePopupWidget() is not bar
            QTest.keyClicks(field, "destination")
            observed["input"] = field.text()
            target.accept()

        QTimer.singleShot(0, target, operate)
        target.exec()
        target.deleteLater()
        events.append("command finished")

    action.triggered.connect(launch)
    bar.actionTriggered.connect(lambda selected: selected.trigger())
    bar.closed.connect(closed)
    bar.open([("Tools / Open destination", action)])
    qapp.processEvents()
    assert bar.isVisible()
    context["selection"] = "Keep the selected text until the command uses it"
    events.clear()
    if activation == "keyboard":
        QTest.keyClick(bar._search, Qt.Key_Return)
    else:
        item = bar._list.item(0)
        QTest.mouseClick(bar._list.viewport(), Qt.LeftButton, pos=bar._list.visualItemRect(item).center())
    assert observed == {
        "hidden_before_command": True,
        "hidden_while_open": True,
        "palette_not_active_popup": True,
        "context": "Keep the selected text until the command uses it",
        "input": "destination",
    }
    assert events.index("command") < events.index("command finished") < events.index("closed")
    assert context == {}


def test_move_text_palette_opens_picker_and_preserves_editor_selection(qtbot, qapp, monkeypatch):
    monkeypatch.setattr("sp.app.ui.jump_dialog.config.search_pages", lambda query: [
        {"path": "/Target/Target.md", "title": "Target"},
    ])
    monkeypatch.setattr("sp.app.ui.markdown_editor.config.load_prefer_short_links", lambda: False)
    host = QWidget()
    editor = MarkdownEditor(host)
    QVBoxLayout(host).addWidget(editor)
    qtbot.addWidget(host)
    host.activateWindow()
    editor.set_context(None, "/Source/Source.md")
    editor.setPlainText("Hello world")
    cursor = editor.textCursor()
    cursor.setPosition(6)
    cursor.setPosition(11, cursor.MoveMode.KeepAnchor)
    editor.setTextCursor(cursor)
    moved, observed = [], {}
    editor.set_move_text_callback(lambda path, text: moved.append((path, text)) or True)
    bar = MenuCommandBar(host)
    action = QAction("Move Text…", host)

    def move_text():
        observed["hidden_before_command"] = not bar.isVisible()
        editor._move_text_via_jump_dialog()

    action.triggered.connect(move_text)
    bar.actionTriggered.connect(lambda selected: selected.trigger())
    bar.open([("Tools / Move Text…", action)], query="move text")
    qapp.processEvents()

    def operate():
        picker = next((widget for widget in QApplication.topLevelWidgets()
                       if isinstance(widget, JumpToPageDialog) and widget.isVisible()), None)
        observed["picker_open"] = picker is not None
        if picker is not None:
            observed["hidden_while_open"] = not bar.isVisible()
            picker.list_widget.setCurrentRow(0)
            QTest.keyClick(picker.search, Qt.Key_Return)

    timeout = QTimer(host)
    timeout.setSingleShot(True)
    timeout.timeout.connect(lambda: [widget.reject() for widget in QApplication.topLevelWidgets()
                                    if isinstance(widget, JumpToPageDialog) and widget.isVisible()])
    timeout.start(2000)
    QTimer.singleShot(20, host, operate)
    QTest.keyClick(bar._search, Qt.Key_Return)
    timeout.stop()
    assert observed == {"hidden_before_command": True, "picker_open": True, "hidden_while_open": True}
    assert moved == [("/Target/Target.md", "world")]
    assert "world" not in editor.to_markdown()
