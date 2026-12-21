from datetime import date, timedelta

import pytest
from PySide6.QtCore import QRect, Qt
from PySide6.QtGui import QColor, QFontMetrics, QImage, QPainter, QPalette
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QListWidget, QListWidgetItem, QStyle, QStyleOptionViewItem

from sp.app import config
from sp.app.ui.task_board import BoardCardDelegate
from tests.test_task_board import board_setup


@pytest.fixture(autouse=True)
def isolated_preferences(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "GLOBAL_CONFIG", tmp_path / "preferences.json")


@pytest.mark.parametrize("focus", ["card", "window", "toolbar"])
@pytest.mark.parametrize("modifiers", [Qt.NoModifier, Qt.KeypadModifier])
def test_g_opens_current_task_source_without_filtering(board_setup, monkeypatch, focus, modifiers):
    board, _, _ = board_setup
    cards = board.lists[1]
    cards.setCurrentRow(1)
    cards.setFocus()
    task = cards.currentItem().data(Qt.UserRole)
    opened = []
    monkeypatch.setattr(board, "go_to_page", opened.append)
    target = {"card": cards, "window": board, "toolbar": board.card_zoom_in}[focus]
    target.setFocus()
    QTest.keyClick(target, Qt.Key_G, modifiers)
    assert opened == [task]
    assert task["line"] == 2
    assert board.filter_edit.text() == ""


def test_g_still_types_in_the_search_field(board_setup, monkeypatch):
    board, _, _ = board_setup
    opened = []
    monkeypatch.setattr(board, "go_to_page", opened.append)
    board.filter_edit.setFocus()
    QTest.keyClicks(board.filter_edit, "g")
    assert board.filter_edit.text() == "g"
    assert not opened


def test_tab_selects_source_and_enter_follows_it_while_card_enter_edits(board_setup, monkeypatch):
    board, _, _ = board_setup
    cards = board.lists[1]
    cards.setCurrentRow(0)
    cards.setFocus()
    task = cards.currentItem().data(Qt.UserRole)
    opened, edited = [], []
    monkeypatch.setattr(board, "go_to_page", opened.append)
    monkeypatch.setattr(board, "edit_task", edited.append)
    QTest.keyClick(cards, Qt.Key_Tab)
    assert cards.hasFocus() and cards._source_focused
    QTest.keyClick(cards, Qt.Key_Return)
    assert opened == [task] and not edited
    QTest.keyClick(cards, Qt.Key_Backtab, Qt.ShiftModifier)
    assert cards.hasFocus() and not cards._source_focused
    QTest.keyClick(cards, Qt.Key_Enter)
    assert edited == [task]


def test_source_selection_survives_refresh_and_resets_on_card_navigation(board_setup):
    board, _, _ = board_setup
    cards = board.lists[1]
    cards.setCurrentRow(0)
    cards.setFocus()
    QTest.keyClick(cards, Qt.Key_Tab)
    board.refresh()
    assert cards.hasFocus() and cards._source_focused
    QTest.keyClick(cards, Qt.Key_Down)
    assert cards.currentRow() == 1 and not cards._source_focused
    QTest.keyClick(cards, Qt.Key_Tab)
    QTest.keyClick(cards, Qt.Key_Tab)
    assert not cards.hasFocus() and not cards._source_focused


def test_card_source_link_click_opens_exact_task_and_has_link_cursor(board_setup, monkeypatch):
    board, _, _ = board_setup
    cards = board.lists[1]
    item = cards.item(0)
    opened, edited = [], []
    monkeypatch.setattr(board, "go_to_page", opened.append)
    monkeypatch.setattr(board, "edit_task", edited.append)
    option = QStyleOptionViewItem()
    option.rect = cards.visualItemRect(item)
    option.fontMetrics = cards.fontMetrics()
    point = BoardCardDelegate.source_rect(option).center()
    QTest.mouseMove(cards.viewport(), point)
    assert cards.viewport().cursor().shape() == Qt.PointingHandCursor
    QTest.mouseClick(cards.viewport(), Qt.LeftButton, pos=point)
    assert opened == [item.data(Qt.UserRole)] and not edited
    QTest.mouseDClick(cards.viewport(), Qt.LeftButton, pos=point)
    assert not edited


@pytest.mark.parametrize("light", [False, True])
@pytest.mark.parametrize("selected", [False, True])
@pytest.mark.parametrize("due_offset,priority,background,label", [
    (-1, 1, "#cc0000", "OD !"),
    (0, 3, "#f57900", "0d !!!"),
    (1, 3, "#fdd835", "1d !!!"),
    (5, 1, "#fff9c4", "5d !"),
    (None, 2, "#f57900", "!!"),
    (None, 3, "#cc0000", "!!!"),
])
def test_card_renders_task_semantic_colors_even_when_selected(
        qapp, qtbot, light, selected, due_offset, priority, background, label):
    view = QListWidget()
    qtbot.addWidget(view)
    task = dict(text="Task", path="/Page/Page.md", line=7, priority=priority,
                due=(date.today() + timedelta(days=due_offset)).isoformat() if due_offset is not None else None)
    item = QListWidgetItem("Task")
    item.setData(Qt.UserRole, task)
    view.addItem(item)
    delegate = BoardCardDelegate(view)
    option = QStyleOptionViewItem()
    option.rect = QRect(0, 0, 320, 150)
    option.font = qapp.font()
    option.fontMetrics = QFontMetrics(option.font)
    option.palette.setColor(QPalette.Base, QColor("#fafafa" if light else "#202020"))
    option.palette.setColor(QPalette.Text, QColor("black" if light else "white"))
    option.palette.setColor(QPalette.Highlight, QColor("#2570c0"))
    option.state = QStyle.State_Enabled | (QStyle.State_Selected if selected else QStyle.State_None)
    image = QImage(320, 150, QImage.Format_ARGB32)
    image.fill(Qt.transparent)
    painter = QPainter(image)
    texts = []
    class RecordingPainter:
        def __getattr__(self, name):
            return getattr(painter, name)
        def drawText(self, *args):
            texts.append(args[-1])
            return painter.drawText(*args)
    try:
        delegate.paint(RecordingPainter(), option, view.model().index(0, 0))
    finally:
        painter.end()
    assert image.pixelColor(290, 45).name() == background
    assert label in texts
    assert ":Page · line 7" in texts
