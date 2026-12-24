from __future__ import annotations

import pytest

from datetime import date

from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QKeyEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QTreeWidgetItem

from sp.app.ui.task_panel import TaskDateQuickMenu, TaskPanel, _shortcut_table_html


@pytest.mark.parametrize("remote", [False, True])
def test_task_editor_loads_and_saves_notes_without_move(qtbot, monkeypatch, tmp_path, remote):
    from types import SimpleNamespace
    from sp.app import config
    from sp.app.ui import task_panel as module
    from sp.app.task_mutations import mutate_task, TaskMutationTarget
    from PySide6.QtWidgets import QDialog
    page = tmp_path / "Page" / "Page.md"
    page.parent.mkdir()
    page.write_text("☐ Task\n\tOld note\n☐ Next\n")
    token = config.push_active_vault_context(str(tmp_path))
    try:
        panel = TaskPanel()
        qtbot.addWidget(panel)
        panel.vault_root = tmp_path
        if remote:
            def get(path, params):
                assert path == "/api/file/raw"
                assert params == {"path": "/Page/Page.md"}
                return SimpleNamespace(raise_for_status=lambda: None, content=page.read_bytes())
            panel._http_client = SimpleNamespace(get=get)
        monkeypatch.setattr(panel, "_known_tags_for_editor", lambda: [])
        class Editor:
            save_and_next = False
            def __init__(self, item, *args, **kwargs):
                assert item["notes"] == "\tOld note"
                assert kwargs["anchor_rect"] == panel._task_editor_anchor_rect()
            def exec(self): return QDialog.Accepted
            def values(self):
                return {"text": "Task", "notes": "\tOld note\n\tNew note", "expected_notes": "\tOld note",
                        "status": "todo", "priority": 0, "tags": [], "start": "", "due": ""}
        monkeypatch.setattr("sp.app.ui.task_list_actions.TaskQuickEditor", Editor)
        def apply(tasks, *, restore_list_focus, **changes):
            assert "destination" not in changes
            mutate_task(tmp_path, TaskMutationTarget("/Page/Page.md", 1, "Task", "todo"), **changes)
            return True
        monkeypatch.setattr(panel, "_apply_task_mutation", apply)
        assert panel.edit_task({"path": "/Page/Page.md", "line": 1, "text": "Task", "status": "todo"})
        assert page.read_text() == "☐ Task\n\tOld note\n\tNew note\n☐ Next\n"
    finally:
        config.reset_active_vault_context(token)


def _add_task(
    panel: TaskPanel,
    *,
    status: str = "todo",
    line: int = 3,
    text: str = "Call Sarah",
) -> dict:
    task = {
        "id": f"/Page/Page.md:{line}",
        "path": "/Page/Page.md",
        "line": line,
        "text": text,
        "status": status,
        "priority": 0,
        "tags": [],
    }
    item = QTreeWidgetItem(["", text, ""])
    item.setData(0, Qt.UserRole, task)
    panel.task_tree.addTopLevelItem(item)
    panel.task_tree.setCurrentItem(item)
    item.setSelected(True)
    return task


def test_space_toggles_selected_task_from_keyboard(qtbot, monkeypatch) -> None:
    panel = TaskPanel()
    qtbot.addWidget(panel)
    task = _add_task(panel)
    calls: list[tuple[list[dict], dict]] = []
    monkeypatch.setattr(
        panel,
        "_apply_task_mutation",
        lambda tasks, **changes: calls.append((tasks, changes)) or True,
    )

    QTest.keyClick(panel.task_tree, Qt.Key_Space)

    assert calls == [([task], {"status": "done"})]


def test_task_shortcut_reference_is_a_two_column_table() -> None:
    markup = _shortcut_table_html(
        "Task shortcuts",
        [("Space", "Complete or reopen"), ("Shift+Enter", "Keep list focus")],
    )

    assert "<table" in markup
    assert ">Key</th>" in markup
    assert ">Action</th>" in markup
    assert "Space" in markup
    assert "Shift+Enter" in markup
    assert "while the task list has focus" in markup


