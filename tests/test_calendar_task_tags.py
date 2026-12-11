"""Calendar tag filters combine with date/status filters without affecting journal navigation."""
import pytest
from PySide6.QtCore import QDate, QTimer, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QDialog

from sp.app import config
from sp.app.ui.calendar_panel import CalendarPanel
from sp.app.ui.task_tag_filter import TaskTagFilterDialog


DAY = QDate(2026, 3, 10)


@pytest.fixture
def calendar(qtbot, monkeypatch, tmp_path):
    monkeypatch.setattr(config, "GLOBAL_CONFIG", tmp_path / "preferences.json")
    token = config.push_active_vault_context(str(tmp_path / "vault"))
    panel = CalendarPanel()
    # Use one snapshot for all filter changes, as with an already cached API response.
    tasks = [dict(id=str(i), path="/note.md", line=i + 1, text=text, tags=tags,
                  status=status, due=due, starts=start, priority=0)
             for i, (text, tags, status, due, start) in enumerate([
                 ("Work overdue", ["work"], "todo", "2026-03-01", ""),
                 ("Home due", ["@home"], "todo", "2026-03-10", ""),
                 ("Both tags", ["work", "home"], "todo", "2026-03-10", ""),
                 ("Untagged", [], "todo", "2026-03-10", ""),
                 ("Finished", ["work"], "done", "2026-03-01", ""),
                 ("Next month", ["work"], "todo", "2026-04-10", ""),
                 ("Starts later", ["work"], "todo", "", "2026-03-15"),
                 ("Unscheduled", ["work"], "todo", "", ""),
             ])]
    monkeypatch.setattr(panel, "_fetch_tasks_api", lambda **kwargs: tasks)
    monkeypatch.setattr(panel, "_refresh_now", lambda: panel._update_due_tasks([DAY]))
    panel._refresh_timer.timeout.disconnect()
    panel._refresh_timer.timeout.connect(panel._refresh_now)
    panel.set_vault_root(config.get_active_vault())
    qtbot.addWidget(panel)
    # Opening selects today; choose the fixture's date after the panel opens.
    panel.calendar.setSelectedDate(DAY)
    panel.multi_selected_dates = {DAY}
    panel._selection_detail_timer.stop()
    try:
        yield panel
    finally:
        panel._refresh_timer.stop()
        panel._api_task_result_timer.stop()
        panel._selection_detail_timer.stop()
        config.reset_active_vault_context(token)


def task_labels(panel):
    tree = panel.tasks_due_list
    return {tree.topLevelItem(i).child(j).text(1)
            for i in range(tree.topLevelItemCount())
            for j in range(tree.topLevelItem(i).childCount())}


def run_picker(panel, callback):
    errors = []
    def invoke():
        try:
            callback()
        except BaseException as exc:
            errors.append(exc)
            panel._task_tag_dialog.reject()
    QTimer.singleShot(0, invoke)
    panel.tag_filter_btn.click()
    if errors:
        raise errors[0]


@pytest.mark.parametrize("tags,untagged,expected", [
    ({"@home"}, False, {"Home due", "Both tags"}),
    ({"home", "work"}, False, {"Home due", "Both tags", "Work overdue", "Starts later", "Unscheduled"}),
    (set(), True, {"Untagged"}),
    ({"home"}, True, {"Home due", "Both tags", "Untagged"}),
    ({"missing"}, False, set()),
    (set(), False, {"Home due", "Both tags", "Work overdue", "Starts later", "Unscheduled", "Untagged"}),
])
def test_tag_matches_any_and_combines_with_dates_and_status(calendar, tags, untagged, expected):
    calendar._set_task_tag_filter(tags, untagged)
    assert task_labels(calendar) == expected
    assert calendar._due_task_count == len(expected)
    assert calendar.tag_filter_btn.isChecked() == bool(tags or untagged)


def test_tag_filter_preserves_journal_selection_and_respects_other_toggles(calendar, monkeypatch):
    selected = calendar.calendar.selectedDate()
    activated = []
    calendar.dateActivated.connect(lambda *args: activated.append(args))
    calendar.pageActivated.connect(activated.append)
    monkeypatch.setattr(calendar, "_update_insights_for_selection", lambda: None)
    calendar.overdue_checkbox.setChecked(False)
    calendar.future_checkbox.setChecked(False)
    calendar._set_task_tag_filter({"work"})
    assert task_labels(calendar) == {"Both tags", "Unscheduled"}
    assert calendar.calendar.selectedDate() == selected
    assert calendar.multi_selected_dates == {selected}
    assert activated == []


def test_filter_is_saved_per_vault_and_restored_on_switch(calendar, tmp_path):
    first = config.get_active_vault()
    calendar._set_task_tag_filter({"work"}, True)
    token = config.push_active_vault_context(str(tmp_path / "other"))
    try:
        calendar.set_vault_root(config.get_active_vault(), defer_refresh=True)
        assert (calendar._task_tags, calendar._task_untagged) == (set(), False)
        calendar._set_task_tag_filter({"home"})
        assert config.load_calendar_task_tag_filter() == ({"home"}, False)
    finally:
        config.reset_active_vault_context(token)
    calendar.set_vault_root(first, defer_refresh=True)
    assert (calendar._task_tags, calendar._task_untagged) == ({"work"}, True)
    assert config.load_calendar_task_tag_filter() == ({"work"}, True)
    assert calendar.tag_filter_btn.text() == "Tags (2)"
    assert "@work, Untagged" in calendar.tag_filter_btn.toolTip()


