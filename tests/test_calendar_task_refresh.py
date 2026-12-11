"""Calendar task snapshots must follow mutations outside the calendar itself."""
from copy import deepcopy
import threading
import time
from types import MethodType, SimpleNamespace

import httpx
import pytest
from PySide6.QtCore import QDate
from PySide6.QtTest import QTest

from sp.app import config
from sp.app.panel_companion import PanelHost
from sp.app.ui.calendar_panel import CalendarPanel
from sp.app.ui.main_window import MainWindow
from sp.app.ui.tabbed_right_panel import TabbedRightPanel
from sp.app.ui.task_panel import TaskPanel


DAY = QDate(2026, 3, 10)


def wait_for(predicate):
    deadline = time.monotonic() + 3
    while not predicate() and time.monotonic() < deadline:
        QTest.qWait(10)
    assert predicate()


@pytest.fixture
def calendar(qtbot, tmp_path, monkeypatch):
    monkeypatch.setattr(config, "GLOBAL_CONFIG", tmp_path / "preferences.json")
    token = config.push_active_vault_context(str(tmp_path))
    state = {"task": dict(id="task-1", path="/note.md", line=1, text="Call Sarah",
                          status="todo", due="2026-03-01", priority=0), "reads": 0}

    def respond(request):
        if request.method == "POST":
            assert request.url.path == "/api/tasks/mutate"
            state["task"]["status"] = "done"
            return httpx.Response(200, json={"paths": ["/note.md"]})
        assert request.url.path == "/api/tasks"
        state["reads"] += 1
        tasks = [deepcopy(state["task"])] if state["task"]["status"] != "done" else []
        return httpx.Response(200, json={"items": tasks})

    client = httpx.Client(base_url="http://vault.test", transport=httpx.MockTransport(respond))
    panel = CalendarPanel(http_client=client)
    panel.vault_root = str(tmp_path)
    qtbot.addWidget(panel)
    # Exercise real API caching and task rows without unrelated journal queries.
    monkeypatch.setattr(panel, "_refresh_now", lambda: panel._update_due_tasks([DAY]))
    panel._refresh_timer.timeout.disconnect()
    panel._refresh_timer.timeout.connect(panel._refresh_now)
    try:
        panel.refresh_tasks()
        wait_for(lambda: panel._due_task_count == 1)
        yield panel, state, client
    finally:
        panel._mutation_refresh_timer.stop()
        panel._api_task_result_timer.stop()
        panel._refresh_timer.stop()
        client.close()
        config.reset_active_vault_context(token)


def _right_panel(panel):
    right = SimpleNamespace(calendar_panel=panel, task_panel=None,
                            _pending_calendar_refresh=False, _pending_calendar_vault_root=None,
                            _pending_calendar_path=None, _pending_calendar_date=None,
                            _is_calendar_tab_active=lambda: True,
                            _is_panel_currently_visible=lambda child: child.isVisible())
    right.refresh_calendar_tasks = MethodType(TabbedRightPanel.refresh_calendar_tasks, right)
    return right


def test_completing_task_in_task_panel_removes_calendar_overdue_row(calendar, qtbot, monkeypatch):
    panel, state, client = calendar
    tasks = TaskPanel()
    qtbot.addWidget(tasks)
    tasks.set_http_client(client)
    monkeypatch.setattr(tasks, "_schedule_mutation_refresh", lambda **kwargs: None)
    right = _right_panel(panel)
    detached_refreshes = []
    owner = SimpleNamespace(right_panel=right, current_path=None, _page_windows=[],
                            _normalize_task_date_paths=lambda paths: set(paths),
                            _refresh_detached_calendar_panels=lambda: detached_refreshes.append(True))
    tasks.taskDatesApplied.connect(lambda paths: MainWindow._on_task_dates_applied(owner, paths))
    before_reads = state["reads"]
    selected_date = panel.calendar.selectedDate()
    assert tasks._apply_task_mutation([deepcopy(state["task"])], status="done")
    wait_for(lambda: state["reads"] > before_reads and panel._due_task_count == 0)
    assert detached_refreshes == [True]
    assert state["task"]["status"] == "done"
    assert panel.calendar.selectedDate() == selected_date


def test_calendar_completion_notifies_owner_before_and_after_source_changes(calendar):
    panel, state, _ = calendar
    path = config.get_active_vault()
    from pathlib import Path

    source = Path(path) / "Note" / "Note.md"
    source.parent.mkdir()
    panel.http = None
    source.write_text("- [ ] Call Sarah\n")
    notifications = []
    def prepare(paths):
        notifications.append(("before", paths))
        # The owner can flush unsaved page text before the calendar rewrites it.
        source.write_text("- [ ] Call Sarah\nNew editor text\n")
    def applied(paths):
        notifications.append(("after", paths))
        assert source.read_text() == "- [x] Call Sarah\nNew editor text\n"
        state["task"]["status"] = "done"
    panel.taskDatesWillApply.connect(prepare)
    panel.taskDatesApplied.connect(applied)
    panel._set_tasks_completed([{"path": "/Note/Note.md", "line": 1}], True)
    assert notifications == [("before", ["/Note/Note.md"]), ("after", ["/Note/Note.md"])]