def test_navigation_filter_options_are_grouped_in_single_status_menu(qtbot, monkeypatch) -> None:
    panel = TaskPanel()
    qtbot.addWidget(panel)
    refreshes: list[bool] = []
    monkeypatch.setattr(panel, "_refresh_tasks", lambda *_args: refreshes.append(True))

    panel.set_navigation_filter("/Projects/Alpha", refresh=False)

    assert panel._filter_status_btn.isVisibleTo(panel)
    assert panel._filter_status_btn.text() == "Filtered"
    assert panel._filter_status_btn.menu() is panel._filter_status_menu
    assert [action.text() for action in panel._filter_status_menu.actions()] == [
        "Limit tasks to navigation filter",
        "Include Journal tasks",
        "",
        "Clear navigation filter",
    ]
    assert panel._filter_scope_action.isChecked()
    assert panel._include_journal_action.isChecked() == panel._default_include_journal()

    panel._include_journal_action.setChecked(False)

    assert panel._include_journal is False
    assert "Journal tasks are excluded" in panel._filter_status_btn.toolTip()
    assert refreshes == [True]


def test_filter_status_menu_can_disable_task_scope_and_clear_navigation_filter(qtbot, monkeypatch) -> None:
    panel = TaskPanel()
    qtbot.addWidget(panel)
    monkeypatch.setattr(panel, "_refresh_tasks", lambda *_args: None)
    clear_requests: list[bool] = []
    panel.filterClearRequested.connect(lambda: clear_requests.append(True))
    panel.set_navigation_filter("/Projects/Alpha", refresh=False)

    panel._filter_scope_action.setChecked(False)

    assert panel._nav_filter_enabled is False
    assert panel._filter_status_btn.text() == "Filter off"
    assert panel._include_journal_action.isEnabled() is False

    panel._clear_filter_action.trigger()

    assert clear_requests == [True]


def test_e_opens_keyboard_editor(qtbot, monkeypatch) -> None:
    panel = TaskPanel()
    qtbot.addWidget(panel)
    _add_task(panel)
    opened: list[bool] = []
    monkeypatch.setattr(panel, "_open_task_editor", lambda **_kwargs: opened.append(True))

    QTest.keyClick(panel.task_tree, Qt.Key_E)

    assert opened == [True]


@pytest.mark.parametrize("triage", [False, True])
def test_search_letters_never_navigate_or_open_task_popups(qtbot, monkeypatch, triage):
    panel = TaskPanel()
    qtbot.addWidget(panel)
    _add_task(panel)
    monkeypatch.setattr(panel, "_is_vi_mode", lambda: True)
    monkeypatch.setattr(panel, "_refresh_tasks", lambda: None)
    panel._triage_mode = triage
    for method in ("_open_task_editor", "_open_triage_editor", "_open_task_date_quick_menu",
                   "_edit_selected_tags", "_show_task_history", "_show_task_shortcuts",
                   "_apply_task_mutation", "_remove_selected_task_indicators", "_cycle_selected_priority"):
        monkeypatch.setattr(panel, method, lambda *args, **kwargs: pytest.fail("Search triggered a task command"))
    panel.show()
    panel.search.setFocus()
    query = "journal keep dates e s d t p r h u y n a f ? /"
    QTest.keyClicks(panel.search, query)
    assert panel.search.hasFocus()
    assert panel.search.text() == query


def test_pending_task_refresh_does_not_steal_search_focus(qtbot, monkeypatch):
    panel = TaskPanel()
    qtbot.addWidget(panel)
    task = _add_task(panel)
    panel._prepare_list_focus_restore()
    panel.show()
    panel.search.setFocus()
    panel._restore_list_focus()
    assert panel.search.hasFocus()
    panel._focus_after_removed_task = task
    panel._restore_focus_after_removed_task({task["id"]: panel.task_tree.currentItem()})
    assert panel.search.hasFocus()


@pytest.mark.parametrize("from_search", [False, True])
def test_escape_clears_filters_and_selects_first_task(qtbot, monkeypatch, from_search):
    panel = TaskPanel()
    qtbot.addWidget(panel)
    panel.show()
    panel.search.setText("@work")
    panel.active_tags.add("work")
    panel._date_filter_start = date.today()
    focused = panel.search if from_search else panel.task_tree
    focused.setFocus()

    def refresh():
        assert not panel.search.text()
        assert not panel.active_tags
        assert panel._date_filter_start is None
        panel.task_tree.clear()
        _add_task(panel, line=1, text="First")
        _add_task(panel, line=2, text="Second")

    monkeypatch.setattr(panel, "_refresh_tasks", refresh)
    QTest.keyClick(focused, Qt.Key_Escape)

    first = panel.task_tree.topLevelItem(0)
    assert panel.task_tree.hasFocus()
    assert panel.task_tree.currentItem() is first
    assert panel.task_tree.selectedItems() == [first]


