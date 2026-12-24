import base64
import os
import threading
import time
from types import SimpleNamespace

import httpx
import pytest
from PySide6.QtCore import QObject, QThread, QSettings, QTimer, Signal
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QMainWindow, QLineEdit

from sp.app import config
from sp.app.panel_companion import OwnerTransport, PanelCompanion, PanelHost


def wait_for(predicate):
    deadline = time.monotonic() + 20
    while not predicate() and time.monotonic() < deadline:
        QTest.qWait(10)
    assert predicate()


@pytest.mark.parametrize("worker", [False, True])
def test_http_bridge_preserves_owner_auth_and_runs_on_gui_thread(qapp, monkeypatch, worker):
    requests, threads = [], []
    def respond(request):
        requests.append(request)
        return httpx.Response(200, json={"text": "Task notes", "ok": True})
    owner = SimpleNamespace(http=httpx.Client(base_url="https://vault.test", headers={"authorization": "Bearer test-token"},
                                              transport=httpx.MockTransport(respond)))
    proxy = SimpleNamespace(owner=owner)
    monkeypatch.setattr(config, "get_active_vault", lambda: "/vault")
    class Host(QObject):
        state = {"active_vault": "/vault"}
        def request(self, action, *args):
            assert action == "http"
            threads.append(QThread.currentThread() == qapp.thread())
            return PanelCompanion._http(proxy, *args)
    host = Host()
    client = httpx.Client(base_url="http://stillpoint-owner", transport=OwnerTransport(host))
    result = []
    def call():
        response = client.post("/api/tasks/mutate?scope=all", json={"text": "Updated task"})
        response.raise_for_status()
        result.append(response.json())
    if worker:
        thread = threading.Thread(target=call)
        thread.start()
        wait_for(lambda: not thread.is_alive())
        thread.join()
    else:
        call()
    assert result == [{"text": "Task notes", "ok": True}]
    assert threads == [True]
    assert requests[0].url == "https://vault.test/api/tasks/mutate?scope=all"
    assert requests[0].headers["authorization"] == "Bearer test-token"
    assert requests[0].content == b'{"text":"Updated task"}'
    client.close()
    owner.http.close()


def test_http_bridge_rejects_actions_for_previous_vault(monkeypatch):
    monkeypatch.setattr(config, "get_active_vault", lambda: "/new-vault")
    response = PanelCompanion._http(SimpleNamespace(), "POST", "/api/tasks/mutate", "", "", "/old-vault")
    assert response["status"] == 409
    assert b"active vault changed" in base64.b64decode(response["body"])


@pytest.mark.parametrize("kind,method,enabled", [
    ("calendar", "GET", True), ("calendar", None, True),
    ("calendar", "POST", False), ("tasks", "GET", False),
])
def test_calendar_background_reads_keep_window_enabled(qapp, qtbot, kind, method, enabled):
    class Socket(QObject):
        disconnected = Signal()
    class Channel(QObject):
        received = Signal(dict)
        def __init__(self):
            super().__init__()
            self.socket = Socket()
            self.enabled_during_request = []
        def send(self, message):
            self.enabled_during_request.append(host.window.isEnabled())
            QTimer.singleShot(0, lambda: self.received.emit(dict(
                type="response", id=message["id"], result={"ok": True})))
    channel = Channel()
    host = PanelHost(qapp, channel, kind)
    host.window = QMainWindow()
    editor = QLineEdit(host.window)
    host.window.setCentralWidget(editor)
    qtbot.addWidget(host.window)
    editor.setFocus()
    args = ("http", method, "/api/tasks", "", "", "/vault") if method else ("sync",)
    assert host.request(*args) == {"ok": True}
    assert channel.enabled_during_request == [enabled]
    assert host.window.isEnabled()
    if enabled:
        assert editor.hasFocus()


