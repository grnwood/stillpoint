"""Keyboard focus stays in the Calendar panel's three navigation areas."""
import pytest
from PySide6.QtCore import QDate, Qt
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QListWidgetItem

from sp.app import config
from sp.app.ui.calendar_panel import CalendarPanel, PATH_ROLE
from sp.app.ui.tabbed_right_panel import TabbedRightPanel


@pytest.fixture
def panel(qtbot, tmp_path, monkeypatch):
    monkeypatch.setattr(config, "GLOBAL_CONFIG", tmp_path / "preferences.json")
    token = config.push_active_vault_context(str(tmp_path))
    widget = CalendarPanel()
    monkeypatch.setattr(widget, "_is_vi_mode", lambda: True)
    monkeypatch.setattr(widget, "_update_insights_for_selection", lambda *args: None)
    today = QDate.currentDate()
    tasks = [dict(path="/Page.md", line=line, text=f"Task {line}", status="todo",
                  due=today.toString("yyyy-MM-dd")) for line in (1, 2)]
    monkeypatch.setattr(widget, "_fetch_tasks_api", lambda **kwargs: tasks)
    widget.calendar.setSelectedDate(today.addDays(-30))
    widget._set_single_selection(today.addDays(-30))
    qtbot.addWidget(widget)
    widget.activateWindow()
    widget.focus_calendar_input()
    QTest.qWait(20)
    for index in range(3):
        for target, name in ((widget.headings_list, "Heading"), (widget.subpage_list, "Subpage")):
            item = QListWidgetItem(f"{name} {index}")
            item.setData(PATH_ROLE, f"/Page.md#{name}-{index}")
            target.addItem(item)
    widget._update_due_tasks([today])
    try:
        yield widget
    finally:
        widget._selection_detail_timer.stop()
        widget._refresh_timer.stop()
        widget._api_task_result_timer.stop()
        widget._mutation_refresh_timer.stop()
        config.reset_active_vault_context(token)


def assert_focus_area(panel, area):
    QTest.qWait(10)
    borders = panel._keyboard_focus_borders
    assert [widget for widget, border in borders.items() if border.isVisible()] == [area]
    assert borders[area].geometry() == area.rect()


def test_opening_starts_on_today_with_calendar_focus_and_highlight(panel):
    assert panel.calendar.selectedDate() == QDate.currentDate()
    assert panel.multi_selected_dates == {QDate.currentDate()}
    assert panel.calendar_view.hasFocus()
    assert_focus_area(panel, panel._calendar_container)


def test_tab_cycles_dates_headings_tasks_and_shift_tab_reverses(panel):
    opened = []
    panel.dateActivated.connect(lambda *args: opened.append(args))
    panel.pageActivated.connect(opened.append)
    panel.taskActivated.connect(lambda *args: opened.append(args))
    for target, area in ((panel.headings_list, panel.day_insights),
                         (panel.tasks_due_list, panel.journal_tabs),
                         (panel.calendar_view, panel._calendar_container)):
        QTest.keyClick(QApplication.focusWidget(), Qt.Key_Tab)
        assert target.hasFocus()
        assert_focus_area(panel, area)
    assert panel.headings_list.currentRow() == 0
    assert panel.tasks_due_list.currentItem() in panel._visible_items()
    for target in (panel.tasks_due_list, panel.headings_list, panel.calendar_view):
        QTest.keyClick(QApplication.focusWidget(), Qt.Key_Tab, Qt.ShiftModifier)
        assert target.hasFocus()
    assert opened == []


