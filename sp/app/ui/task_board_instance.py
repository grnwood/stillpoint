"""Keep one detached task board running and route subsequent opens to it."""
from __future__ import annotations

import hashlib
import ctypes
import json
import sys
from pathlib import Path

from PySide6.QtCore import QDir, QLockFile, QObject, Signal
from PySide6.QtNetwork import QLocalServer, QLocalSocket

from sp.app import config


def board_instance_name() -> str:
    profile = str(config.GLOBAL_CONFIG.expanduser().resolve())
    return "stillpoint-task-board-" + hashlib.sha256(profile.encode()).hexdigest()[:20]


def activate_running_board(name: str | None = None, timeout_ms: int = 200, *, filter_text: str | None = None) -> bool:
    socket = QLocalSocket()
    socket.connectToServer(name or board_instance_name())
    if not socket.waitForConnected(timeout_ms):
        return False
    if sys.platform == "win32":
        # The foreground StillPoint process can let its existing detached board
        # take focus in response to this explicit user action.
        lock_path = Path(QDir.tempPath()) / ((name or board_instance_name()) + ".lock")
        pid, _host, _application = QLockFile(str(lock_path)).getLockInfo()
        if pid > 0:
            user32 = ctypes.WinDLL("user32", use_last_error=True)
            user32.AllowSetForegroundWindow.argtypes = [ctypes.c_uint32]
            user32.AllowSetForegroundWindow.restype = ctypes.c_int
            user32.AllowSetForegroundWindow(pid)
    payload = b"activate\n" if filter_text is None else (
        json.dumps({"action": "activate", "filter": filter_text}).encode("utf-8") + b"\n")
    socket.write(payload)
    delivered = not socket.bytesToWrite() or socket.waitForBytesWritten(timeout_ms)
    socket.disconnectFromServer()
    return delivered


class TaskBoardInstance(QObject):
    activated = Signal()
    filterRequested = Signal(str)

    def __init__(self, parent=None, *, name=None, lock_path=None):
        super().__init__(parent)
        self.name = name or board_instance_name()
        self.lock = QLockFile(str(lock_path or Path(QDir.tempPath()) / (self.name + ".lock")))
        self.lock.setStaleLockTime(0)
        self.server = QLocalServer(self)
        self.server.setSocketOptions(QLocalServer.UserAccessOption)
        self.server.newConnection.connect(self._accept)

    def claim(self, *, filter_text: str | None = None) -> bool:
        if self.server.isListening():
            return True
        # Serializes startup too, so repeated clicks cannot create two boards
        # while the first process is still building its window.
        if not self.lock.tryLock(0):
            if self.lock.error() != QLockFile.LockFailedError:
                raise RuntimeError("Could not acquire the task board instance lock.")
            activate_running_board(self.name, filter_text=filter_text)
            return False
        if activate_running_board(self.name, filter_text=filter_text):
            self.lock.unlock()
            return False
        QLocalServer.removeServer(self.name)
        if not self.server.listen(self.name):
            self.lock.unlock()
            raise RuntimeError(self.server.errorString())
        return True

    def _accept(self):
        while self.server.hasPendingConnections():
            socket = self.server.nextPendingConnection()
            socket.readyRead.connect(lambda connection=socket: self._read(connection))
            socket.disconnected.connect(socket.deleteLater)
            if socket.bytesAvailable():
                self._read(socket)

    def _read(self, socket):
        if not socket.canReadLine():
            return
        data = bytes(socket.readLine(65536)).strip()
        if data == b"activate":
            self.activated.emit()
        else:
            try:
                payload = json.loads(data)
            except (ValueError, UnicodeError):
                payload = None
            if isinstance(payload, dict) and payload.get("action") == "activate":
                if isinstance(payload.get("filter"), str):
                    self.filterRequested.emit(payload["filter"])
                self.activated.emit()
        socket.disconnectFromServer()

    def close(self):
        self.server.close()
        if self.lock.isLocked():
            self.lock.unlock()


def surface_board(window):
    if window.isMinimized():
        window.showNormal()
    else:
        window.show()
    window.raise_()
    window.activateWindow()
    if window.windowHandle() is not None:
        window.windowHandle().requestActivate()