@pytest.mark.parametrize("kind", ["tasks", "calendar"])
def test_opening_panel_again_surfaces_existing_process(monkeypatch, kind):
    from sp.app import panel_companion
    from sp.app.ui.main_window import MainWindow
    calls = []
    class Companion(QObject):
        finished = Signal()
        _finished = False
        def __init__(self, owner, kind): super().__init__()
        def refresh(self): calls.append("refresh")
        def present(self): calls.append("present")
    monkeypatch.setattr(panel_companion, "PanelCompanion", Companion)
    owner = SimpleNamespace(_detached_task_panels=[], _detached_calendar_panels=[])
    MainWindow._open_panel_companion(owner, kind)
    MainWindow._open_panel_companion(owner, kind)
    panels = owner._detached_task_panels if kind == "tasks" else owner._detached_calendar_panels
    assert len(panels) == 1
    assert calls == ["present", "refresh", "present"]
    panels[0].finished.emit()
    assert panels == []


def test_owner_background_read_does_not_block_gui(qapp, monkeypatch):
    network_threads, sent = [], []
    def respond(request):
        network_threads.append(QThread.currentThread() == qapp.thread())
        return httpx.Response(200, json={"items": []})
    class Proxy(QObject):
        _read_finished = Signal(dict)
        _perform_http = staticmethod(PanelCompanion._perform_http)
        _message = PanelCompanion._message
        _deliver_read = PanelCompanion._deliver_read
        def __init__(self):
            super().__init__()
            self._finished = False
            self.owner = SimpleNamespace(http=httpx.Client(base_url="http://vault.test", transport=httpx.MockTransport(respond)))
            self.channel = SimpleNamespace(send=sent.append)
            self._read_finished.connect(self._deliver_read)
    proxy = Proxy()
    monkeypatch.setattr(config, "get_active_vault", lambda: "/vault")
    proxy._message(dict(type="request", id="read", action="http", args=["GET", "/api/tasks", "", "", "/vault"]))
    wait_for(lambda: bool(sent))
    assert network_threads == [False]
    assert sent[0]["id"] == "read"
    assert sent[0]["result"]["status"] == 200
    proxy.owner.http.close()


@pytest.mark.parametrize("kind", ["tasks", "calendar"])
def test_panel_restores_saved_position_and_size(qtbot, qapp, tmp_path, monkeypatch, kind):
    from sp.app import diagram_editor_process
    monkeypatch.setattr(config, "GLOBAL_CONFIG", tmp_path / "preferences.json")
    settings = QSettings(str(tmp_path / "geometry.ini"), QSettings.IniFormat)
    monkeypatch.setattr(diagram_editor_process, "QSettings", lambda *args: settings)
    class Socket(QObject):
        disconnected = Signal()
        def waitForBytesWritten(self, *args): return True
    class Channel(QObject):
        received = Signal(dict)
        def __init__(self, state):
            super().__init__()
            self.socket = Socket()
            self.state = state
        def send(self, message):
            if message["type"] == "request":
                if message["action"] == "sync":
                    result = self.state
                else:
                    result = dict(status=200, headers={"content-type": "application/json"},
                                  body=base64.b64encode(b'{"items":[]}').decode())
                QTimer.singleShot(0, lambda: self.received.emit(dict(type="response", id=message["id"], result=result)))
    owner = SimpleNamespace(current_path=None, vault_root=str(tmp_path), _remote_mode=False,
                            _local_vault_root=lambda: None)
    monkeypatch.setattr(config, "get_active_vault", lambda: None)
    state = PanelCompanion.snapshot(owner, kind)
    hosts = []
    try:
        for reopen in (False, True):
            host = PanelHost(qapp, Channel(state), kind)
            hosts.append(host)
            host.build(state)
            qtbot.addWidget(host.window)
            if not reopen:
                host.window.setGeometry(30, 40, 740, 700)
                QTest.qWait(50)
                expected = host.window.geometry()
            else:
                QTest.qWait(50)
                # Qt can enlarge a restored window to fit the current layout.
                assert host.window.geometry().topLeft() == expected.topLeft()
                assert host.window.width() == expected.width()
                assert host.window.height() >= expected.height()
                assert not host.window.isFullScreen()
            host.window.close()
            if not reopen:
                # Verify the saved size independently of the responsive
                # Calendar's minimum-height changes during reopening.
                probe = QMainWindow()
                saved = settings.value(f"{host.geometry.prefix}/geometry")
                assert probe.restoreGeometry(diagram_editor_process.StandaloneGeometryStore._bytes(saved))
                assert probe.size() == expected.size()
                probe.deleteLater()
    finally:
        for host in reversed(hosts):
            config.reset_active_vault_context(host._vault_context)
            host.deleteLater()