def test_hidden_calendar_invalidates_cache_and_fetches_when_tab_opens(calendar):
    panel, state, _ = calendar
    panel.hide()
    right = _right_panel(panel)
    state["task"]["status"] = "done"
    before_reads = state["reads"]
    TabbedRightPanel.refresh_tasks(right)
    assert panel._api_task_stale == {(False, False, False)}
    assert right._pending_calendar_refresh
    QTest.qWait(50)
    assert state["reads"] == before_reads
    panel.show()
    TabbedRightPanel._sync_calendar_tab_state(right)
    wait_for(lambda: state["reads"] > before_reads and panel._due_task_count == 0)


def test_detached_calendar_state_refresh_discards_same_page_task_snapshot(calendar, qapp):
    panel, state, _ = calendar
    snapshot = dict(active_vault=config.get_active_vault(), theme="dark", accent=None, task_revision=0,
                    font=qapp.font().toString(), vi=False, read_only=False, remote=False,
                    vault_root=panel.vault_root, path=None, font_size=12)
    host = SimpleNamespace(state=snapshot, _vault_context=object(), kind="calendar", panel=panel,
                           window=SimpleNamespace(), _appearance=(snapshot["active_vault"],
                           snapshot["theme"], snapshot["accent"], snapshot["font"]))
    state["task"]["status"] = "done"
    before_reads = state["reads"]
    PanelHost.update(host, dict(snapshot, task_revision=1))
    wait_for(lambda: state["reads"] > before_reads and panel._due_task_count == 0)


def test_forced_calendar_refresh_reloads_task_data(calendar):
    panel, state, _ = calendar
    state["task"]["status"] = "done"
    before_reads = state["reads"]
    panel.refresh(force=True)
    wait_for(lambda: state["reads"] > before_reads and panel._due_task_count == 0)


def test_unchanged_detached_calendar_state_does_not_reload_tasks(calendar, qapp):
    panel, state, _ = calendar
    snapshot = dict(active_vault=config.get_active_vault(), theme="dark", accent=None, task_revision=3,
                    font=qapp.font().toString(), vi=False, read_only=False, remote=False,
                    vault_root=panel.vault_root, path=None, font_size=12)
    host = SimpleNamespace(state=snapshot, _vault_context=object(), kind="calendar", panel=panel,
                           window=SimpleNamespace(), _appearance=(snapshot["active_vault"],
                           snapshot["theme"], snapshot["accent"], snapshot["font"]))
    current = panel.tasks_due_list.topLevelItem(0).child(0)
    reads = state["reads"]
    PanelHost.update(host, dict(snapshot))
    QTest.qWait(250)
    assert state["reads"] == reads
    assert panel.tasks_due_list.topLevelItem(0).child(0) is current


def test_completed_tasks_never_render_in_overdue_section(calendar, monkeypatch):
    panel, state, _ = calendar
    done = dict(state["task"], id="done", status="done", text="Already completed")
    monkeypatch.setattr(panel, "_fetch_tasks_api", lambda **kwargs: [done, state["task"]])
    panel._update_due_tasks([DAY])
    assert panel._due_task_count == 1
    overdue = panel.tasks_due_list.topLevelItem(0)
    assert overdue.text(0) == "Overdue"
    assert overdue.childCount() == 1
    assert overdue.child(0).text(1) == "Call Sarah"


def test_tag_selection_reuses_api_snapshot_and_survives_task_refresh(calendar):
    panel, state, _ = calendar
    state["task"]["tags"] = ["work"]
    before_reads = state["reads"]
    panel.refresh_tasks()
    wait_for(lambda: state["reads"] > before_reads and panel._due_task_count == 1 and not panel._api_task_stale)
    before_reads = state["reads"]
    panel._set_task_tag_filter({"home"})
    assert panel._due_task_count == 0
    panel._set_task_tag_filter({"work"})
    assert panel._due_task_count == 1
    assert state["reads"] == before_reads
    state["task"]["status"] = "done"
    panel.refresh_tasks()
    wait_for(lambda: state["reads"] > before_reads and panel._due_task_count == 0)
    assert panel._task_tags == {"work"}
    assert panel.tag_filter_btn.isChecked()


@pytest.mark.parametrize("failed", [False, True])
def test_fetch_started_before_task_change_cannot_touch_new_cache(calendar, failed):
    panel, _, _ = calendar
    started, release = threading.Event(), threading.Event()

    def respond(request):
        started.set()
        assert release.wait(3)
        return httpx.Response(500 if failed else 200, json={"items": [{"status": "todo"}]})

    with httpx.Client(base_url="http://old.test", transport=httpx.MockTransport(respond)) as client:
        panel.http = client
        old_results = panel._api_task_result_queue
        key = (False, False, False)
        panel._queue_task_fetch(key, {})
        try:
            wait_for(started.is_set)
            panel.refresh_tasks(defer_refresh=True)
            retained_cache = deepcopy(panel._api_task_cache)
            panel._api_task_inflight.add(key)  # A newer request owns this key now.
        finally:
            release.set()
        wait_for(lambda: not old_results.empty())
        panel._drain_task_fetch_results()
        assert panel._api_task_cache == retained_cache
        assert key in panel._api_task_inflight
        assert panel._api_tasks_global_error_until == 0
