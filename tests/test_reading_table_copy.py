from PySide6.QtCore import Qt
from PySide6.QtGui import QContextMenuEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMenu

from sp.app.ui.markdown_preview import MarkdownReadingView


def test_inline_table_copy_uses_html_and_code_copy_keeps_source(qtbot):
    view = MarkdownReadingView()
    qtbot.addWidget(view)
    table = "| Name | Value |\n| --- | --- |\n| **Alpha** | 25 |\n"
    view.set_markdown(table + "\n```python\nprint('hello')\n```\n")
    buttons = {kind: button for button, _, kind in view._copy_buttons}
    button = buttons["table"]
    assert button.toolTip() == "Copy HTML table"
    button.click()
    mime = QApplication.clipboard().mimeData()
    assert "<table" in mime.html()
    assert "<strong>Alpha</strong>" in mime.html()
    assert mime.text() == "Name\tValue\nAlpha\t25"
    assert bytes(mime.data("application/x-stillpoint-markdown")).decode() == table
    assert button.toolTip() == "Copied HTML table"
    QTest.qWait(1550)
    assert button.toolTip() == "Copy HTML table"
    buttons["code"].click()
    mime = QApplication.clipboard().mimeData()
    assert not mime.hasHtml()
    assert mime.text() == "```python\nprint('hello')\n```\n"


def test_table_copy_context_menu_offers_markdown_and_keeps_html_default(qtbot, monkeypatch):
    from sp.app.ui import markdown_preview
    opened = []
    class CapturedMenu(QMenu):
        def exec(self, point):
            opened.append([action.text() for action in self.actions()])
            self.actions()[0].trigger()
    monkeypatch.setattr(markdown_preview, "QMenu", CapturedMenu)
    view = MarkdownReadingView()
    qtbot.addWidget(view)
    table = "| Name | Value |\n| --- | --- |\n| Alpha | 25 |\n"
    view.set_markdown(table)
    button, _, _ = view._copy_buttons[0]
    assert button.contextMenuPolicy() == Qt.CustomContextMenu
    point = button.rect().center()
    event = QContextMenuEvent(QContextMenuEvent.Mouse, point, button.mapToGlobal(point))
    QApplication.sendEvent(button, event)
    assert opened == [["Copy as Markdown"]]
    mime = QApplication.clipboard().mimeData()
    assert mime.text() == table
    assert not mime.hasHtml()
    assert button.toolTip() == "Copied Markdown"
    button.click()
    assert QApplication.clipboard().mimeData().hasHtml()
    assert button.toolTip() == "Copied HTML table"
