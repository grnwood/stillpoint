"""Enter activates image rows through the shared Markdown editor."""
import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QImage, QTextCursor, QTextImageFormat
from PySide6.QtTest import QTest

from sp.app.ui.markdown_editor import MarkdownEditor


def _insert_image(editor, path):
    cursor = QTextCursor(editor.document())
    fmt = QTextImageFormat()
    fmt.setName(str(path))
    cursor.insertImage(fmt)
    editor.setTextCursor(cursor)


@pytest.mark.parametrize("mode", ["normal", "vi_navigation", "vi_insert", "read_only"])
@pytest.mark.parametrize("key", [Qt.Key_Return, Qt.Key_Enter])
def test_enter_image_row_opens_editor_without_changing_document(qtbot, tmp_path, monkeypatch, mode, key):
    path = tmp_path / "photo.png"
    image = QImage(40, 30, QImage.Format_RGB32)
    image.fill(Qt.blue)
    assert image.save(str(path))
    editor = MarkdownEditor()
    qtbot.addWidget(editor)
    if mode.startswith("vi"):
        editor.set_vi_mode_enabled(True)
        if mode == "vi_insert":
            editor._enter_vi_insert_mode()
    if mode == "read_only":
        editor.set_read_only_mode(True)
    _insert_image(editor, path)
    before = editor.toPlainText()
    calls = []
    monkeypatch.setattr(editor, "_open_image_editor", lambda *args: calls.append(args))
    QTest.keyClick(editor, key)
    assert calls == [(path, str(path))]
    assert editor.toPlainText() == before


def test_enter_text_block_still_inserts_newline(qtbot):
    editor = MarkdownEditor()
    qtbot.addWidget(editor)
    editor.setPlainText("ordinary text")
    cursor = editor.textCursor()
    cursor.movePosition(QTextCursor.End)
    editor.setTextCursor(cursor)
    QTest.keyClick(editor, Qt.Key_Return)
    assert editor.toPlainText() == "ordinary text\n"


def test_folder_navigator_enter_on_image_uses_existing_image_editor(qtbot, tmp_path, monkeypatch):
    from pathlib import Path
    from sp.app.folder_navigator.window import Window
    from sp.app.ui.markdown_editor import IMAGE_PROP_ORIGINAL

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    page = tmp_path / "note.md"
    page.write_text("# Note\n")
    path = tmp_path / "photo.png"
    image = QImage(40, 30, QImage.Format_RGB32)
    image.fill(Qt.blue)
    assert image.save(str(path))
    window = Window(tmp_path)
    qtbot.addWidget(window)
    monkeypatch.setattr(window, "_review_dirty", lambda tabs: True)
    try:
        window.open_file(page)
        editor = window.active_tab().editor
        cursor = QTextCursor(editor.document())
        fmt = QTextImageFormat()
        fmt.setName(str(path))
        fmt.setProperty(IMAGE_PROP_ORIGINAL, "photo.png")
        cursor.insertImage(fmt)
        editor.setTextCursor(cursor)
        calls = []
        monkeypatch.setattr(editor, "_open_image_editor", lambda *args: calls.append(args))
        QTest.keyClick(editor, Qt.Key_Return)
        assert calls == [(path, "photo.png")]
    finally:
        window.close()
