import time
import os
import sys
import pytest

from PySide6.QtCore import QObject, Signal, QRect, QTimer
from PySide6.QtGui import QImage, QPixmap, QColor
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMainWindow, QWidget

from sp.app.screen_capture_companion import ScreenCaptureCompanion, ScreenCaptureHost
from sp.app.quick_capture_companion import QuickCaptureCompanion, pack, unpack


@pytest.mark.parametrize("scale", [1, 1.5, 2])
def test_capture_image_transfer_retains_display_scale(scale):
    image = QImage(800, 600, QImage.Format_ARGB32)
    image.fill(QColor("red"))
    image.setDevicePixelRatio(scale)
    restored = unpack(pack(image))
    assert restored.devicePixelRatio() == scale
    assert restored.size() == image.size()
    assert restored.pixelColor(0, 0) == image.pixelColor(0, 0)


def test_legacy_capture_image_transfer_defaults_to_normal_scale():
    image = QImage(80, 60, QImage.Format_ARGB32)
    image.fill(QColor("red"))
    payload = pack(image)
    payload.pop("__capture_dpr")
    restored = unpack(payload)
    assert restored.devicePixelRatio() == 1
    assert restored.size() == image.size()


def wait_for(predicate):
    deadline = time.monotonic() + 20
    while not predicate() and time.monotonic() < deadline:
        QTest.qWait(10)
    assert predicate()


def test_capture_helper_exchanges_images_without_raising_owner(qtbot, qapp, monkeypatch):
    class Socket(QObject):
        disconnected = Signal()
    class Channel(QObject):
        received = Signal(dict)
        def __init__(self):
            super().__init__()
            self.socket = Socket()
            self.messages = []
        def send(self, message):
            self.messages.append(message)
            if message["type"] == "request":
                QuickCaptureCompanion._message(proxy, message)
            elif message["type"] == "response":
                QTimer.singleShot(0, lambda: self.received.emit(message))
    from types import SimpleNamespace
    from sp.app.ui.screen_capture import ScreenCaptureOverlay
    channel = Channel()
    saved = []
    proxy = SimpleNamespace(channel=channel, callbacks={
        "save": lambda image: saved.append(image) or "capture.png",
        "copy": ScreenCaptureCompanion._copy_image})
    host = ScreenCaptureHost(qapp, channel)
    # Keep the test application alive when the child window closes.
    monkeypatch.setattr(host, "_closed", lambda: None)
    owner = QMainWindow()
    qtbot.addWidget(owner)
    monkeypatch.setattr(owner, "raise_", lambda: (_ for _ in ()).throw(AssertionError("owner raised")))
    image = QImage(800, 600, QImage.Format_ARGB32)
    image.fill(QColor("red"))
    host.message(dict(type="init", state=pack(dict(desktop=image, dpr=2,
        geometry=[-400, 0, 400, 300], writable=True, active_vault=None))))
    qtbot.addWidget(host.window)
    assert isinstance(host.window, ScreenCaptureOverlay)
    assert host.window.parent() is None
    assert host.window.desktop.devicePixelRatio() == 2
    assert host.window.desktop.toImage().pixelColor(0, 0) == QColor("red")
    assert channel.messages[-1]["type"] == "ready"
    assert host._image_request("save", image) == "capture.png"
    assert saved[0].size() == image.size()
    host._image_request("copy", image)
    assert QApplication.clipboard().image().pixelColor(0, 0) == QColor("red")
    host.window.close()


def test_region_capture_runs_in_separate_process_and_restores_after_exit(qtbot, qapp, monkeypatch):
    owner = QMainWindow()
    qtbot.addWidget(owner)
    panel = QWidget(owner)
    desktop = QPixmap(400, 300)
    desktop.fill(QColor("blue"))
    restores = []
    allowed = []
    def restore(): restores.append(True)
    restore.allow_process = allowed.append
    proxy = ScreenCaptureCompanion(panel, desktop, QRect(0, 0, 400, 300), None, restore)
    events = []
    proxy.exited.connect(lambda: events.append("exit"))
    owner_raised = []
    monkeypatch.setattr(owner, "raise_", lambda: owner_raised.append(True))
    monkeypatch.setattr(owner, "activateWindow", lambda: owner_raised.append(True))
    try:
        proxy.present()
        wait_for(lambda: proxy.channel is not None and not proxy.timer.isActive())
        assert proxy.process.processId() != QApplication.applicationPid()
        assert allowed == [proxy.process.processId()]
        assert not owner_raised
        assert not restores
        proxy.close()
        wait_for(lambda: bool(events))
        wait_for(lambda: bool(restores))
        assert restores == [True]
        assert not owner_raised
    finally:
        if not events:
            proxy.process.kill()
            proxy.process.waitForFinished(3000)


def test_native_macos_capture_does_not_activate_owner(qtbot, qapp, monkeypatch):
    from PySide6.QtGui import QGuiApplication
    from sp.app.ui.capture_focus import _MacFocus, capture_focus_restore
    from sp.app.ui import screen_capture
    if sys.platform != "darwin" or QGuiApplication.platformName() != "cocoa":
        pytest.skip("Requires a live macOS desktop")
    native = _MacFocus()
    original = native.foreground()
    if not original[1] or original[1] == os.getpid():
        pytest.skip("Requires another application initially focused")
    owner = QMainWindow()
    qtbot.addWidget(owner)
    panel = QWidget(owner)
    native.activate(original)
    wait_for(lambda: native.foreground()[1] == original[1])
    restore = capture_focus_restore()
    assert restore is not None
    desktop = QPixmap(400, 300)
    desktop.fill(QColor("blue"))
    captures, proxies = [], []
    def freeze(screen):
        captures.append(native.foreground())
        return desktop, QRect(0, 0, 400, 300)
    monkeypatch.setattr(screen_capture, "capture_desktop", freeze)
    exited = []
    owner_activated = []
    timer = QTimer()
    timer.timeout.connect(lambda: owner_activated.append(True) if native.foreground()[1] == os.getpid() else None)
    timer.start(10)
    proxy = None
    try:
        screen_capture.start_capture(panel, None, proxies.append)
        wait_for(lambda: bool(proxies))
        proxy = proxies[0]
        proxy.exited.connect(lambda: exited.append(True))
        assert captures == [original]
        wait_for(lambda: proxy.channel is not None and not proxy.timer.isActive())
        pid = proxy.process.processId()
        wait_for(lambda: native.foreground()[1] == pid)
        assert not owner_activated
        proxy.close()
        wait_for(lambda: bool(exited))
        wait_for(lambda: native.foreground()[1] == original[1])
        QTest.qWait(200)
        assert not owner_activated
        assert native.foreground()[1] == original[1]
    finally:
        timer.stop()
        if proxy is not None and not exited:
            proxy.process.kill()
            proxy.process.waitForFinished(3000)
        restore()
