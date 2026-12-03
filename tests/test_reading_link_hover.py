import pytest
from PySide6.QtCore import QPoint
from PySide6.QtGui import QTextCursor
from PySide6.QtTest import QTest

from sp.app.ui.markdown_preview import MarkdownReadingView


def link_point(view):
    block = view.browser.document().begin()
    while block.isValid():
        iterator = block.begin()
        while not iterator.atEnd():
            fragment = iterator.fragment()
            if fragment.isValid() and fragment.charFormat().anchorHref():
                cursor = QTextCursor(view.browser.document())
                cursor.setPosition(fragment.position() + 1)
                return view.browser.cursorRect(cursor).center()
            iterator += 1
        block = block.next()
    raise AssertionError("No rendered link")


@pytest.mark.parametrize("source,target", [
    ("[Website](https://example.com/path?q=hello)", "https://example.com/path?q=hello"),
    ("[:Project:Design Notes|Design]", ":Project:Design Notes"),
])
def test_reading_hover_reports_destination_and_clears(qtbot, source, target):
    view = MarkdownReadingView()
    view.resize(600, 400)
    qtbot.addWidget(view)
    view.set_markdown(source)
    QTest.qWait(20)
    hovered = []
    view.linkHovered.connect(hovered.append)
    QTest.mouseMove(view.browser.viewport(), link_point(view))
    assert hovered[-1] == target
    QTest.mouseMove(view.browser.viewport(), QPoint(500, 250))
    assert hovered[-1] == ""


def test_main_reading_hover_updates_status_bar(main_window):
    window = main_window
    window.editor.set_markdown("[Website](https://example.com)")
    window._set_reading_view_enabled(True)
    QTest.qWait(20)
    QTest.mouseMove(window.reading_view.browser.viewport(), link_point(window.reading_view))
    assert window.statusBar().currentMessage() == "Link: https://example.com"
    QTest.mouseMove(window.reading_view.browser.viewport(), QPoint(500, 250))
    assert not window.statusBar().currentMessage().startswith("Link:")
