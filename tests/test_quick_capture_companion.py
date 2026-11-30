import os
from pathlib import Path
import time
from types import SimpleNamespace

from PySide6.QtCore import QObject, Signal, QTimer
from PySide6.QtGui import QImage, QColor
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QMainWindow

from sp.app.quick_capture_companion import QuickCaptureCompanion, QuickCaptureHost, pack, unpack
from sp.app.companion_process import companion_command
from sp.app.ui.quick_capture_overlay import QuickCaptureOverlay


def wait_for(predicate):
    deadline = time.monotonic() + 15
    while not predicate() and time.monotonic() < deadline:
        QTest.qWait(10)
    assert predicate()


def test_capture_channel_preserves_images_paths_and_destination(qtbot, qapp):
    class Socket(QObject):
        disconnected = Signal()
    class LocalChannel(QObject):
        received = Signal(dict)
        def __init__(self):
            super().__init__()
            self.socket = Socket()
        def send(self, message):
            if message["type"] == "request":
                QuickCaptureCompanion._message(proxy, message)
            else:
                QTimer.singleShot(0, lambda: self.received.emit(message))
    channel = LocalChannel()
    image = QImage(4, 4, QImage.Format_ARGB32)
    image.fill(QColor("#50e3c2"))
    calls = []
    def capture(text, attachments, vault, destination):
        calls.append((text, attachments, vault, destination))
        return {"ok": True, "id": "capture-1", "path": "/INBOX/INBOX.md"}
    proxy = SimpleNamespace(callbacks={"capture": capture}, channel=channel)
    runtime = QuickCaptureHost(qapp, channel)
    runtime.window = QuickCaptureOverlay(parent=None, on_capture=lambda *args: None)
    qtbot.addWidget(runtime.window)
    result = runtime.request("capture", "A thought", [{"image": image, "path": Path("/tmp/diagram.png")}],
                             "/vault", {"page_mode": "custom", "page_ref": ":INBOX"})
    assert result["ok"]
    assert calls[0][0] == "A thought"
    assert calls[0][1][0]["image"].pixelColor(0, 0) == QColor("#50e3c2")
    assert calls[0][1][0]["path"] == Path("/tmp/diagram.png")
    assert calls[0][2:] == ("/vault", {"page_mode": "custom", "page_ref": ":INBOX"})
    assert runtime.window.isEnabled()
    assert not runtime.pending
    assert unpack(pack({"paths": [Path("/tmp/one")]})) == {"paths": [Path("/tmp/one")]}


def test_transferred_attachments_can_be_persisted(tmp_path, qapp):
    from sp.app.quickcapture import _persist_attachments
    source = tmp_path / "source.txt"
    source.write_text("Attached thought")
    image = QImage(4, 4, QImage.Format_ARGB32)
    image.fill(QColor("#50e3c2"))
    attachments = unpack(pack([
        {"kind": "file", "path": source, "is_image": False},
        {"kind": "clipboard", "image": image, "width": 4},
    ]))
    vault = tmp_path / "vault"
    saved = _persist_attachments(vault, "/INBOX/INBOX.md", attachments)
    assert len(saved) == 2
    assert Path(saved[0]["stored_path"]).read_text() == "Attached thought"
    assert QImage(saved[1]["stored_path"]).pixelColor(0, 0) == QColor("#50e3c2")


def test_real_capture_process_surfaces_without_owner_and_reuses_window(qtbot):
    owner = QMainWindow()
    qtbot.addWidget(owner)
    owner.hide()
    state = dict(active_vault=None, options=dict(
        vault_options=[{"name": "Test", "path": "/test-vault"}], selected_vault="/test-vault",
        destination_options=[{"label": "Today", "page_mode": "today"}],
        selected_destination={"label": "Today", "page_mode": "today"}, capture_history=[]))
    companion = QuickCaptureCompanion(owner, state, capture=lambda *args: {"ok": True},
        undo=lambda *args: {"ok": True}, open_capture=lambda *args: None, select_vault=lambda *args: None)
    try:
        companion.present()
        companion.present()
        wait_for(lambda: companion.channel is not None and not companion.timer.isActive())
        pid = companion.process.processId()
        assert pid and pid != os.getpid()
        assert not owner.isVisible()
        companion.present()
        QTest.qWait(50)
        assert companion.process.processId() == pid
        assert not owner.isVisible()
        companion.close()
        wait_for(lambda: not owner._companion_windows)
        assert not owner.isVisible()
    finally:
        if companion in owner._companion_windows:
            companion.process.kill()
            companion.process.waitForFinished(3000)


def test_capture_companion_command_supports_frozen_install(monkeypatch):
    from sp.app import companion_process
    monkeypatch.setattr(companion_process.sys, "frozen", True, raising=False)
    assert companion_command("quick_capture", "private-endpoint")[1:] == [
        "--companion", "quick_capture", "--endpoint", "private-endpoint"]