@pytest.mark.parametrize("vi", [False, True])
def test_day_navigation_and_journal_columns_work_after_tab(panel, monkeypatch, vi):
    monkeypatch.setattr(panel, "_is_vi_mode", lambda: vi)
    today = QDate.currentDate()
    for key, offset in ((Qt.Key_L if vi else Qt.Key_Right, 1),
                        (Qt.Key_J if vi else Qt.Key_Down, 8),
                        (Qt.Key_H if vi else Qt.Key_Left, 7),
                        (Qt.Key_K if vi else Qt.Key_Up, 0)):
        QTest.keyClick(panel.calendar_view, key)
        assert panel.calendar.selectedDate() == today.addDays(offset)
        assert panel.calendar_view.hasFocus()
    QTest.keyClick(panel.calendar_view, Qt.Key_Tab)
    QTest.keyClick(panel.headings_list, Qt.Key_J if vi else Qt.Key_Down)
    assert panel.headings_list.currentRow() == 1
    QTest.keyClick(panel.headings_list, Qt.Key_L if vi else Qt.Key_Right)
    assert panel.subpage_list.hasFocus()
    assert panel.subpage_list.currentRow() == 1
    QTest.keyClick(panel.subpage_list, Qt.Key_Tab)
    assert panel.tasks_due_list.hasFocus()
    first, second = panel._visible_items()
    assert panel.tasks_due_list.currentItem() is first
    QTest.keyClick(panel.tasks_due_list, Qt.Key_J if vi else Qt.Key_Down)
    assert panel.tasks_due_list.currentItem() is second
    QTest.keyClick(panel.tasks_due_list, Qt.Key_K if vi else Qt.Key_Up)
    assert panel.tasks_due_list.currentItem() is first


def test_task_h_l_expand_and_collapse_like_arrows(panel):
    QTest.keyClick(panel.calendar_view, Qt.Key_Tab)
    QTest.keyClick(panel.headings_list, Qt.Key_Tab)
    section = panel.tasks_due_list.topLevelItem(0)
    panel.tasks_due_list.setCurrentItem(section)
    QTest.keyClick(panel.tasks_due_list, Qt.Key_H)
    assert not section.isExpanded()
    QTest.keyClick(panel.tasks_due_list, Qt.Key_L)
    assert section.isExpanded()
    assert panel.tasks_due_list.hasFocus()


def test_empty_journal_still_has_a_keyboard_stop(panel):
    panel.headings_list.clear()
    panel.subpage_list.clear()
    QTest.keyClick(panel.calendar_view, Qt.Key_Tab)
    assert panel.headings_list.hasFocus()
    assert_focus_area(panel, panel.day_insights)
    QTest.keyClick(panel.headings_list, Qt.Key_Tab)
    assert panel.tasks_due_list.hasFocus()


def test_hidden_headings_fall_back_to_subpages(panel):
    panel._headings_col.hide()
    QTest.keyClick(panel.calendar_view, Qt.Key_Tab)
    assert panel.subpage_list.hasFocus()
    QTest.keyClick(panel.subpage_list, Qt.Key_Backtab)
    assert panel.calendar_view.hasFocus()


def test_returning_focus_and_reinitializing_preserve_selected_day_and_area(panel):
    QTest.keyClick(panel.calendar_view, Qt.Key_Right)
    selected = panel.calendar.selectedDate()
    QTest.keyClick(panel.calendar_view, Qt.Key_Tab)
    QTest.keyClick(panel.headings_list, Qt.Key_Tab)
    QTest.keyClick(panel.tasks_due_list, Qt.Key_Tab)
    assert panel.calendar.selectedDate() == selected
    panel.tasks_due_list.setFocus()
    panel.begin_keyboard_navigation()
    assert panel.calendar.selectedDate() == selected
    assert panel.tasks_due_list.hasFocus()


def test_hide_and_show_preserve_task_focus_and_selected_day(panel):
    QTest.keyClick(panel.calendar_view, Qt.Key_Right)
    selected = panel.calendar.selectedDate()
    panel.tasks_due_list.setFocus()
    assert panel.tasks_due_list.hasFocus()
    assert panel._last_keyboard_focus is panel.tasks_due_list
    panel.hide()
    panel.show()
    panel.activateWindow()
    QApplication.setActiveWindow(panel)
    QTest.qWait(20)
    assert panel.tasks_due_list.hasFocus(), (QApplication.focusWidget(), panel._last_keyboard_focus)
    assert panel.calendar.selectedDate() == selected
    assert_focus_area(panel, panel.journal_tabs)