@pytest.mark.parametrize("key,expected", [("/", ""), ("@", "@")])
def test_search_shortcuts_work_from_an_empty_task_list(qtbot, monkeypatch, key, expected):
    panel = TaskPanel()
    qtbot.addWidget(panel)
    monkeypatch.setattr(panel, "_refresh_tasks", lambda: None)
    panel.show()
    panel.task_tree.clear()
    panel.focus_first_task()
    assert panel.task_tree.hasFocus()

    QTest.keyClicks(panel.task_tree, key)

    assert panel.search.hasFocus()
    assert panel.search.text() == expected


@pytest.mark.parametrize("source", ["tree_with_layout_mapping", "tree_with_key_only", "toolbar"])
def test_at_sign_reaches_task_search_and_following_letters_build_a_tag(qtbot, monkeypatch, source):
    panel = TaskPanel()
    qtbot.addWidget(panel)
    monkeypatch.setattr(panel, "_fetch_tasks_api", lambda *args, **kwargs: [])
    monkeypatch.setattr(panel, "_cycle_selected_priority", lambda: pytest.fail("Ran a task command for @"))
    panel.search.setText("previous search")
    target = panel.show_completed if source == "toolbar" else panel.task_tree
    target.setFocus()

    if source == "tree_with_layout_mapping":
        QApplication.sendEvent(target, QKeyEvent(QEvent.KeyPress, Qt.Key_P, Qt.ShiftModifier, "@"))
    elif source == "tree_with_key_only":
        QApplication.sendEvent(target, QKeyEvent(QEvent.KeyPress, Qt.Key_At, Qt.ShiftModifier))
    else:
        QTest.keyClicks(target, "@")

    assert panel.search.hasFocus()
    assert panel.search.text() == "@"
    QTest.keyClicks(panel.search, "work")
    assert panel.search.text() == "@work"


@pytest.mark.parametrize("active_filter", [None, "tag", "search"])
def test_slash_after_task_navigation_only_refreshes_when_a_filter_changes(qapp, qtbot, monkeypatch, active_filter):
    panel = TaskPanel()
    qtbot.addWidget(panel)
    refreshes = []
    monkeypatch.setattr(panel, "_fetch_tasks_api", lambda *args, **kwargs: refreshes.append(True) or [])
    panel.show()
    if active_filter == "search":
        panel.search.setText("First")
        refreshes.clear()
    _add_task(panel, line=1, text="First")
    _add_task(panel, line=2, text="Second")
    if active_filter == "tag":
        panel.active_tags.add("work")
    panel.focus_first_task()
    QTest.keyClick(panel.task_tree, Qt.Key_Down)
    second = panel.task_tree.topLevelItem(1)
    assert panel.task_tree.currentItem() is second

    QTest.keyClicks(panel.task_tree, "/")

    assert panel.search.hasFocus()
    assert not panel.search.text()
    assert panel.task_tree.currentItem() is second
    assert not refreshes
    assert not panel.active_tags
    qapp.processEvents()
    assert bool(refreshes) == bool(active_filter)
    if not active_filter:
        assert panel.task_tree.currentItem() is second


def test_escape_selects_first_task_when_remote_results_arrive(qtbot, monkeypatch):
    panel = TaskPanel()
    qtbot.addWidget(panel)
    panel.set_http_client(object())
    panel.set_remote_mode(True)
    monkeypatch.setattr(panel, "_refresh_tags", lambda: None)
    monkeypatch.setattr(panel, "_single_shot_ui", lambda _delay, callback: callback())
    monkeypatch.setattr(panel, "_queue_remote_task_fetch", lambda key, params:
                        panel._api_task_inflight.update({key: panel._api_task_generation}))
    panel.show()
    panel.search.setText("release")
    panel.search.setFocus()
    QTest.keyClick(panel.search, Qt.Key_Escape)
    assert panel.task_tree.hasFocus()
    assert panel.task_tree.currentItem() is None

    key = next(key for key in panel._api_task_inflight if not key[0] and key[3] and key[4])
    task = dict(id="/Page/Page.md:1", path="/Page/Page.md", line=1, text="First task",
                status="todo", priority=0, tags=[])
    panel._api_task_result_queue.put(("ok", panel._api_task_generation, key, [task], 1.0))
    panel._drain_remote_task_results()
    assert panel.task_tree.hasFocus()
    assert panel.task_tree.selectedItems() == [panel.task_tree.topLevelItem(0)]


