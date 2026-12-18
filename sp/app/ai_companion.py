"""Independent AI chat window with owner-provided vault access and live context."""
import httpx
from PySide6.QtCore import QEvent, QTimer
from PySide6.QtGui import QFont, QKeySequence, QShortcut
from PySide6.QtWidgets import QApplication, QMainWindow

from . import config
from .panel_companion import PanelCompanion, PanelHost, OwnerTransport
from .quick_capture_companion import QuickCaptureCompanion, pack, unpack


class AICompanion(PanelCompanion):
    def __init__(self, owner):
        self.kind = "ai"
        self._commands = []
        QuickCaptureCompanion.__init__(self, owner, self.snapshot(owner), capture=lambda: None,
            undo=lambda: None, open_capture=lambda: None, select_vault=lambda: None, _kind="ai")
        self.callbacks = dict(http=self._http, sync=lambda: self.snapshot(owner),
            context=owner._chat_editor_context_text, navigate=owner._on_ai_chat_navigate,
            written=owner._on_ai_chat_page_written)
        self._read_finished.connect(self._deliver_read)
        self._rail_panel = getattr(owner.right_panel, "ai_chat_panel", None)
        if self._rail_panel is not None:
            self._rail_panel.chatListChanged.connect(self._rail_list_changed)
            self.finished.connect(self._disconnect_rail)

    def _rail_list_changed(self, database_path):
        self._command("refresh_chat_list", database_path)

    def _disconnect_rail(self):
        if self._rail_panel is not None:
            self._rail_panel.chatListChanged.disconnect(self._rail_list_changed)

    def _refresh_rail(self, database_path):
        panel = getattr(self.owner.right_panel, "ai_chat_panel", None)
        if panel is not None:
            panel.refresh_chat_list(database_path)

    @staticmethod
    def snapshot(owner, kind=None):
        state = PanelCompanion.snapshot(owner, "ai")
        state.update(api_base=owner.api_base, chat_font_size=owner.right_panel.get_ai_font_size(),
                     chat_font_family=config.load_ai_chat_font_family())
        return state

    def refresh(self):
        self.state = self.snapshot(self.owner)
        self._send_state()

    def _command(self, name, *args):
        message = dict(type="chat_command", name=name, args=pack(args))
        if self.channel is None:
            self._commands.append(message)
        elif not self._finished:
            self.channel.send(message)

    def _message(self, message):
        if message.get("type") == "chat_list_changed":
            self._refresh_rail(message["database_path"])
            return
        super()._message(message)
        if message.get("type") == "ready":
            if self._rail_panel is not None:
                path = str(self._rail_panel.store.db_path.resolve())
                self._refresh_rail(path)
                self._rail_list_changed(path)
            for command in self._commands:
                self.channel.send(command)
            self._commands.clear()

    def set_current_page(self, path): self._command("set_current_page", path)
    def open_chat_for_page(self, path): self._command("open_chat_for_page", path)
    def send_text_message(self, text): self._command("send_text_message", text)
    def send_action_message(self, *args): self._command("send_action_message", *args)
    def set_font_family(self, family): self._command("set_font_family", family)
    def focus_input(self): self._command("focus_input")
    def showNormal(self): self.present()
    def raise_(self): self.present()
    def activateWindow(self): self.present()


