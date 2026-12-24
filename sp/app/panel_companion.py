"""Separate Tasks/Calendar windows; the owner retains API and vault authority."""
import base64
import json
import threading

import httpx
from PySide6.QtCore import QObject, QThread, QTimer, Signal, Slot, QEvent
from PySide6.QtGui import QFont, QKeySequence, QShortcut
from PySide6.QtWidgets import QApplication, QMainWindow

from . import config
from .quick_capture_companion import QuickCaptureCompanion, pack, unpack
from .link_navigator_companion import LinkNavigatorHost


class PanelCompanion(QuickCaptureCompanion):
    ready = Signal()
    _read_finished = Signal(dict)

    def __init__(self, owner, kind):
        self.kind = kind
        self._task_revision = 0
        super().__init__(owner, dict(self.snapshot(owner, kind), task_revision=0), capture=lambda: None, undo=lambda: None,
                         open_capture=lambda: None, select_vault=lambda: None, _kind=kind)
        self.callbacks = dict(http=self._http, activate=self._activate,
            will_apply=owner._on_task_dates_will_apply, applied=owner._on_task_dates_applied,
            window=owner._open_page_editor_window, reindex=self._reindex,
            deleting=owner._handle_page_about_to_be_deleted, deleted=owner._remove_deleted_paths_from_history)
        self.callbacks["sync"] = self._snapshot
        self._read_finished.connect(self._deliver_read)

    @staticmethod
    def snapshot(owner, kind):
        return dict(kind=kind, path=owner.current_path, active_vault=config.get_active_vault(),
            vault_root=owner._local_vault_root(), geometry_scope=str(owner.vault_root),
            accent=getattr(owner, "_vault_accent_color", None),
            nav_filter=getattr(owner, "_nav_filter_path", None), remote=bool(owner._remote_mode),
            theme=config.load_effective_theme_preference(), vi=config.load_vi_mode_enabled(),
            font=QApplication.instance().font().toString(), font_size=getattr(owner, "font_size", 12),
            read_only=bool(getattr(owner, "_read_only", False)))

    def _http(self, method, path, body, content_type, vault):
        if vault != config.get_active_vault():
            return dict(status=409, headers={"content-type": "application/json"},
                body=base64.b64encode(json.dumps({"detail": "The active vault changed. Refresh the panel before retrying."}).encode()).decode())
        return PanelCompanion._perform_http(self.owner.http, method, path, body, content_type)

    @staticmethod
    def _perform_http(client, method, path, body, content_type):
        response = client.request(method, path,
            content=base64.b64decode(body), headers={"content-type": content_type} if content_type else None)
        return dict(status=response.status_code,
            headers={key: value for key, value in response.headers.items()
                     if key.lower() not in ("content-encoding", "content-length", "transfer-encoding")},
            body=base64.b64encode(response.content).decode())

    def _activate(self, action, args, source=None):
        if action == "task":
            if self.kind == "calendar":
                self.owner._open_task_from_calendar_panel(*args)
            else:
                self.owner._open_task_from_panel(*args)
        elif action == "page":
            self.owner._open_calendar_page(*args)
        elif action == "date":
            self.owner._open_journal_date(*args)
        if source == "keyboard":
            self.owner._focus_editor()
        return {"ok": True}

    def _reindex(self):
        self.owner._rebuild_vault_index_from_disk(confirmed=True, on_complete=self.refresh)

    def refresh(self):
        self._task_revision += 1
        self.state = self._snapshot()
        self._send_state()

    def _snapshot(self):
        return dict(self.snapshot(self.owner, self.kind), task_revision=self._task_revision)

    def refresh_tasks(self):
        self.refresh()

    def set_current_page(self, path):
        self.state["path"] = path

    def set_navigation_filter(self, path, refresh=True):
        self.state["nav_filter"] = path
        self._send_state()

    def _send_state(self):
        if self.channel is not None and not self._finished:
            self.channel.send(dict(type="state", state=pack(self.state)))

    def focus_search(self):
        self.present()
        if self.channel is not None:
            self.channel.send(dict(type="focus_search"))

    def focus_first_task(self):
        self.present()
        if self.channel is not None:
            self.channel.send(dict(type="focus_first_task"))

    def window(self):
        return self

    def isVisible(self):
        return not self._finished

    def _message(self, message):
        if (getattr(self, "kind", None) == "calendar" and message.get("type") == "request"
                and message.get("action") == "calendar_task_edit_finished"):
            # Finish the owner's deferred page reload before returning keyboard
            # control to the separate Calendar application.
            result = {"ok": True}
            try:
                timer = getattr(self.owner, "_task_editor_reload_timer", None)
                if timer is not None and timer.isActive():
                    timer.stop()
                    self.owner._flush_task_editor_reload()
            except Exception as exc:
                result = {"ok": False, "error": str(exc)}
            QTimer.singleShot(0, self, lambda: self._deliver_read(dict(
                type="response", id=message["id"], result=result)))
            return
        args = unpack(message.get("args", []))
        if (message.get("type") == "request" and message.get("action") == "http"
                and args and args[0] == "GET" and args[-1] == config.get_active_vault()):
            # Preserve asynchronous task/hover fetches without blocking the
            # owner's GUI on a remote server. Writes stay on the GUI path so
            # pre-save coordination and vault switching remain serialized.
            client = self.owner.http
            def read():
                try:
                    result = self._perform_http(client, *args[:-1])
                except Exception as exc:
                    result = {"ok": False, "error": str(exc)}
                try:
                    self._read_finished.emit(dict(type="response", id=message["id"], result=result))
                except RuntimeError:
                    pass
            threading.Thread(target=read, daemon=True).start()
            return
        super()._message(message)
        if message.get("type") == "ready":
            self.application_name = message.get("application")
            self.has_application_icon = message.get("has_icon")
            self.ready.emit()

    @Slot(dict)
    def _deliver_read(self, message):
        if self.channel is not None and not self._finished:
            self.channel.send(message)


