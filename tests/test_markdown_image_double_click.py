"""Image activation through real viewport mouse events in both Markdown hosts."""
import pytest
from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QImage, QTextCursor
from PySide6.QtTest import QTest

from sp.app.ui.markdown_editor import IMAGE_PROP_ORIGINAL, MarkdownEditor
from sp.app.ui.markdown_preview import MarkdownReadingView


@pytest.fixture(params=["stillpoint", "folder_navigator"])
def markdown_host(request, qtbot, tmp_path, monkeypatch):
    from sp.app import config

    monkeypatch.setenv("SP_POST_LOAD_PAINT_GUARD_MS", "0")
    monkeypatch.setattr(config, "GLOBAL_CONFIG", tmp_path / "preferences.json")
    path = tmp_path / "photo.png"
    image = QImage(360, 80, QImage.Format_RGB32)
    image.fill(Qt.blue)
    assert image.save(str(path))
    source = "Before\n\n" * 18 + "![photo](photo.png)\n\n" + "After\n\n" * 25
    page = tmp_path / "note.md"
    page.write_text(source)
    if request.param == "folder_navigator":
        from sp.app.folder_navigator.core import read_text
        from sp.app.folder_navigator.window import Tab

        host = Tab(page, read_text(page), markdown=True, root=tmp_path)
        editor = host.editor
        reader = host.reading_view
    else:
        host = editor = MarkdownEditor()
        editor.set_context(tmp_path, "/note.md")
        reader = MarkdownReadingView()
        qtbot.addWidget(reader)
    qtbot.addWidget(host)
    host.resize(640, 400)
    host.show()
    editor.set_markdown(source)
    QTest.qWait(100)
    assert editor._find_image_by_name(str(path)) is not None
    yield host, editor, reader, path, source


def _image_point(editor, path):
    cursor, fmt = editor._find_image_by_name(str(path))
    bounds = editor.document().documentLayout().blockBoundingRect(cursor.block())
    editor.verticalScrollBar().setValue(round(bounds.top()) - 35)
    rect = editor.cursorRect(cursor)
    return QPoint(rect.left() + 250, rect.top() + 20), str(fmt.property(IMAGE_PROP_ORIGINAL) or fmt.name())


def test_double_click_retains_image_from_first_click_while_viewport_centers(markdown_host, monkeypatch):
    _, editor, _, path, _ = markdown_host
    point, original = _image_point(editor, path)
    image_cursor, _ = editor._image_at_position(point)
    assert image_cursor.position() == editor._find_image_by_name(str(path))[0].position()
    assert not image_cursor.hasSelection()  # Image context-menu OCR uses this position.
    calls = []
    monkeypatch.setattr(editor, "_open_image_editor", lambda *args: calls.append(args))
    before = editor.to_markdown()
    QTest.mouseClick(editor.viewport(), Qt.LeftButton, pos=point)
    animation = editor._cursor_scroll_animation
    assert animation is not None
    # Advance the real centering animation between the two clicks. The image
    # moves away from the pointer before Qt delivers its double-click event.
    target = int(animation.endValue())
    editor._stop_cursor_scroll_animation()
    editor.verticalScrollBar().setValue(target)
    assert editor._image_at_position(point) is None
    QTest.mouseDClick(editor.viewport(), Qt.LeftButton, pos=point)
    assert calls == [(path, original)]
    assert editor.to_markdown() == before


def test_double_click_beside_image_does_not_open_nearest_image(markdown_host, monkeypatch):
    _, editor, _, path, _ = markdown_host
    point, _ = _image_point(editor, path)
    calls = []
    monkeypatch.setattr(editor, "_open_image_editor", lambda *args: calls.append(args))
    QTest.mouseDClick(editor.viewport(), Qt.LeftButton, pos=point + QPoint(150, 0))
    assert calls == []


def test_double_click_reading_image_after_scroll_opens_image_editor(markdown_host, monkeypatch):
    host, editor, reader, path, source = markdown_host
    if host is editor:
        host.hide()
        reader.resize(640, 400)
        reader.match_editor_layout(editor)
        reader.set_markdown(source, base_directory=path.parent)
        reader.show()
    else:
        host.set_reading_view(True)
    QTest.qWait(150)
    assert reader._image_layout
    browser = reader.browser
    position = next(iter(reader._image_layout))
    cursor = QTextCursor(browser.document())
    cursor.setPosition(position)
    bounds = browser.document().documentLayout().blockBoundingRect(cursor.block())
    browser.verticalScrollBar().setValue(round(bounds.top()) - 35)
    rect = browser.cursorRect(cursor)
    point = QPoint(rect.left() + 250, rect.top() + 20)
    calls = []
    monkeypatch.setattr(editor, "_open_image_editor", lambda *args: calls.append(args))
    QTest.mouseClick(browser.viewport(), Qt.LeftButton, pos=point)
    QTest.mouseDClick(browser.viewport(), Qt.LeftButton, pos=point)
    assert len(calls) == 1
    assert calls[0][0] == path