def test_activating_tasks_opens_the_tab_and_selects_the_first_task(qtbot):
    from types import SimpleNamespace

    from sp.app.ui.main_window import MainWindow
    from sp.app.ui.tabbed_right_panel import TabbedRightPanel

    right = TabbedRightPanel(enable_tasks=True, enable_calendar=False, enable_link_navigator=False, enable_map=False)
    qtbot.addWidget(right)
    right.show()
    panel = right.task_panel
    _add_task(panel, line=1, text="First")
    _add_task(panel, line=2, text="Second")
    right.tabs.setCurrentWidget(right.attachments_panel)
    window = SimpleNamespace(_feature_tasks_enabled=True, _detached_panels=[], right_panel=right,
                             _ensure_right_panel_visible=lambda: None)
    MainWindow._focus_tasks_panel(window)
    assert right.tabs.currentWidget() is panel
    assert panel.task_tree.hasFocus()
    assert panel.task_tree.currentItem() is panel.task_tree.topLevelItem(0)


@pytest.mark.parametrize("key,modifiers", [(Qt.Key_Return, Qt.NoModifier), (Qt.Key_Enter, Qt.NoModifier),
                                         (Qt.Key_Enter, Qt.KeypadModifier)])
def test_enter_from_search_focuses_first_matching_task_without_opening_it(qtbot, monkeypatch, key, modifiers):
    panel = TaskPanel()
    qtbot.addWidget(panel)
    rows = [dict(id=f"/Page/Page.md:{line}", path="/Page/Page.md", line=line, text=text,
                 status="todo", priority=0, tags=[]) for line, text in enumerate(("Alpha release", "Beta release"), 1)]
    monkeypatch.setattr(panel, "_fetch_tasks_api", lambda query, *args, **kwargs:
                        [task for task in rows if query.casefold() in task["text"].casefold()])
    monkeypatch.setattr(panel, "_refresh_tags", lambda: None)
    opened = []
    monkeypatch.setattr(panel, "_emit_task_activation", opened.append)
    panel.show()
    panel.search.setText("release")
    panel.task_tree.setCurrentItem(panel.task_tree.topLevelItem(1))
    panel.search.setFocus()
    QTest.keyClick(panel.search, key, modifiers)
    assert panel.task_tree.hasFocus()
    assert panel.task_tree.currentItem() is panel._visible_items()[0]
    assert panel.task_tree.selectedItems() == [panel.task_tree.currentItem()]
    assert panel.search.text() == "release"
    assert not opened


def test_enter_without_matching_tasks_keeps_task_search_focus(qtbot, monkeypatch):
    panel = TaskPanel()
    qtbot.addWidget(panel)
    monkeypatch.setattr(panel, "_fetch_tasks_api", lambda *args, **kwargs: [])
    monkeypatch.setattr(panel, "_refresh_tags", lambda: None)
    panel.search.setText("Nothing matches")
    panel.search.setFocus()
    QTest.keyClick(panel.search, Qt.Key_Return)
    assert panel.search.hasFocus()
    assert panel.task_tree.topLevelItemCount() == 0
    assert panel._pending_search_focus is None


@pytest.mark.parametrize("cancel", [None, "typing", "focus"])
def test_enter_waits_for_remote_search_results_without_stealing_later_focus(qtbot, monkeypatch, cancel):
    panel = TaskPanel()
    qtbot.addWidget(panel)
    panel.set_http_client(object())
    panel.set_remote_mode(True)
    monkeypatch.setattr(panel, "_refresh_tags", lambda: None)
    monkeypatch.setattr(panel, "_single_shot_ui", lambda _delay, callback: callback())
    monkeypatch.setattr(panel, "_queue_remote_task_fetch", lambda key, params:
                        panel._api_task_inflight.update({key: panel._api_task_generation}))
    panel.show()
    panel.task_tree.clear()
    panel.search.setText("release")
    panel.search.setFocus()
    QTest.keyClick(panel.search, Qt.Key_Return)
    assert panel.search.hasFocus()
    assert not panel._search_refresh_timer.isActive()
    key = next(key for key in panel._api_task_inflight if key[0] == "release")
    if cancel == "typing":
        QTest.keyClicks(panel.search, " more")
    elif cancel == "focus":
        panel.show_completed.setFocus()
    task = dict(id="/Page/Page.md:1", path="/Page/Page.md", line=1, text="Release task",
                status="todo", priority=0, tags=[])
    panel._api_task_result_queue.put(("ok", panel._api_task_generation, key, [task], 1.0))
    panel._drain_remote_task_results()
    if cancel is None:
        assert panel.task_tree.hasFocus()
        assert panel.task_tree.currentItem().data(0, Qt.UserRole) == task
    elif cancel == "typing":
        assert panel.search.hasFocus() and panel.search.text() == "release more"
    else:
        assert panel.show_completed.hasFocus()