def test_activity_tab_joins_focus_cycle_and_vi_scrolls(panel):
    panel.journal_tabs.setCurrentWidget(panel.activity_panel)
    panel.activity_view.setHtml("<br>".join(f"Activity {i}" for i in range(200)))
    panel.focus_calendar_input()
    QTest.keyClick(panel.calendar_view, Qt.Key_Tab)
    QTest.keyClick(panel.headings_list, Qt.Key_Tab)
    assert panel.activity_view.hasFocus()
    assert_focus_area(panel, panel.journal_tabs)
    bar = panel.activity_view.verticalScrollBar()
    bar.setValue(0)
    for _ in range(20):
        QTest.keyClick(panel.activity_view, Qt.Key_J)
    assert bar.value() > 0
    QTest.keyClick(panel.activity_view, Qt.Key_Tab)
    assert panel.calendar_view.hasFocus()


def test_focus_border_follows_mouse_focus_and_vault_color_without_layout_changes(panel):
    size = panel.main_splitter.sizes()
    panel.set_vault_accent_color("#35aabb")
    QTest.mouseClick(panel.headings_list.viewport(), Qt.LeftButton,
                     pos=panel.headings_list.visualItemRect(panel.headings_list.item(0)).center())
    assert_focus_area(panel, panel.day_insights)
    assert panel._keyboard_focus_borders[panel.day_insights].color.name() == "#35aabb"
    assert panel.main_splitter.sizes() == size


def test_clicking_date_restores_keyboard_focus_after_journal_opens(panel):
    panel.headings_list.setFocus()
    panel.dateActivated.connect(lambda *_: panel.subpage_list.setFocus())
    view = panel.calendar_view
    position = view.visualRect(view.currentIndex()).center()
    clicked_date = panel._date_from_pos(position)
    assert clicked_date.isValid()

    QTest.mouseClick(view.viewport(), Qt.LeftButton, pos=position)
    assert view.hasFocus()
    QTest.keyClick(QApplication.focusWidget(), Qt.Key_L)
    assert panel.calendar.selectedDate() == clicked_date.addDays(1)


def test_calendar_navigation_overrides_conflicting_window_shortcut(panel):
    calls = []
    shortcut = QShortcut(QKeySequence("J"), panel)
    shortcut.activated.connect(lambda: calls.append(True))
    today = panel.calendar.selectedDate()
    QTest.keyClick(panel.calendar_view, Qt.Key_J)
    assert panel.calendar.selectedDate() == today.addDays(7)
    assert calls == []


@pytest.mark.parametrize("background,text", [("#102521", "#cfeee4"), ("#f7f4ed", "#252b29")])
def test_journal_frames_remain_visible_with_borderless_theme(panel, monkeypatch, background, text):
    from sp.app.ui import calendar_panel
    original = calendar_panel.theme_value
    values = {"calendar_panel.list.bg": background, "calendar_panel.list.text": text,
              "calendar_panel.list.border": "transparent"}
    monkeypatch.setattr(calendar_panel, "theme_value", lambda key, default: values.get(key, original(key, default)))
    panel._apply_insight_list_styles()
    QTest.qWait(20)
    for frame in (panel._headings_col, panel._subpages_col):
        image = frame.grab().toImage()
        scale = image.devicePixelRatio()
        border = image.pixelColor(round(scale), image.height() // 2)
        inset = image.pixelColor(round(4 * scale), image.height() // 2)
        assert abs(border.lightness() - inset.lightness()) >= 30
    assert panel._subpages_col.x() - panel._headings_col.geometry().right() >= 12


def test_tabbed_calendar_opens_today_after_deferred_page_sync(qtbot, tmp_path, monkeypatch):
    monkeypatch.setattr(config, "GLOBAL_CONFIG", tmp_path / "preferences.json")
    right = TabbedRightPanel(enable_tasks=False, enable_calendar=True,
                            enable_link_navigator=False, enable_map=False)
    qtbot.addWidget(right)
    right.tabs.setCurrentWidget(right.attachments_panel)
    panel = right.calendar_panel
    right.set_current_page(None, "/Journal/2026/03/10/10.md")
    right.tabs.setCurrentWidget(panel)
    QTest.qWait(150)  # include the deferred tab synchronization
    assert panel.calendar.selectedDate() == QDate.currentDate()
    assert panel.calendar_view.hasFocus()
    QTest.keyClick(panel.calendar_view, Qt.Key_Tab)
    assert panel.headings_list.hasFocus()
