"""Independent Link Navigator process with owner-managed page navigation."""
from PySide6.QtCore import QEvent, QTimer, Signal
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import QMainWindow

from . import config
from .quick_capture_companion import QuickCaptureCompanion, QuickCaptureHost, pack, unpack


class LinkNavigatorCompanion(QuickCaptureCompanion):
    ready = Signal()
    _is_link_navigator_companion = True

    def __init__(self, owner):
        super().__init__(owner, self.snapshot(owner), capture=lambda: None, undo=lambda: None,
                         open_capture=lambda: None, select_vault=lambda: None, _kind="link_navigator")
        self.callbacks = dict(navigate=self._navigate, command=self._command,
                              window=owner._open_page_editor_window)

    @staticmethod
    def snapshot(owner, path=None):
        return dict(path=owner.current_path if path is None else path,
                    active_vault=config.get_active_vault(), geometry_scope=str(owner.vault_root),
                    accent=getattr(owner, "_vault_accent_color", None),
                    nav_filter=getattr(owner, "_nav_filter_path", None),
                    theme=config.load_effective_theme_preference())

    def _navigate(self, path):
        self.owner._open_link_from_panel(path, True, navigator=self)
        return {"ok": True}

    def _command(self, name):
        callbacks = {
            "back": lambda: self.owner._navigate_history_back(focus_editor=False),
            "forward": lambda: self.owner._navigate_history_forward(focus_editor=False),
            "home": self.owner._go_home,
            "up": self.owner._navigate_hierarchy_up,
            "down": self.owner._navigate_hierarchy_down,
        }
        if name not in callbacks:
            raise ValueError("Unknown Link Navigator command")
        callbacks[name]()
        self.set_page(self.owner.current_path)
        return {"ok": True}

    def set_page(self, path):
        self.state = self.snapshot(self.owner)
        self.state["path"] = path
        if self.channel is not None and not self._finished:
            self.channel.send(dict(type="state", state=pack(self.state)))

    def set_navigation_filter(self, path, refresh=True):
        self.state["nav_filter"] = path
        if self.channel is not None and not self._finished:
            self.channel.send(dict(type="state", state=pack(self.state)))

    def window(self):
        return self

    def isVisible(self):
        return not self._finished

    def _message(self, message):
        super()._message(message)
        if message.get("type") == "ready":
            self.application_name = message.get("application")
            self.has_application_icon = message.get("has_icon")
            self.ready.emit()


class LinkNavigatorHost(QuickCaptureHost):
    def message(self, message):
        kind = message.get("type")
        if kind == "state":
            self.update(unpack(message["state"]))
        elif kind == "present" and self.window is not None:
            self.window.showNormal() if self.window.isMinimized() else self.window.show()
            self.window.raise_()
            self.window.activateWindow()
        elif kind == "close":
            if self.window is not None:
                self.window.close()
            else:
                self.app.quit()
        else:
            super().message(message)

    def update(self, state):
        vault_changed = not hasattr(self, "_vault_context") or self._active_vault != state["active_vault"]
        if vault_changed:
            if hasattr(self, "_vault_context"):
                config.reset_active_vault_context(self._vault_context)
            self._active_vault = state["active_vault"]
            self._vault_context = config.push_active_vault_context(state["active_vault"])
        from .ui.theme import reload_theme, apply_qt_palette
        appearance = (state["active_vault"], state["theme"], state["accent"])
        if getattr(self, "_appearance", None) != appearance:
            self._appearance = appearance
            reload_theme()
            apply_qt_palette(self.app)
            self.window.setPalette(self.app.palette())
        if vault_changed:
            self.panel.reload_mode_from_config()
            self.panel.reload_layout_from_config()
        self.panel.set_vault_accent_color(state["accent"])
        self.panel.set_navigation_filter(state["nav_filter"], refresh=False)
        self.panel.set_page(state["path"])

    def build(self, state):
        from .ui.link_navigator_panel import LinkNavigatorPanel
        from .ui.diagram_editor_icons import configure_diagram_editor_application
        from .diagram_editor_process import StandaloneGeometryStore
        from .ui.quick_capture_overlay import _activate_capture_application
        self._active_vault = state["active_vault"]
        self._vault_context = config.push_active_vault_context(self._active_vault)
        configure_diagram_editor_application(self.app, "link_navigator")
        self.window = QMainWindow()
        self.window.setWindowTitle("StillPoint Link Navigator")
        self.window.setWindowIcon(self.app.windowIcon())
        self.panel = LinkNavigatorPanel()
        self.window.setCentralWidget(self.panel)
        self.window.resize(760, 680)
        self.geometry = StandaloneGeometryStore(self.window, "link_navigator", state["geometry_scope"])
        self.geometry.restore()
        self.update(state)
        self.panel.pageActivated.connect(lambda path, *_: self.request("navigate", path))
        self.panel.openInWindowRequested.connect(lambda path: self.request("window", path))
        for signal, name in ((self.panel.backRequested, "back"), (self.panel.forwardRequested, "forward"),
                             (self.panel.homeRequested, "home"), (self.panel.upRequested, "up"),
                             (self.panel.downRequested, "down")):
            signal.connect(lambda name=name: self.request("command", name))
        for sequence in ("Ctrl+W", "Ctrl+Q"):
            shortcut = QShortcut(QKeySequence(sequence), self.window)
            shortcut.activated.connect(self.window.close)
        for sequence, name in (("Alt+Left", "back"), ("Alt+Right", "forward"),
                               ("Alt+Up", "up"), ("Alt+Down", "down"), ("Alt+Home", "home")):
            shortcut = QShortcut(QKeySequence(sequence), self.window)
            shortcut.activated.connect(lambda name=name: self.request("command", name))
        self._notified_closed = False
        self.window.installEventFilter(self)
        self.app.aboutToQuit.connect(self.notify_closed)
        self.window.show()
        self.window.raise_()
        self.window.activateWindow()
        _activate_capture_application()
        QTimer.singleShot(0, lambda: self.channel.send(dict(type="ready",
            application=self.app.applicationName(), has_icon=not self.app.windowIcon().isNull())))

    def eventFilter(self, watched, event):
        if watched is self.window and event.type() == QEvent.Close:
            self.notify_closed()
        return False

    def notify_closed(self):
        if self._notified_closed:
            return
        self._notified_closed = True
        self.geometry.save()
        self._closed()