def test_reopened_calendar_loads_saved_filter(calendar, qtbot):
    calendar._set_task_tag_filter({"home"})
    other = CalendarPanel(font_size_key="calendar_font_size_detached")
    qtbot.addWidget(other)
    try:
        assert (other._task_tags, other._task_untagged) == ({"home"}, False)
        assert other.tag_filter_btn.isChecked()
        assert other.tag_filter_btn.text() == "@home"
    finally:
        other._api_task_result_timer.stop()


def test_filter_picker_offers_tags_outside_current_dates_and_cancel_preserves_selection(calendar):
    calendar._set_task_tag_filter({"missing"})
    def cancel():
        dialog = calendar._task_tag_dialog
        assert isinstance(dialog, TaskTagFilterDialog)
        offered = {dialog.tag_list.item(i).data(Qt.UserRole) for i in range(dialog.tag_list.count())}
        assert offered == {"home", "work", "missing"}
        dialog._clear()
        dialog.reject()
    run_picker(calendar, cancel)
    assert calendar._task_tags == {"missing"}
    assert calendar.tag_filter_btn.isChecked()
    assert config.load_calendar_task_tag_filter() == ({"missing"}, False)


def test_keyboard_picker_search_tab_vi_toggle_and_enter_apply(calendar):
    config._update_global_config({"enable_vi_mode": True})
    def choose():
        dialog = calendar._task_tag_dialog
        QTest.keyClicks(dialog.search, "work")
        assert dialog.search.text() == "work"  # k is text while searching
        assert dialog.tag_list.currentItem().text() == "@work"
        QTest.keyClick(dialog.search, Qt.Key_Tab)
        assert dialog.tag_list.hasFocus()
        QTest.keyClick(dialog.tag_list, Qt.Key_Space)
        assert dialog.selection() == ({"work"}, False)
        dialog.search.clear()
        QTest.keyClick(dialog.tag_list, Qt.Key_K)
        assert dialog.tag_list.currentItem().text() == "@home"
        QTest.keyClick(dialog.tag_list, Qt.Key_Space)
        QTest.keyClick(dialog.tag_list, Qt.Key_Return)
    run_picker(calendar, choose)
    assert calendar._task_tags == {"home", "work"}
    assert calendar.tag_filter_btn.text() == "Tags (2)"


def test_picker_clear_keeps_hidden_selections_until_cleared_and_arrows_work(qtbot):
    dialog = TaskTagFilterDialog(["home", "work"], {"home"})
    qtbot.addWidget(dialog)
    dialog.search.setText("work")
    assert dialog.selection() == ({"home"}, False)
    dialog.search.clear()
    QTest.keyClick(dialog.search, Qt.Key_Up)
    assert dialog.tag_list.currentItem().text() == "@home"
    QTest.keyClick(dialog.search, Qt.Key_Down)
    assert dialog.tag_list.currentItem().text() == "@work"
    dialog.untagged.setChecked(True)
    dialog.clear_button.click()
    assert dialog.selection() == (set(), False)
    QTest.keyClick(dialog.search, Qt.Key_Escape)
    assert dialog.result() == QDialog.Rejected
    assert not dialog.isVisible()


def test_arriving_remote_tags_update_open_picker_without_resetting_checks(calendar, qtbot):
    dialog = TaskTagFilterDialog([], {"saved"}, parent=calendar)
    qtbot.addWidget(dialog)
    calendar._task_tag_dialog = dialog
    dialog.untagged.setChecked(True)
    dialog.search.setText("work")
    calendar._api_task_result_queue.put(("ok", (False, False, False),
        (calendar._task_cache_generation, [{"tags": ["work", "home"]}], 10)))
    try:
        calendar._drain_task_fetch_results()
        assert dialog.tag_list.currentItem().text() == "@work"
        assert dialog.selection() == ({"saved"}, True)
        assert dialog.search.text() == "work"
    finally:
        calendar._task_tag_dialog = None
        dialog.reject()


@pytest.mark.parametrize("platform,modifiers", [
    ("Darwin", Qt.MetaModifier),
    ("Linux", Qt.ControlModifier | Qt.ShiftModifier),
    ("Windows", Qt.ControlModifier | Qt.ShiftModifier),
])
def test_vi_navigation_chord_moves_from_search_without_typing(qtbot, monkeypatch, platform, modifiers):
    monkeypatch.setattr("sp.app.ui.keyboard_shortcuts.platform.system", lambda: platform)
    dialog = TaskTagFilterDialog(["home", "work"], vi_mode=True)
    qtbot.addWidget(dialog)
    try:
        QTest.keyClick(dialog.search, Qt.Key_J, modifiers)
        assert dialog.tag_list.currentItem().text() == "@work"
        QTest.keyClick(dialog.search, Qt.Key_K, modifiers)
        assert dialog.tag_list.currentItem().text() == "@home"
        assert dialog.search.text() == ""
    finally:
        # Offscreen Qt keeps the last synthetic modifiers until another key arrives.
        QTest.keyClick(dialog.search, Qt.Key_Right)
        dialog.reject()
