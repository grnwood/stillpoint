import base64
import os
from types import SimpleNamespace

import httpx
from PySide6.QtCore import QObject, QSettings, QTimer, Signal
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QMainWindow

from sp.app import config
from sp.app.ai_companion import AICompanion, AIHost
from tests.test_panel_companion import wait_for


def test_open_ai_again_surfaces_existing_process(monkeypatch):
    from sp.app import ai_companion
    from sp.app.ui.main_window import MainWindow
    calls = []
    class Companion(QObject):
        finished = Signal()
        _finished = False
        def __init__(self, owner): super().__init__()
        def present(self): calls.append("present")
        def refresh(self): calls.append("refresh")
        def focus_input(self): calls.append("focus")
    monkeypatch.setattr(config, "load_enable_ai_chats", lambda: True)
    monkeypatch.setattr(ai_companion, "AICompanion", Companion)
    owner = SimpleNamespace(right_panel=SimpleNamespace(ai_chat_panel=None),
                            _clear_detached_ai_chat=lambda: calls.append("clear"))
    MainWindow._open_ai_chat_window(owner, detached_only=True)
    companion = owner._ai_companion
    MainWindow._open_ai_chat_window(owner, detached_only=True)
    assert owner._ai_companion is companion
    assert calls == ["present", "refresh", "present", "focus"]
    companion.finished.emit()
    assert owner._ai_companion is None
    assert calls[-1] == "clear"


def owner_for(tmp_path):
    owner = QMainWindow()
    owner.current_path = None
    owner.vault_root = str(tmp_path)
    owner._local_vault_root = lambda: str(tmp_path)
    owner._remote_mode = False
    owner.api_base = "https://vault.test"
    owner.right_panel = SimpleNamespace(get_ai_font_size=lambda: 13)
    owner._chat_editor_context_text = lambda path: "Unsaved editor context"
    owner._on_ai_chat_navigate = lambda path: None
    owner._on_ai_chat_page_written = lambda path: None
    owner.http = httpx.Client(base_url=owner.api_base, transport=httpx.MockTransport(
        lambda request: httpx.Response(200, json={"items": [], "tree": []})))
    return owner


def test_ai_runs_in_separate_process(qtbot, tmp_path):
    from sp.app.ui.ai_chat_panel import AIChatPanel, AIChatStore
    owner = owner_for(tmp_path)
    qtbot.addWidget(owner)
    token = config.push_active_vault_context(str(tmp_path))
    rail = AIChatPanel(store=AIChatStore(vault_root=str(tmp_path)))
    qtbot.addWidget(rail)
    owner.right_panel.ai_chat_panel = rail
    rail.input_edit.setPlainText("Keep my draft")
    proxy = AICompanion(owner)
    ready, exited = [], []
    proxy.ready.connect(lambda: ready.append(True))
    proxy.exited.connect(lambda: exited.append(True))
    try:
        proxy.focus_input()  # Queue before the process connects.
        proxy.present()
        wait_for(lambda: bool(ready))
        assert proxy.process.processId() != os.getpid()
        assert proxy.application_name == "StillPoint AI Chat"
        assert proxy.has_application_icon
        def listed_chat_ids():
            from PySide6.QtWidgets import QTreeWidgetItemIterator
            result = set()
            iterator = QTreeWidgetItemIterator(rail.chat_tree)
            while iterator.value() is not None:
                data = iterator.value().data(0, 256) or {}
                if data.get("type") == "chat":
                    result.add(data["id"])
                iterator += 1
            return result
        before = listed_chat_ids()
        proxy.open_chat_for_page(None)
        wait_for(lambda: len(listed_chat_ids()) > len(before))
        assert rail.input_edit.toPlainText() == "Keep my draft"
        proxy.refresh()
        proxy.close()
        wait_for(lambda: bool(exited))
        assert owner.isVisible()
    finally:
        if not exited:
            proxy.process.kill()
            proxy.process.waitForFinished(3000)
        owner.http.close()
        config.reset_active_vault_context(token)


def test_ai_geometry_context_and_commands(qtbot, qapp, tmp_path, monkeypatch):
    from sp.app import diagram_editor_process
    settings = QSettings(str(tmp_path / "geometry.ini"), QSettings.IniFormat)
    monkeypatch.setattr(diagram_editor_process, "QSettings", lambda *args: settings)
    class Socket(QObject):
        disconnected = Signal()
        def waitForBytesWritten(self, *args): return True
    class Channel(QObject):
        received = Signal(dict)
        def __init__(self):
            super().__init__()
            self.socket = Socket()
        def send(self, message):
            if message["type"] == "request":
                result = "Unsaved editor context" if message["action"] == "context" else dict(
                    status=200, headers={"content-type": "application/json"},
                    body=base64.b64encode(b'{"items":[],"tree":[]}').decode())
                QTimer.singleShot(0, lambda: self.received.emit(dict(
                    type="response", id=message["id"], result=result)))
    owner = owner_for(tmp_path)
    qtbot.addWidget(owner)
    token = config.push_active_vault_context(str(tmp_path))
    state = AICompanion.snapshot(owner)
    hosts = []
    try:
        for reopen in (False, True):
            host = AIHost(qapp, Channel())
            hosts.append(host)
            host.build(state)
            qtbot.addWidget(host.window)
            assert host.panel._read_context_page("/page.md") == "Unsaved editor context"
            host.message(dict(type="chat_command", name="set_current_page", args=["/other.md"]))
            QTest.qWait(10)
            assert host.panel.current_page_path == "/other.md"
            host.panel.input_edit.setPlainText("Keep this draft")
            host.update(state)
            assert host.panel.input_edit.toPlainText() == "Keep this draft"
            if not reopen:
                host.window.setGeometry(30, 40, 740, 700)
                QTest.qWait(50)
                expected = host.window.geometry()
            else:
                assert host.window.geometry() == expected
            host.window.close()
    finally:
        for host in reversed(hosts):
            config.reset_active_vault_context(host._vault_context)
        config.reset_active_vault_context(token)
        owner.http.close()