@pytest.mark.parametrize("kind", ["tasks", "calendar"])
def test_panel_runs_in_separate_process_with_own_icon(qtbot, tmp_path, monkeypatch, kind):
    owner = QMainWindow()
    qtbot.addWidget(owner)
    owner.current_path = None
    owner.vault_root = str(tmp_path)
    owner._local_vault_root = lambda: None
    owner._remote_mode = False
    for name in ("_on_task_dates_will_apply", "_on_task_dates_applied", "_open_page_editor_window",
                 "_handle_page_about_to_be_deleted", "_remove_deleted_paths_from_history"):
        setattr(owner, name, lambda *args: None)
    owner.http = httpx.Client(base_url="http://vault.test", transport=httpx.MockTransport(
        lambda request: httpx.Response(200, json={"items": []})))
    monkeypatch.setattr(config, "get_active_vault", lambda: None)
    proxy = PanelCompanion(owner, kind)
    ready, exited = [], []
    proxy.ready.connect(lambda: ready.append(True))
    proxy.exited.connect(lambda: exited.append(True))
    try:
        proxy.present()
        wait_for(lambda: bool(ready))
        assert proxy.process.processId() != os.getpid()
        assert proxy.application_name == f"StillPoint {kind.title()}"
        assert proxy.has_application_icon
        proxy.refresh()
        if kind == "tasks":
            proxy.focus_first_task()
            proxy.focus_search()
        proxy.close()
        wait_for(lambda: bool(exited))
        assert not owner._companion_windows
        assert owner.isVisible()
    finally:
        if not exited:
            proxy.process.kill()
            proxy.process.waitForFinished(3000)
        owner.http.close()


@pytest.mark.parametrize("kind", ["tasks", "calendar"])
def test_remote_task_fetch_crosses_process_channel(qtbot, tmp_path, kind):
    owner = QMainWindow()
    qtbot.addWidget(owner)
    owner.current_path = None
    owner.vault_root = str(tmp_path)
    owner._local_vault_root = lambda: None
    owner._remote_mode = True
    for name in ("_on_task_dates_will_apply", "_on_task_dates_applied", "_open_page_editor_window",
                 "_handle_page_about_to_be_deleted", "_remove_deleted_paths_from_history"):
        setattr(owner, name, lambda *args: None)
    requests = []
    def respond(request):
        requests.append(request.url.path)
        return httpx.Response(200, json={"items": []})
    owner.http = httpx.Client(base_url="https://vault.test", transport=httpx.MockTransport(respond))
    token = config.push_active_vault_context(str(tmp_path))
    proxy = PanelCompanion(owner, kind)
    ready, exited = [], []
    proxy.ready.connect(lambda: ready.append(True))
    proxy.exited.connect(lambda: exited.append(True))
    try:
        proxy.present()
        wait_for(lambda: bool(ready))
        wait_for(lambda: "/api/tasks" in requests)
        proxy.close()
        wait_for(lambda: bool(exited))
    finally:
        if not exited:
            proxy.process.kill()
            proxy.process.waitForFinished(3000)
        owner.http.close()
        config.reset_active_vault_context(token)