def test_m_does_not_open_move_in_task_editor(qtbot, monkeypatch) -> None:
    panel = TaskPanel()
    qtbot.addWidget(panel)
    _add_task(panel)
    opened: list[dict] = []
    monkeypatch.setattr(panel, "_open_task_editor", lambda **kwargs: opened.append(kwargs))

    QTest.keyClick(panel.task_tree, Qt.Key_M)

    assert opened == []


def test_r_removes_selected_task_indicators(qtbot, monkeypatch) -> None:
    panel = TaskPanel()
    qtbot.addWidget(panel)
    task = _add_task(panel)
    calls: list[tuple[list[dict], dict]] = []
    monkeypatch.setattr(
        panel,
        "_apply_task_mutation",
        lambda tasks, **changes: calls.append((tasks, changes)) or True,
    )

    QTest.keyClick(panel.task_tree, Qt.Key_R)

    assert calls == [([task], {"remove_indicators": True})]


def test_r_advances_to_next_task_and_restores_tree_focus(qtbot, monkeypatch) -> None:
    panel = TaskPanel()
    qtbot.addWidget(panel)
    first = _add_task(panel, line=3, text="First")
    second = _add_task(panel, line=4, text="Second")
    first_item = panel.task_tree.topLevelItem(0)
    second_item = panel.task_tree.topLevelItem(1)
    panel.task_tree.clearSelection()
    panel.task_tree.setCurrentItem(first_item)
    first_item.setSelected(True)
    panel.task_tree.setFocus()
    monkeypatch.setattr(panel, "_apply_task_mutation", lambda *_args, **_kwargs: True)

    QTest.keyClick(panel.task_tree, Qt.Key_R)

    assert panel._focus_after_removed_task == second
    assert panel._selected_task_data() == [first]

    panel.task_tree.takeTopLevelItem(0)
    focus_calls: list[object] = []
    monkeypatch.setattr(panel.task_tree, "setFocus", lambda reason: focus_calls.append(reason))
    panel._restore_focus_after_removed_task({second["id"]: second_item})

    assert panel.task_tree.currentItem() is second_item
    assert focus_calls == [Qt.OtherFocusReason]
    assert panel._focus_after_removed_task is None


def test_task_mutation_restores_same_list_position_when_row_disappears(qtbot, monkeypatch) -> None:
    panel = TaskPanel()
    qtbot.addWidget(panel)
    _add_task(panel, line=3, text="First")
    _add_task(panel, line=4, text="Second")
    third = _add_task(panel, line=5, text="Third")
    second_item = panel.task_tree.topLevelItem(1)
    panel.task_tree.setCurrentItem(second_item)
    panel.task_tree.setFocus()
    scroll_values: list[int] = []
    monkeypatch.setattr(
        panel.task_tree.verticalScrollBar(),
        "setValue",
        lambda value: scroll_values.append(value),
    )
    panel._prepare_list_focus_restore()

    panel.task_tree.takeTopLevelItem(1)
    focus_calls: list[object] = []
    monkeypatch.setattr(panel.task_tree, "setFocus", lambda reason: focus_calls.append(reason))
    panel._restore_list_focus()

    assert panel.task_tree.currentItem().data(0, Qt.UserRole) == third
    assert focus_calls == [Qt.OtherFocusReason]
    assert scroll_values == [0]
    assert panel._restore_list_focus_after_mutation is False


def test_task_mutation_refreshes_are_debounced(qtbot, monkeypatch) -> None:
    panel = TaskPanel()
    qtbot.addWidget(panel)
    refreshes: list[str] = []
    monkeypatch.setattr(panel, "_refresh_tasks", lambda: refreshes.append("refresh"))
    panel._mutation_refresh_timer.timeout.disconnect()
    panel._mutation_refresh_timer.timeout.connect(panel._refresh_tasks)
    panel._mutation_refresh_timer.setInterval(1)

    panel._schedule_mutation_refresh()
    panel._schedule_mutation_refresh()
    QTest.qWait(20)

    assert refreshes == ["refresh"]


