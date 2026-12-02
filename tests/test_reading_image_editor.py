from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QImage, QTextCursor
from PySide6.QtTest import QTest

from sp.app.ui.markdown_editor import MarkdownEditor
from sp.app.ui.markdown_preview import MarkdownReadingView


def test_double_click_reading_image_opens_editor(qtbot, tmp_path, monkeypatch):
    image = QImage(160, 90, QImage.Format_RGB32)
    image.fill(Qt.blue)
    path = tmp_path / "photo.png"
    assert image.save(str(path))
    editor = MarkdownEditor()
    editor.set_context(str(tmp_path), "/note.md")
    qtbot.addWidget(editor)
    view = MarkdownReadingView()
    view.resize(600, 400)
    qtbot.addWidget(view)
    view.match_editor_layout(editor)
    view.set_markdown("![photo](photo.png)\n\nSome text", base_directory=tmp_path)
    QTest.qWait(50)
    calls = []
    monkeypatch.setattr(editor, "_open_image_editor", lambda *args: calls.append(args))
    document = view.browser.document()
    position = next(iter(view._image_layout))
    cursor = QTextCursor(document)
    cursor.setPosition(position)
    rect = view.browser.cursorRect(cursor)
    point = QPoint(rect.left() + 30, rect.top() + 20)
    QTest.mouseDClick(view.browser.viewport(), Qt.LeftButton, pos=point)
    assert calls == [(path, "photo.png")]
    assert view.browser.isReadOnly()
    # Double-clicking ordinary text should retain normal reader selection.
    calls.clear()
    cursor.setPosition(document.characterCount() - 2)
    point = view.browser.cursorRect(cursor).center()
    QTest.mouseDClick(view.browser.viewport(), Qt.LeftButton, pos=point)
    assert calls == []