class AIHost(PanelHost):
    COMMANDS = {"set_current_page", "open_chat_for_page", "send_text_message",
                "send_action_message", "set_font_family", "focus_input", "refresh_chat_list"}

    def __init__(self, app, channel):
        super().__init__(app, channel, "ai")
        self._commands = []
        self._command_timer = QTimer(self)
        self._command_timer.setSingleShot(True)
        self._command_timer.timeout.connect(self._run_commands)

    def message(self, message):
        if message.get("type") == "chat_command":
            if message.get("name") in self.COMMANDS:
                self._commands.append(message)
                self._command_timer.start(0)
        else:
            super().message(message)

    def _run_commands(self):
        if self.pending or QApplication.activeModalWidget() is not None:
            self._command_timer.start(50)
            return
        while self._commands:
            message = self._commands.pop(0)
            getattr(self.panel, message["name"])(*unpack(message["args"]))

    def _apply_queued_state(self):
        if self.panel._has_active_operation():
            self._state_timer.start(100)
            return
        super()._apply_queued_state()

    def update(self, state):
        old = getattr(self, "state", {})
        self.state = state
        changed = not hasattr(self, "_vault_context") or old.get("active_vault") != state["active_vault"]
        if changed:
            if hasattr(self, "_vault_context"):
                config.reset_active_vault_context(self._vault_context)
            self._vault_context = config.push_active_vault_context(state["active_vault"])
        appearance = (state["active_vault"], state["theme"], state["accent"], state["font"])
        if getattr(self, "_appearance", None) != appearance:
            from .ui.theme import reload_theme, apply_qt_palette
            self._appearance = appearance
            font = QFont()
            font.fromString(state["font"])
            self.app.setFont(font)
            reload_theme()
            apply_qt_palette(self.app)
            self.window.setPalette(self.app.palette())
            self.panel.apply_theme()
        if changed or not getattr(self, "_configured_vault", False):
            self.panel.set_vault_root(state["vault_root"])
            self._configured_vault = True
        self.panel.set_vault_accent_color(state["accent"])
        self.panel.set_font_family(state["chat_font_family"])
        self.panel.set_current_page(state["path"])

    def build(self, state):
        from .ui.ai_chat_panel import AIChatPanel, AIChatStore
        from .ui.diagram_editor_icons import configure_diagram_editor_application
        from .diagram_editor_process import StandaloneGeometryStore
        from .ui.quick_capture_overlay import _activate_capture_application
        self._notified_closed = False
        configure_diagram_editor_application(self.app, "ai")
        self.window = QMainWindow()
        self.window.setWindowTitle(self.app.applicationName())
        self.window.setWindowIcon(self.app.windowIcon())
        self.state = state
        self._vault_context = config.push_active_vault_context(state["active_vault"])
        self.client = httpx.Client(base_url=state["api_base"], transport=OwnerTransport(self))
        self.panel = AIChatPanel(font_size=state["chat_font_size"], api_client=self.client,
                                store=AIChatStore(vault_root=state["vault_root"]))
        self.panel.chatListChanged.connect(lambda path: self.channel.send(
            dict(type="chat_list_changed", database_path=path)))
        self.panel.set_editor_context_provider(lambda path: self.request("context", path))
        self.panel.chatNavigateRequested.connect(lambda path: self.request("navigate", path))
        self.panel.pageWritten.connect(lambda path: self.request("written", path))
        self.window.setCentralWidget(self.panel)
        self.update(state)
        if state["path"]:
            self.panel.open_chat_for_page(state["path"])
        self.window.resize(820, 720)
        self.geometry = StandaloneGeometryStore(self.window, "ai", state["geometry_scope"])
        self.geometry.restore()
        for sequence in ("Ctrl+W", "Ctrl+Q"):
            shortcut = QShortcut(QKeySequence(sequence), self.window)
            shortcut.activated.connect(self.window.close)
        self.window.installEventFilter(self)
        self.app.aboutToQuit.connect(self.notify_closed)
        self.window.show()
        self.window.raise_()
        self.window.activateWindow()
        _activate_capture_application()
        self.panel.focus_input()
        QTimer.singleShot(0, lambda: self.channel.send(dict(type="ready",
            application=self.app.applicationName(), has_icon=not self.app.windowIcon().isNull())))

    def eventFilter(self, watched, event):
        if watched is self.window and event.type() == QEvent.Close:
            if not hasattr(self, "_closing_workers"):
                self._closing_workers = [getattr(self.panel, name) for name in
                    ("_api_worker", "_condense_worker", "_title_worker", "_agent_tool_worker")]
                self.panel._cancel_active_operation()
            running = False
            for worker in self._closing_workers:
                try:
                    running |= worker is not None and worker.isRunning()
                except RuntimeError:
                    pass  # A finished worker may already have been deleted.
            if running:
                # Give streaming and tool workers time to stop before Qt destroys them.
                event.ignore()
                QTimer.singleShot(100, self.window.close)
                return True
        return super().eventFilter(watched, event)

    def notify_closed(self):
        self._command_timer.stop()
        super().notify_closed()
