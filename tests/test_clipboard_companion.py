import os
import sys
import time

import pytest

from PySide6.QtCore import QObject, QPoint, QTimer, Signal
from PySide6.QtTest import QTest

from sp.app.clipboard_companion import ClipboardCompanion, ClipboardHost
from sp.app.quick_capture_companion import QuickCaptureCompanion, pack
from sp.app.ui.clipboard_manager import ClipboardEntry, ClipboardHistory


def wait_for(predicate):
    deadline = time.monotonic() + 20
    while not predicate() and time.monotonic() < deadline:
        QTest.qWait(10)
    assert predicate()


class Owner(QObject):
    def __init__(self, qapp, tmp_path):
        super().__init__()
        self._history = ClipboardHistory(tmp_path / "pins")
        # Exercise custom formats without depending on the desktop clipboard.
        from PySide6.QtCore import QMimeData
        mime = QMimeData()
        mime.setText("Clip to select")
        mime.setData("application/x-stillpoint-markdown", b"**Clip to select**")
        self.entry = ClipboardEntry.capture(mime)
        self._history.add(self.entry)
        self.copies = []
        self.errors = []

    def _set_clipboard(self, entry):
        self.copies.append(entry)

    def _shortcut_status(self, message):
        self.errors.append(message)


def test_popup_roundtrip_keeps_original_mime_and_pins_in_owner(qtbot, qapp, tmp_path, monkeypatch):
    class Socket(QObject):
        disconnected = Signal()

    class Channel(QObject):
        received = Signal(dict)

        def __init__(self):
            super().__init__()
            self.socket = Socket()

        def send(self, message):
            if message["type"] == "request":
                QuickCaptureCompanion._message(proxy, message)
            elif message["type"] == "response":
                QTimer.singleShot(0, lambda: self.received.emit(message))

    owner = Owner(qapp, tmp_path)
    proxy = ClipboardCompanion(owner, QPoint(100, 100))
    channel = Channel()
    proxy.channel = channel
    host = ClipboardHost(qapp, channel)
    monkeypatch.setattr(host, "_closed", lambda: None)
    try:
        host.message(dict(type="init", state=pack(proxy.state)))
        qtbot.addWidget(host.window)
        picker = host.window
        assert picker.parent() is None
        picker.toggle_pin(picker.rows.item(0))
        assert owner.entry.pinned
        assert list((tmp_path / "pins").glob("*.clip"))
        assert picker.history.entries[0].pinned
        picker._choose(picker.rows.item(0))
        assert owner.copies == [owner.entry]
        assert bytes(owner.copies[0].make_mime().data("application/x-stillpoint-markdown")) == b"**Clip to select**"
        picker.present(QPoint(100, 100), vi_keys=False)
        picker._clear()
        assert owner.copies[-1] is None
        assert owner._history.entries == [owner.entry]
        picker.toggle_pin(picker.rows.item(0))
        picker._clear()
        assert not owner._history.entries
        assert not picker.history.entries
    finally:
        proxy.server.close()
        proxy.deleteLater()


@pytest.mark.parametrize("native_focus", [False, True])
def test_clipboard_popup_process_does_not_activate_main_app(qtbot, qapp, tmp_path, native_focus):
    owner = Owner(qapp, tmp_path)
    native = None
    if native_focus:
        if sys.platform != "darwin" or qapp.platformName() != "cocoa":
            pytest.skip("Requires a live macOS desktop")
        from sp.app.ui.capture_focus import _MacFocus
        native = _MacFocus()
        original = native.foreground()
        if not original[1] or original[1] == os.getpid():
            pytest.skip("Requires another application initially focused")
    proxy = ClipboardCompanion(owner, QPoint(100, 100))
    exited, owner_activated = [], []
    proxy.exited.connect(lambda: exited.append(True))
    monitor = QTimer()
    if native is not None:
        monitor.timeout.connect(lambda: owner_activated.append(True)
                                if native.foreground()[1] == os.getpid() else None)
        monitor.start(10)
    try:
        proxy.present()
        wait_for(lambda: proxy.channel is not None and not proxy.timer.isActive())
        assert proxy.process.processId() != os.getpid()
        assert not owner.errors
        if native is not None:
            wait_for(lambda: native.foreground()[1] == proxy.process.processId())
        proxy.close()
        wait_for(lambda: bool(exited))
        if native is not None:
            wait_for(lambda: native.foreground()[1] == original[1])
        assert not owner_activated
    finally:
        monitor.stop()
        if not exited:
            proxy.process.kill()
            proxy.process.waitForFinished(3000)
