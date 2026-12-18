"""Local, vault-scoped page navigation from the detached task board."""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

from PySide6.QtCore import QObject, QTimer
from PySide6.QtNetwork import QLocalServer, QLocalSocket


def socket_name(vault_root: str | Path) -> str:
    root = str(Path(vault_root).expanduser().resolve())
    digest = hashlib.sha256(root.encode("utf-8")).hexdigest()[:20]
    return f"stillpoint-board-page-{digest}"


def request_open_page(vault_root: str | Path, page_path: str, timeout_ms: int = 300, *, line: int | None = None) -> bool:
    """Ask the running StillPoint window for this vault to open a page."""
    socket = QLocalSocket()
    socket.connectToServer(socket_name(vault_root))
    if not socket.waitForConnected(timeout_ms):
        return False
    payload = {"path": page_path}
    if line is not None:
        payload["line"] = max(1, int(line))
    socket.write(json.dumps(payload).encode("utf-8") + b"\n")
    delivered = socket.waitForBytesWritten(timeout_ms)
    socket.disconnectFromServer()
    return delivered


def launch_stillpoint_page(vault_root: str | Path, page_path: str, *, line: int | None = None) -> subprocess.Popen:
    """Open the source page when no StillPoint window is listening."""
    root = str(Path(vault_root).expanduser().resolve())
    command = ([sys.executable] if getattr(sys, "frozen", False)
               else [sys.executable, "-m", "sp.app.main"])
    command.extend(["--vault", root, "--open-page", page_path, "--port", "0"])
    if line is not None:
        command.extend(["--open-line", str(max(1, int(line)))])
    env = os.environ.copy()
    if not getattr(sys, "frozen", False):
        source_root = str(Path(__file__).resolve().parents[3])
        env["PYTHONPATH"] = os.pathsep.join(filter(None, (source_root, env.get("PYTHONPATH"))))
    kwargs = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL,
              "stderr": subprocess.DEVNULL, "cwd": str(Path.home()), "env": env}
    if sys.platform == "win32":
        kwargs["creationflags"] = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        kwargs["start_new_session"] = True
    return subprocess.Popen(command, **kwargs)


class BoardNavigationServer(QObject):
    """Expose only page-opening requests to the local task board process."""

    def __init__(self, window):
        super().__init__(window)
        self.window = window
        self.server = QLocalServer(self)
        self.server.setSocketOptions(QLocalServer.UserAccessOption)
        self.server.newConnection.connect(self._accept_connections)
        self._root: str | None = None
        self._timer = QTimer(self)
        self._timer.setInterval(2000)
        self._timer.timeout.connect(self.sync_root)
        self._timer.start()
        self.sync_root()

    def sync_root(self):
        root = getattr(self.window, "vault_root", None)
        if getattr(self.window, "_remote_mode", False) or not root:
            root = None
        normalized = str(Path(root).expanduser().resolve()) if root else None
        if normalized == self._root and self.server.isListening():
            return
        if self.server.isListening():
            self.server.close()
        self._root = normalized
        if not normalized:
            return
        name = socket_name(normalized)
        if not self.server.listen(name):
            # A crashed predecessor can leave a stale Unix socket behind.
            probe = QLocalSocket()
            probe.connectToServer(name)
            if probe.waitForConnected(100):
                probe.disconnectFromServer()
                return
            QLocalServer.removeServer(name)
            self.server.listen(name)

    def _accept_connections(self):
        while self.server.hasPendingConnections():
            socket = self.server.nextPendingConnection()
            if socket is None:
                return
            socket.readyRead.connect(lambda connection=socket: self._read_request(connection))
            if socket.bytesAvailable():
                self._read_request(socket)

    def _read_request(self, socket):
        try:
            data = bytes(socket.readAll()).split(b"\n", 1)[0]
            payload = json.loads(data)
            path = str(payload.get("path") or "")
            line = max(1, int(payload["line"])) if payload.get("line") is not None else None
            if self._root and path.startswith("/") and ".." not in Path(path).parts:
                target = (Path(self._root) / path.lstrip("/")).resolve()
                if target.is_file() and target.is_relative_to(Path(self._root)):
                    if line is None:
                        self.window._open_file(path)
                    else:
                        self.window._open_file(path, source_line=line)
                    if self.window.isMinimized():
                        self.window.showNormal()
                    self.window.show()
                    self.window.raise_()
                    self.window.activateWindow()
        except (OSError, TypeError, ValueError, json.JSONDecodeError):
            pass
        finally:
            socket.disconnectFromServer()
            socket.deleteLater()

    def close(self):
        self._timer.stop()
        self.server.close()