def test_successful_sort_mutation_updates_row_in_place_during_grace(qtbot) -> None:
    panel = TaskPanel()
    qtbot.addWidget(panel)
    task = _add_task(panel, text="Call Sarah")
    item = panel.task_tree.currentItem()

    panel._schedule_mutation_refresh()
    panel._apply_optimistic_task_changes([task], {"status": "done"})

    assert item is panel.task_tree.currentItem()
    assert item.data(0, Qt.UserRole)["status"] == "done"
    assert item.text(1).startswith("✓ ")
    assert item.font(1).strikeOut() is True
    assert panel.task_tree.isSortingEnabled() is False
    assert panel._mutation_grace_active is True


def test_optimistic_completed_task_is_removed_from_hidden_done_cache(qtbot) -> None:
    panel = TaskPanel()
    qtbot.addWidget(panel)
    task = _add_task(panel)
    cache_key = ("", (), False, True, True)
    panel._api_task_cache[cache_key] = (1.0, [task])

    panel._invalidate_api_task_requests(preserve_cached=True)
    panel._apply_optimistic_task_changes([task], {"status": "done"})

    assert panel._api_task_cache[cache_key] == (0.0, [])


def test_task_mutation_discards_stale_inflight_results(qtbot, monkeypatch) -> None:
    panel = TaskPanel()
    qtbot.addWidget(panel)
    cache_key = ("", (), False, True, True)
    old_generation = panel._api_task_generation
    panel._api_task_inflight[cache_key] = old_generation

    panel._invalidate_api_task_requests()
    new_generation = panel._api_task_generation
    panel._api_task_inflight[cache_key] = new_generation
    panel._api_task_result_queue.put(
        ("ok", old_generation, cache_key, [{"id": "stale"}], 1.0)
    )
    panel._api_task_result_queue.put(
        ("ok", new_generation, cache_key, [{"id": "fresh"}], 1.0)
    )
    scheduled_refreshes: list[int] = []
    monkeypatch.setattr(
        panel,
        "_single_shot_ui",
        lambda delay_ms, _callback: scheduled_refreshes.append(delay_ms),
    )

    panel._drain_remote_task_results()

    assert panel._api_task_cache[cache_key][1] == [{"id": "fresh"}]
    assert cache_key not in panel._api_task_inflight
    assert scheduled_refreshes == [0]


def test_task_refresh_accepts_qt_signal_payload(qtbot, monkeypatch) -> None:
    panel = TaskPanel()
    qtbot.addWidget(panel)
    monkeypatch.setattr(panel, "_fetch_tasks_api", lambda *_args, **_kwargs: [])

    panel._refresh_tasks(False)

    assert panel.task_tree.topLevelItemCount() == 0


def test_setting_vault_keeps_initial_task_request_current(qtbot, monkeypatch) -> None:
    panel = TaskPanel()
    qtbot.addWidget(panel)
    cache_key = ("initial",)

    def start_initial_refresh() -> None:
        panel._api_task_inflight[cache_key] = panel._api_task_generation

    monkeypatch.setattr(panel, "_apply_show_future_preference", start_initial_refresh)

    panel.set_vault_root("/tmp/vault")

    assert panel._api_task_inflight == {
        cache_key: panel._api_task_generation,
    }


def test_task_context_menu_offers_remove_indicators(qtbot) -> None:
    panel = TaskPanel()
    qtbot.addWidget(panel)
    task = _add_task(panel)

    menu = panel._build_task_context_menu([{"task": task}])
    labels = [action.text() for action in menu.actions()]

    assert "Remove Task Indicators (R)" in labels


def test_triage_mode_reuses_task_tree(qtbot, monkeypatch) -> None:
    panel = TaskPanel()
    qtbot.addWidget(panel)
    monkeypatch.setattr(
        panel,
        "_fetch_triage_items",
        lambda: [
            {
                "id": "capture-1",
                "path": "/Journal/2026/08/15/15.md",
                "text": "An idea",
                "expected_hash": "hash",
                "kind": "capture",
            }
        ],
    )

    panel._triage_btn.setChecked(True)

    assert panel._triage_mode is True
    assert panel.task_tree.topLevelItemCount() == 1
    assert panel.task_tree.headerItem().text(1) == "Capture"
    assert panel._triage_btn.text() == "Triage (1)"