class _GuiRequests(QObject):
    requested = Signal(object)

    def __init__(self, host):
        super().__init__(host)
        self.host = host
        self.requested.connect(self.execute)

    @Slot(object)
    def execute(self, call):
        try:
            if getattr(self.host, "_notified_closed", False):
                raise httpx.ConnectError("The panel has closed.")
            call["result"] = self.host.request("http", *call["args"])
        except Exception as exc:
            call["error"] = str(exc)
        finally:
            call["done"].set()


class OwnerTransport(httpx.BaseTransport):
    """Marshal GUI and worker-thread HTTP calls over the private owner channel."""
    def __init__(self, host):
        self.host = host
        self.dispatcher = _GuiRequests(host)

    def handle_request(self, request):
        call = dict(done=threading.Event(), args=[request.method, request.url.raw_path.decode("ascii"),
            base64.b64encode(request.read()).decode(), request.headers.get("content-type", ""),
            self.host.state["active_vault"]])
        if QThread.currentThread() == self.dispatcher.thread():
            self.dispatcher.execute(call)
        else:
            self.dispatcher.requested.emit(call)
        if not call["done"].wait(35):
            raise httpx.ReadTimeout("The StillPoint owner did not reply.", request=request)
        result = call.get("result")
        if call.get("error") or not isinstance(result, dict) or "status" not in result:
            raise httpx.ConnectError(call.get("error") or (result or {}).get("error", "The owner could not handle the request."), request=request)
        return httpx.Response(result["status"], headers=result["headers"],
                              content=base64.b64decode(result["body"]), request=request)


