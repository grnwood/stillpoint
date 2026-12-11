"""Detached Calendar keyboard task editing survives owner IPC and late refreshes."""
import json
import time
from types import SimpleNamespace

import httpx
import pytest
from PySide6.QtCore import QDate, QObject, QSettings, QTimer, Qt, Signal
from PySide6.QtGui import QTextCursor
from PySide6.QtTest import QTest

from sp.app import config, indexer
from sp.app.panel_companion import PanelCompanion, PanelHost
from sp.app.task_mutations import TaskMutationTarget, mutate_task
from sp.app.ui.task_quick_editor import TaskQuickEditor


def wait_for(predicate):
    deadline = time.monotonic() + 4
    while not predicate() and time.monotonic() < deadline:
        QTest.qWait(10)
    assert predicate()


@pytest.mark.parametrize("save,background_refresh", [(True, True), (False, True), (False, False)])
def test_keyboard_edit_returns_to_detached_calendar_after_ipc_and_refresh(
        qapp, qtbot, tmp_path, monkeypatch, save, background_refresh):
    from sp.app import diagram_editor_process
    settings = QSettings(str(tmp_path / "geometry.ini"), QSettings.IniFormat)
    monkeypatch.setattr(diagram_editor_process, "QSettings", lambda *args: settings)
    monkeypatch.setattr(config, "GLOBAL_CONFIG", tmp_path / "preferences.json")
    token = config.push_active_vault_context(str(tmp_path))
    page = tmp_path / "Page" / "Page.md"
    page.parent.mkdir()
    page.write_text("- [ ] Alpha\n- [ ] Beta\n- [ ] Gamma\n")
    indexer.index_page("/Page/Page.md", page.read_text())
    owner = SimpleNamespace(current_path="/Page/Page.md", vault_root=str(tmp_path),
                            _local_vault_root=lambda: str(tmp_path), _remote_mode=False)
    state = PanelCompanion.snapshot(owner, "calendar")
    state["vi"] = True
    actions = []
    task_reads = []
    def respond(request):
        if request.url.path == "/api/tasks/mutate":
            payload = json.loads(request.content)
            for target in payload.pop("targets"):
                mutate_task(tmp_path, TaskMutationTarget(**target), **payload)
            return httpx.Response(200, json={"paths": ["/Page/Page.md"]})
        if request.url.path == "/api/tasks":
            task_reads.append(True)
            tasks = [dict(task, path="/Page/Page.md")
                     for task in indexer.extract_tasks("/Page/Page.md", page.read_text())]
            return httpx.Response(200, json={"items": tasks})
        if request.url.path == "/api/file/raw":
            return httpx.Response(200, content=page.read_bytes())
        return httpx.Response(200, json={"items": [], "tags": []})
    client = httpx.Client(base_url="http://owner.test", transport=httpx.MockTransport(respond))
    class Socket(QObject):
        disconnected = Signal()
        def waitForBytesWritten(self, *args):
            return True
    class Channel(QObject):
        received = Signal(dict)
        def __init__(self):
            super().__init__()
            self.socket = Socket()
        def send(self, message):
            if message["type"] != "request":
                return
            action, args = message["action"], message["args"]
            actions.append(action)
            if action == "http":
                result = PanelCompanion._perform_http(client, *args[:-1])
            elif action == "sync":
                result = state
            else:
                result = {"ok": True}
            if action == "applied":
                QTimer.singleShot(30, lambda: self.received.emit(dict(type="state", state=state)))
            QTimer.singleShot(10, lambda: self.received.emit(dict(
                type="response", id=message["id"], result=result)))
    host = PanelHost(qapp, Channel(), "calendar")
    errors = []
    try:
        host.build(state)
        qtbot.addWidget(host.window)
        panel = host.panel
        wait_for(lambda: len(panel._visible_items()) == 3)
        wait_for(panel.calendar_view.hasFocus)
        assert panel.calendar.selectedDate() == QDate.currentDate()
        panel.tasks_due_list.setCurrentItem(panel._visible_items()[0])
        panel.tasks_due_list.setFocus()
        wait_for(panel.tasks_due_list.hasFocus)
        reads_before_edit = len(task_reads)
        resets = []
        panel.tasks_due_list.model().modelReset.connect(lambda: resets.append(True))
        def edit():
            dialog = next((w for w in panel.findChildren(TaskQuickEditor) if w.isVisible()), None)
            if dialog is None:
                QTimer.singleShot(10, edit)
                return
            try:
                # A background snapshot arriving while the editor is open must
                # not disable its parent or erase the keyboard return position.
                if background_refresh:
                    panel.refresh_tasks()
                    QTest.qWait(300)
                assert dialog.isEnabled()
                if save:
                    cursor = dialog.text_edit.textCursor()
                    cursor.movePosition(QTextCursor.Start)
                    cursor.insertText("Edited ")
                    dialog.accept()
                else:
                    dialog.reject()
            except BaseException as exc:
                errors.append(exc)
                if dialog:
                    dialog.done(0)
        QTimer.singleShot(0, edit)
        QTest.keyClick(panel.tasks_due_list, Qt.Key_E)
        if errors:
            raise errors[0]
        QTest.qWait(500)  # include the activation sync and owner state update
        wait_for(lambda: panel.tasks_due_list.hasFocus() and panel._current_row_data() is not None)
        assert panel._current_row_data()["text"] == ("Edited Alpha" if save else "Alpha")
        QTest.keyClick(panel.tasks_due_list, Qt.Key_J)
        assert panel._current_row_data()["text"] == "Beta"
        assert "calendar_task_edit_finished" in actions
        assert "activate" not in actions
        if not save and not background_refresh:
            assert len(task_reads) == reads_before_edit
            assert resets == []
            panel.calendar.setSelectedDate(QDate.currentDate().addDays(-10))
            host.message(dict(type="present"))
            wait_for(panel.tasks_due_list.hasFocus)
            assert panel.calendar.selectedDate() == QDate.currentDate().addDays(-10)
            assert panel._current_row_data()["text"] == "Beta"
    finally:
        host._sync_timer.stop()
        host._state_timer.stop()
        if hasattr(host, "panel"):
            host.panel._mutation_refresh_timer.stop()
            host.panel._refresh_timer.stop()
            host.panel._api_task_result_timer.stop()
            host.panel._selection_detail_timer.stop()
            host.window.close()
            config.reset_active_vault_context(host._vault_context)
        client.close()
        config.reset_active_vault_context(token)


def test_calendar_edit_acknowledgement_follows_owner_reload(qapp):
    order = []
    timer = QTimer()
    timer.setSingleShot(True)
    timer.start(1000)
    class Proxy(QObject):
        kind = "calendar"
        _finished = False
        _deliver_read = PanelCompanion._deliver_read
    proxy = Proxy()
    proxy.channel = SimpleNamespace(send=lambda message: order.append("response"))
    def flush():
        order.append("reload")
        QTimer.singleShot(0, lambda: order.append("owner focus settled"))
    proxy.owner = SimpleNamespace(_task_editor_reload_timer=timer, _flush_task_editor_reload=flush)
    PanelCompanion._message(proxy, dict(type="request", action="calendar_task_edit_finished", id="edit"))
    assert not timer.isActive()
    assert order == ["reload"]
    wait_for(lambda: len(order) == 3)
    assert order == ["reload", "owner focus settled", "response"]