def test_destination_search_uses_full_index_when_tasks_are_filtered(qtbot) -> None:
    calls: list[tuple[str, dict]] = []

    class Response:
        def raise_for_status(self) -> None:
            pass

        def json(self) -> dict:
            return {
                "pages": [
                    {"path": "/Outside/Launch/Launch.md", "title": "Launch"},
                ]
            }

    class Client:
        def get(self, path: str, *, params: dict):
            calls.append((path, params))
            return Response()

    panel = TaskPanel()
    qtbot.addWidget(panel)
    panel._http_client = Client()
    panel._nav_filter_prefix = "/Inside"

    results = panel._search_destination_pages("launch")

    assert calls == [("/api/pages/search", {"q": "launch", "limit": 40})]
    assert results == [":Outside:Launch"]


def test_date_quick_menu_supports_plain_and_chord_vi_navigation(qtbot) -> None:
    from sp.app.ui.keyboard_shortcuts import vi_navigation_sequences
    from PySide6.QtGui import QKeySequence
    modifiers = QKeySequence(vi_navigation_sequences()[0])[0].keyboardModifiers()
    menu = TaskDateQuickMenu(use_vi_keys=True)
    qtbot.addWidget(menu)
    today = menu.addAction("Today")
    tomorrow = menu.addAction("Tomorrow")
    menu.addSeparator()
    next_week = menu.addAction("Next Week")

    assert menu.activeAction() is None
    QTest.keyClick(menu, Qt.Key_J)
    assert menu.activeAction() is today
    QTest.keyClick(menu, Qt.Key_J, modifiers)
    assert menu.activeAction() is tomorrow
    QTest.keyClick(menu, Qt.Key_K, modifiers)
    assert menu.activeAction() is today
    QTest.keyClick(menu, Qt.Key_K)
    assert menu.activeAction() is next_week


def test_editor_tag_candidates_include_vault_wide_tags(qtbot) -> None:
    class Response:
        def raise_for_status(self) -> None:
            pass

        def json(self) -> dict:
            return {"tags": [{"tag": "outside"}, {"tag": "work"}]}

    class Client:
        def get(self, path: str):
            assert path == "/tags"
            return Response()

    panel = TaskPanel()
    qtbot.addWidget(panel)
    panel._http_client = Client()
    panel._available_tags = {"inside"}
    panel._nav_filter_prefix = "/Inside"

    assert panel._known_tags_for_editor() == ["inside", "outside", "work"]


def test_completion_settles_without_rebuilding_or_resetting_scroll(qtbot, monkeypatch) -> None:
    panel = TaskPanel()
    qtbot.addWidget(panel)
    panel.show_completed.setChecked(False)
    task = _add_task(panel)
    completed = panel.task_tree.currentItem()
    _add_task(panel, line=4, text="Next task")
    survivor = panel.task_tree.currentItem()
    refreshes = []
    monkeypatch.setattr(panel, "_refresh_tasks", lambda: refreshes.append(True))
    panel.task_tree.horizontalScrollBar().setRange(0, 500)
    panel.task_tree.horizontalScrollBar().setValue(50)
    panel._schedule_mutation_refresh(completion_only=True)
    panel._apply_optimistic_task_changes([task], {"status": "done"})
    assert completed.font(1).strikeOut()
    panel._finish_mutation_grace()
    assert refreshes == []
    assert panel.task_tree.topLevelItemCount() == 1
    assert panel.task_tree.currentItem() is survivor
    assert panel.task_tree.horizontalScrollBar().value() == 50
    assert panel._visible_tasks == [survivor.data(0, Qt.UserRole)]


def test_completion_keeps_done_rows_when_shown(qtbot, monkeypatch) -> None:
    panel = TaskPanel()
    qtbot.addWidget(panel)
    panel.show_completed.setChecked(True)
    task = _add_task(panel)
    item = panel.task_tree.currentItem()
    refreshes = []
    monkeypatch.setattr(panel, "_refresh_tasks", lambda: refreshes.append(True))
    panel._schedule_mutation_refresh(completion_only=True)
    panel._apply_optimistic_task_changes([task], {"status": "done"})
    panel._finish_mutation_grace()
    assert refreshes == []
    assert panel.task_tree.topLevelItem(0) is item
    assert item.font(1).strikeOut()