class PanelHost(LinkNavigatorHost):
    def __init__(self, app, channel, kind):
        super().__init__(app, channel)
        self.kind = kind
        self._queued_state = None
        self._state_timer = QTimer(self)
        self._state_timer.setSingleShot(True)
        self._state_timer.timeout.connect(self._apply_queued_state)
        self._sync_timer = QTimer(self)
        self._sync_timer.setSingleShot(True)
        self._sync_timer.timeout.connect(self._sync_owner)

    def request(self, action, *args):
        # Calendar refreshes run while the user navigates or edits a task.
        # Disabling its parent window for a read also disables the task popup.
        background_read = self.kind == "calendar" and (
            action == "sync" or (action == "http" and args and args[0] == "GET"))
        return super().request(action, *args, disable_window=not background_read)

    def _sync_owner(self):
        if self.pending:
            self._sync_timer.start(100)
            return
        state = self.request("sync")
        if isinstance(state, dict) and "kind" in state:
            self.message(dict(type="state", state=pack(state)))

    def message(self, message):
        if message.get("type") == "state":
            self._queued_state = unpack(message["state"])
            self._state_timer.start(50)
        elif message.get("type") == "focus_search" and self.kind == "tasks":
            self.panel.focus_search()
        elif message.get("type") == "focus_first_task" and self.kind == "tasks":
            self.panel.focus_first_task()
        else:
            super().message(message)

    def _apply_queued_state(self):
        calendar_popup = self.kind == "calendar" and QApplication.activePopupWidget() is not None
        if self.pending or QApplication.activeModalWidget() is not None or calendar_popup:
            self._state_timer.start(100)
            return
        state, self._queued_state = self._queued_state, None
        if state is not None:
            self.update(state)

    def update(self, state):
        old = getattr(self, "state", {})
        self.state = state
        vault_changed = not hasattr(self, "_vault_context") or old.get("active_vault") != state["active_vault"]
        if vault_changed:
            if hasattr(self, "_vault_context"):
                config.reset_active_vault_context(self._vault_context)
            self._vault_context = config.push_active_vault_context(state["active_vault"])
        appearance = (state["active_vault"], state["theme"], state["accent"], state["font"])
        appearance_changed = getattr(self, "_appearance", None) != appearance
        if appearance_changed:
            from .ui.theme import reload_theme, apply_qt_palette
            self._appearance = appearance
            font = QFont()
            font.fromString(state["font"])
            self.app.setFont(font)
            reload_theme()
            apply_qt_palette(self.app)
            self.window.setPalette(self.app.palette())
        self.window._vi_enabled = state["vi"]
        self.window._read_only = state["read_only"]
        self.panel.set_remote_mode(state["remote"])
        self.panel.set_vault_accent_color(state["accent"])
        if self.kind == "tasks":
            if self.panel.vault_root != (state["vault_root"] or ""):
                self.panel.set_vault_root(state["vault_root"] or "")
            self.panel.set_navigation_filter(state["nav_filter"], refresh=False)
        else:
            self.panel.set_base_font_size(state["font_size"])
            if self.panel.vault_root != state["vault_root"]:
                self.panel.set_vault_root(state["vault_root"], defer_refresh=True)
            if state["path"] != old.get("path"):
                self.panel.set_current_page(state["path"])
        if self.kind == "calendar" and (
            vault_changed or appearance_changed or state.get("task_revision") != old.get("task_revision")
        ):
            if not vault_changed and state["path"] == old.get("path"):
                position = self.panel._capture_task_position()
                if position["current"] and self.panel._pending_task_position is None:
                    self.panel._pending_task_position = position
            self.panel.refresh_tasks()
        elif self.kind == "tasks":
            self.panel.refresh()

    def build(self, state):
        from .ui.diagram_editor_icons import configure_diagram_editor_application
        from .diagram_editor_process import StandaloneGeometryStore
        from .ui.quick_capture_overlay import _activate_capture_application
        self._notified_closed = False
        self.window = QMainWindow()
        self.state = state
        self._vault_context = config.push_active_vault_context(state["active_vault"])
        configure_diagram_editor_application(self.app, self.kind)
        self.window.setWindowTitle(self.app.applicationName())
        self.window.setWindowIcon(self.app.windowIcon())
        self.client = httpx.Client(base_url="http://stillpoint-owner", transport=OwnerTransport(self))
        if self.kind == "tasks":
            from .ui.task_panel import TaskPanel
            self.panel = TaskPanel(font_size_key="task_font_size_detached")
            self.panel.set_http_client(self.client)
            self.panel.set_filter_clear_enabled(False)
            self.panel.indexRebuildRequested.connect(lambda: self.request("reindex"))
            self.panel.statusRequested.connect(self.window.statusBar().showMessage)
            self.panel.taskActivated.connect(lambda *args: self._activate("task", args))
        else:
            from .ui.calendar_panel import CalendarPanel
            self.panel = CalendarPanel(font_size_key="calendar_font_size_detached",
                                       http_client=self.client, api_base="http://stillpoint-owner")
            self.panel.taskActivated.connect(lambda *args: self._activate("task", args))
            self.panel.pageActivated.connect(lambda *args: self._activate("page", args))
            self.panel.dateActivated.connect(lambda *args: self._activate("date", args))
            self.panel.openInWindowRequested.connect(lambda path: self.request("window", path))
            self.panel.pageAboutToBeDeleted.connect(lambda path: self.request("deleting", path))
            self.panel.pageDeleted.connect(lambda path: self.request("deleted", path))
            self.panel.taskEditorClosed.connect(self._calendar_task_editor_closed)
        self.panel.taskDatesWillApply.connect(lambda paths: self.request("will_apply", paths))
        self.panel.taskDatesApplied.connect(lambda paths: self.request("applied", paths))
        self.window.setCentralWidget(self.panel)
        self.window.resize(720 if self.kind == "tasks" else 760, 680)
        self.update(state)
        if self.kind == "calendar" and state["path"]:
            self.panel.set_current_page(state["path"])
        self.geometry = StandaloneGeometryStore(self.window, self.kind, state["geometry_scope"])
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
        if self.kind == "calendar":
            self.panel.begin_keyboard_navigation()
        else:
            self.panel.focus_first_task()
        QTimer.singleShot(0, lambda: self.channel.send(dict(type="ready",
            application=self.app.applicationName(), has_icon=not self.app.windowIcon().isNull())))

    def _activate(self, action, args):
        self.request("activate", action, list(args), self.panel.consume_activation_source())

    def _calendar_task_editor_closed(self, position):
        if position is None:
            return
        position["focused"] = True
        self.panel._pending_task_position = position
        self.request("calendar_task_edit_finished")
        if not self.panel._mutation_grace_active and not self.panel._api_task_inflight:
            self.panel._restore_task_position(position)
            self.panel._pending_task_position = None
        QTimer.singleShot(0, self, self._restore_calendar_task_focus)

    def _restore_calendar_task_focus(self):
        if (self._notified_closed or not self.window.isVisible()
                or QApplication.activeModalWidget() is not None
                or QApplication.activePopupWidget() is not None):
            return
        from .ui.application_activation import activate_application
        self.window.raise_()
        self.window.activateWindow()
        activate_application()
        self.panel.tasks_due_list.setFocus()

    def eventFilter(self, watched, event):
        if watched is self.window and event.type() == QEvent.WindowActivate:
            self._sync_timer.start(100)
        if watched is self.window and event.type() == QEvent.Resize and self.kind == "calendar":
            QTimer.singleShot(0, self.panel, self.panel.update_calendar_layout)
        return super().eventFilter(watched, event)

    def notify_closed(self):
        self._sync_timer.stop()
        self._state_timer.stop()
        super().notify_closed()
        self.client.close()
