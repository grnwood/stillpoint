"""Quick Capture UI in its own process; vault writes remain with its owner."""
import base64
import os
import sys
from pathlib import Path
import tempfile
import uuid

from PySide6.QtCore import QObject, QProcess, QTimer, Signal, QEventLoop, QBuffer, QIODevice
from PySide6.QtGui import QImage, QCursor, QGuiApplication
from PySide6.QtNetwork import QLocalServer

from .companion_process import Channel, companion_command


def pack(value):
    if isinstance(value, QImage):
        buffer = QBuffer()
        buffer.open(QIODevice.WriteOnly)
        if not value.save(buffer, "PNG"):
            raise ValueError("Could not transfer capture image")
        return {"__capture_png": base64.b64encode(bytes(buffer.data())).decode("ascii"),
                "__capture_dpr": value.devicePixelRatio()}
    if isinstance(value, Path):
        return {"__capture_path": str(value)}
    if isinstance(value, dict):
        return {key: pack(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [pack(item) for item in value]
    return value


def unpack(value):
    if isinstance(value, dict):
        if set(value) == {"__capture_path"}:
            return Path(value["__capture_path"])
        if set(value) in ({"__capture_png"}, {"__capture_png", "__capture_dpr"}):
            image = QImage.fromData(base64.b64decode(value["__capture_png"]), "PNG")
            if image.isNull():
                raise ValueError("Invalid capture image")
            image.setDevicePixelRatio(float(value.get("__capture_dpr", 1)))
            return image
        return {key: unpack(item) for key, item in value.items()}
    if isinstance(value, list):
        return [unpack(item) for item in value]
    return value


class QuickCaptureCompanion(QObject):
    finished = Signal()
    exited = Signal()

    def __init__(self, owner, state, *, capture, undo, open_capture, select_vault, _kind="quick_capture"):
        super().__init__(owner)
        self.owner, self.state = owner, state
        self._label = {"screen_capture": "Region capture", "link_navigator": "Link Navigator",
                       "tasks": "Tasks", "calendar": "Calendar", "ai": "AI Chat"}.get(_kind, "Quick Capture")
        self.callbacks = dict(capture=capture, undo=undo, open=open_capture, vault=select_vault)
        self.channel = None
        self._closing = self._finished = False
        self._exited = False
        self._activation_token = ""
        self.server = QLocalServer(self)
        self.server.setSocketOptions(QLocalServer.UserAccessOption)
        self.endpoint = str(Path(tempfile.gettempdir()) / f"sp-qc-{uuid.uuid4().hex[:12]}")
        if not self.server.listen(self.endpoint):
            raise RuntimeError(self.server.errorString())
        self.server.newConnection.connect(self._connected)
        self.process = QProcess(self)
        command = companion_command(_kind, self.endpoint)
        self.process.setProgram(command[0])
        self.process.setArguments(command[1:])
        self.process.setWorkingDirectory(str(Path(__file__).resolve().parents[2]))
        self.process.setProcessChannelMode(QProcess.ForwardedChannels)
        self.process.finished.connect(self._process_finished)
        self.process.errorOccurred.connect(self._process_error)
        self.process.started.connect(self._allow_foreground)
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.setInterval(30000)
        self.timer.timeout.connect(self._startup_timeout)
        if not hasattr(owner, "_companion_windows"):
            owner._companion_windows = []
        owner._companion_windows.append(self)
        self.setProperty("_sp_owner", owner)

    def present(self):
        if self._closing or self._finished:
            return
        self._activation_token = os.getenv("XDG_ACTIVATION_TOKEN", "")
        if self.channel is not None:
            self._allow_foreground()
            self.channel.send(dict(type="present", activation_token=self._activation_token))
        elif self.process.state() == QProcess.NotRunning:
            self.process.start()
            self.timer.start()

    def _allow_foreground(self):
        if sys.platform == "win32" and self.process.processId():
            import ctypes
            user32 = ctypes.WinDLL("user32", use_last_error=True)
            user32.AllowSetForegroundWindow.argtypes = [ctypes.c_uint32]
            user32.AllowSetForegroundWindow.restype = ctypes.c_int
            user32.AllowSetForegroundWindow(self.process.processId())

    def _connected(self):
        socket = self.server.nextPendingConnection()
        if self.channel is not None:
            socket.abort()
            socket.deleteLater()
            return
        self.channel = Channel(socket, self)
        self.channel.received.connect(self._message)
        self.server.close()
        self._allow_foreground()
        self.channel.send(dict(type="init", state=pack(self.state), activation_token=self._activation_token))
        if self._closing:
            self.channel.send(dict(type="close"))

    def _message(self, message):
        if message.get("type") == "ready":
            self.timer.stop()
        elif message.get("type") == "request":
            try:
                result = self.callbacks[message["action"]](*unpack(message.get("args", [])))
                response = dict(type="response", id=message["id"], result=pack(result))
            except Exception as exc:
                response = dict(type="response", id=message["id"], result={"ok": False, "error": str(exc)})
            self.channel.send(response)
        elif message.get("type") == "closed":
            self._finish()

    def close(self):
        self._closing = True
        if self.channel is not None:
            self.channel.send(dict(type="close"))

    def _finish(self):
        if not self._finished:
            self._finished = True
            self.finished.emit()

    def _process_finished(self, *_):
        if self._exited:
            return
        self._exited = True
        self.timer.stop()
        self.server.close()
        self._finish()
        if self in self.owner._companion_windows:
            self.owner._companion_windows.remove(self)
        self.exited.emit()
        self.deleteLater()

    def _process_error(self, error):
        if error == QProcess.FailedToStart:
            self.owner.statusBar().showMessage(f"{self._label} could not start: {self.process.errorString()}", 10000)
            self._process_finished()

    def _startup_timeout(self):
        self.owner.statusBar().showMessage(f"{self._label} did not finish starting. Please try again.", 10000)
        self.process.kill()


class QuickCaptureHost(QObject):
    def __init__(self, app, channel):
        super().__init__(app)
        self.app, self.channel = app, channel
        self.window = None
        self.pending = {}
        channel.received.connect(self.message)
        channel.socket.disconnected.connect(app.quit)

    def message(self, message):
        kind = message.get("type")
        if message.get("activation_token"):
            os.environ["XDG_ACTIVATION_TOKEN"] = message["activation_token"]
        if kind == "init":
            self.build(unpack(message["state"]))
        elif kind == "present" and self.window is not None:
            self.window.present()
        elif kind == "close":
            if self.window is not None:
                self.window.reject()
            else:
                self.app.quit()
        elif kind == "response" and message.get("id") in self.pending:
            result, loop = self.pending[message["id"]]
            result.update(received=True, value=unpack(message.get("result")))
            loop.quit()

    def request(self, action, *args, disable_window=True):
        identifier = uuid.uuid4().hex
        result, loop = {}, QEventLoop(self)
        self.pending[identifier] = (result, loop)
        timer = QTimer(loop)
        timer.setSingleShot(True)
        timer.timeout.connect(loop.quit)
        self.channel.socket.disconnected.connect(loop.quit)
        if disable_window:
            self.window.setEnabled(False)
        try:
            self.channel.send(dict(type="request", id=identifier, action=action, args=pack(args)))
            timer.start(30000)
            if not result:
                loop.exec()
            return result.get("value") if result.get("received") else {"ok": False, "error": "Capture did not receive a reply. Check the destination before retrying."}
        finally:
            self.pending.pop(identifier, None)
            if disable_window:
                self.window.setEnabled(True)
            self.channel.socket.disconnected.disconnect(loop.quit)
            loop.deleteLater()

    def build(self, state):
        from sp.app.ui.quick_capture_overlay import QuickCaptureOverlay
        from sp.app.ui.diagram_editor_icons import configure_diagram_editor_application
        from sp.app.ui.theme import apply_qt_palette
        from sp.app import config
        if state.get("active_vault"):
            self._vault_context = config.push_active_vault_context(state["active_vault"])
        apply_qt_palette(self.app)
        configure_diagram_editor_application(self.app, "quick_capture")
        self.window = QuickCaptureOverlay(
            parent=None, on_capture=lambda *args: None,
            on_capture_with_destination=lambda *args: self.request("capture", *args),
            on_undo=lambda identifier: self.request("undo", identifier),
            on_open_capture=lambda receipt: self.request("open", receipt),
            **state["options"],
        )
        self.window.vault_combo.activated.connect(
            lambda: self.request("vault", self.window.vault_combo.currentData()))
        self.window.finished.connect(self._closed)
        self.window.adjustSize()
        screen = QGuiApplication.screenAt(QCursor.pos()) or self.app.primaryScreen()
        self.window.winId()
        self.window.windowHandle().setScreen(screen)
        bounds = screen.availableGeometry()
        point = bounds.center() - self.window.rect().center()
        point.setY(point.y() - int(bounds.height() * .1))
        self.window.move(point)
        self.window.present()
        self.channel.send(dict(type="ready"))

    def _closed(self):
        self.channel.send(dict(type="closed"))
        self.channel.socket.waitForBytesWritten(1000)
        self.app.quit()