def test_completion_preserves_open_children(qtbot, monkeypatch) -> None:
    panel = TaskPanel()
    qtbot.addWidget(panel)
    panel.show_completed.setChecked(False)
    task = _add_task(panel)
    parent = panel.task_tree.currentItem()
    child_task = _add_task(panel, line=4, text="Open child")
    child = panel.task_tree.takeTopLevelItem(panel.task_tree.indexOfTopLevelItem(panel.task_tree.currentItem()))
    parent.addChild(child)
    monkeypatch.setattr(panel, "_refresh_tasks", lambda: None)
    panel._schedule_mutation_refresh(completion_only=True)
    panel._apply_optimistic_task_changes([task], {"status": "done"})
    panel._finish_mutation_grace()
    assert panel.task_tree.topLevelItem(0) is child
    assert panel._visible_tasks == [child_task]


def test_stale_task_cleanup_removes_row_without_fake_undo_or_editor_reload(qtbot, monkeypatch):
    panel = TaskPanel()
    qtbot.addWidget(panel)
    task = _add_task(panel)

    class Response:
        def raise_for_status(self):
            pass

        def json(self):
            return {"ok": True, "updated": 0, "removed_stale": 1, "paths": [], "undo_id": None}

    class Client:
        def post(self, *args, **kwargs):
            return Response()

    panel._http_client = Client()
    monkeypatch.setattr(panel, "_schedule_mutation_refresh", lambda **kwargs: None)
    messages, reloads = [], []
    panel.statusRequested.connect(lambda text, duration: messages.append(text))
    panel.taskDatesApplied.connect(reloads.append)
    assert panel._apply_task_mutation([task], delete=True)
    assert panel.task_tree.topLevelItemCount() == 0
    assert panel._last_undo_id is None
    assert reloads == []
    assert "stale task entry" in messages[-1]
    assert "Ctrl+Z" not in messages[-1]


def test_stale_task_error_offers_rebuild_once_with_readable_message(qtbot, monkeypatch) -> None:
    import httpx
    from PySide6.QtWidgets import QMessageBox

    panel = TaskPanel()
    qtbot.addWidget(panel)
    dialogs = []
    requests = []
    clicked = []

    def accept_rebuild(dialog):
        dialogs.append((dialog.text(), dialog.informativeText(), dialog.detailedText()))
        button = next((b for b in dialog.buttons() if b.text() == "Rebuild index"), None)
        clicked.append(button)
        return 0

    monkeypatch.setattr(QMessageBox, "exec", accept_rebuild)
    monkeypatch.setattr(QMessageBox, "clickedButton", lambda self: clicked[-1])
    panel.indexRebuildRequested.connect(lambda: requests.append(True))
    response = httpx.Response(400, request=httpx.Request("POST", "http://test/api/tasks/mutate"), json={
        "detail": {
            "message": "Task mutation blocked: Page files must share the same name as their parent folder.",
            "exception": "FileAccessError",
            "traceback": "Technical traceback",
        }
    })
    error = httpx.HTTPStatusError("Bad request", request=response.request, response=response)
    panel._show_mutation_error(error)
    assert requests == [True]
    assert "source has moved or changed" in dialogs[0][0]
    assert "Technical traceback" not in dialogs[0][0]
    assert "Technical traceback" in dialogs[0][2]
    panel._show_mutation_error(error)
    assert requests == [True]
    assert "needs attention" in dialogs[1][0]


def test_unrelated_task_error_does_not_offer_rebuild(qtbot, monkeypatch) -> None:
    from PySide6.QtWidgets import QMessageBox

    panel = TaskPanel()
    qtbot.addWidget(panel)
    dialogs = []
    monkeypatch.setattr(QMessageBox, "exec", lambda dialog: dialogs.append(dialog.text()) or 0)
    panel._show_mutation_error(ValueError("Task text cannot be empty."))
    assert dialogs == ["Task text cannot be empty."]
    assert panel._index_recovery_offered is False


def test_missing_task_source_can_cancel_recovery(qtbot, monkeypatch) -> None:
    from PySide6.QtWidgets import QMessageBox

    panel = TaskPanel()
    qtbot.addWidget(panel)
    offered = []
    requests = []
    def cancel(dialog):
        offered.extend(button.text() for button in dialog.buttons())
        return 0
    monkeypatch.setattr(QMessageBox, "exec", cancel)
    monkeypatch.setattr(QMessageBox, "clickedButton", lambda self: None)
    panel.indexRebuildRequested.connect(lambda: requests.append(True))
    panel._show_mutation_error(FileNotFoundError("/missing/page.md"))
    assert "Rebuild index" in offered
    assert requests == []
    assert panel._index_recovery_offered is False
