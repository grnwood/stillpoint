import os
import sys
import time
from types import SimpleNamespace

import pytest
from PySide6.QtCore import QObject, QPointF, QTimer, Signal
from PySide6.QtGui import QColor, QImage
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QMainWindow, QMessageBox

from sp.app.ui.save_changes_dialog import SaveChangesDialog
from sp.app import image_editor_companion as companion
from sp.app.quick_capture_companion import QuickCaptureCompanion, pack
from sp.app.ui import image_editor_window


@pytest.fixture
def image_path(tmp_path):
    path = tmp_path / "photo.png"
    image = QImage(200, 140, QImage.Format_RGB32)
    image.fill(QColor("white"))
    assert image.save(str(path))
    return path


def wait_for(predicate):
    deadline = time.monotonic() + 20
    while not predicate() and time.monotonic() < deadline:
        QTest.qWait(10)
    assert predicate()


def test_macos_open_routes_to_independent_process_and_reuses_editor(qtbot, qapp, image_path, monkeypatch):
    class Proxy(QObject):
        saved = Signal(str)

        def __init__(self, path, owner, **kwargs):
            super().__init__(owner)
            self.path = path.resolve()
            self.presented = 0

        def present(self):
            self.presented += 1

    owner = QMainWindow()
    qtbot.addWidget(owner)
    monkeypatch.setattr(image_editor_window.sys, "platform", "darwin")
    monkeypatch.setattr(image_editor_window.QApplication, "platformName", lambda *args: "cocoa")
    monkeypatch.setattr(companion, "ImageEditorCompanion", Proxy)
    monkeypatch.setattr(owner, "raise_", lambda: pytest.fail("Owner must not be raised"))
    proxy = image_editor_window.open_image_editor(image_path, owner)
    assert isinstance(proxy, Proxy)
    assert image_editor_window.open_image_editor(image_path, owner) is proxy
    assert proxy.presented == 2
    proxy.deleteLater()


def test_host_bridges_remote_save_copy_and_preserves_edits_on_failure(qtbot, qapp, image_path, monkeypatch):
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
            elif message["type"] == "close_cancelled":
                companion.ImageEditorCompanion._message(close_proxy, message)

    channel = Channel()
    owner = QMainWindow()
    qtbot.addWidget(owner)
    owner.setProperty("_sp_closing", True)
    close_proxy = SimpleNamespace(owner=owner, _closing=True)
    saved, warnings = [], []
    proxy = SimpleNamespace(channel=channel, callbacks={
        "save": lambda image, fmt: saved.append((image.copy(), fmt)) or {"ok": True},
        "copy": companion.ImageEditorCompanion._copy_image,
    })
    host = companion.ImageEditorHost(qapp, channel)
    monkeypatch.setattr(host, "_closed", lambda: None)
    monkeypatch.setattr(QMessageBox, "warning", lambda *args: warnings.append(args))
    monkeypatch.setattr(SaveChangesDialog, "question", lambda *args: QMessageBox.Discard)
    host.message(dict(type="init", state=pack(dict(path=str(image_path), read_only=False,
        remote_save=True, vault_root=str(image_path.parent), source_path="/note/photo.png",
        active_vault=None, screen=qapp.primaryScreen().name()))))
    qtbot.addWidget(host.window)
    window = host.window
    window.canvas.annotations.append(("Line", QPointF(20, 40), QPointF(150, 40), QColor("red"), ""))
    assert window.save_changes()
    assert saved[0][1] == "PNG"
    assert saved[0][0].pixelColor(80, 40) == QColor("red")
    assert any(m["type"] == "saved" and m["path"] == str(image_path) for m in channel.messages)
    # Remote original writes belong to the owner callback, not the child's disk.
    assert QImage(str(image_path)).pixelColor(80, 40) == QColor("white")
    window.canvas.copy_image()
    assert qapp.clipboard().image().pixelColor(80, 40) == QColor("red")
    window.canvas.annotations.append(("Line", QPointF(20, 60), QPointF(150, 60), QColor("blue"), ""))
    proxy.callbacks["save"] = lambda *args: {"ok": False, "error": "Upload failed"}
    assert not window.save_changes()
    assert window.canvas.annotations != window._saved_annotations
    assert "Upload failed" in warnings[-1][-1]
    monkeypatch.setattr(SaveChangesDialog, "question", lambda *args: QMessageBox.Cancel)
    host.message(dict(type="close"))
    assert window.isVisible()
    assert channel.messages[-1]["type"] == "close_cancelled"
    assert not close_proxy._closing
    assert not owner.property("_sp_closing")
    monkeypatch.setattr(SaveChangesDialog, "question", lambda *args: QMessageBox.Discard)
    window.close()


def test_folder_navigator_waits_for_image_editor_before_shutdown(qapp):
    from PySide6.QtGui import QCloseEvent
    from sp.app.folder_navigator.window import Window

    class Proxy(QObject):
        exited = Signal()
        _closing = False

        def close(self):
            self._closing = True

    proxy = Proxy()
    closed = []
    owner = SimpleNamespace(_companion_windows=[proxy], all_tabs=lambda: [],
                            _review_dirty=lambda tabs: True,
                            setProperty=lambda *args: None, close=lambda: closed.append(True))
    event = QCloseEvent()
    Window.closeEvent(owner, event)
    assert not event.isAccepted()
    assert proxy._closing
    assert not closed
    proxy.exited.emit()
    qapp.processEvents()
    assert closed == [True]


@pytest.mark.parametrize("remote", [False, True])
def test_real_process_saves_and_notifies_without_activating_owner(qtbot, qapp, image_path, monkeypatch, remote):
    from sp.app import quick_capture_companion

    # Drive the real child UI after initialization, retaining the production
    # socket, image serialization, save callbacks, and shutdown path.
    script = """
import sys
from PySide6.QtCore import QPointF, QTimer
from PySide6.QtGui import QColor
from sp.app.image_editor_companion import ImageEditorHost
from sp.app.companion_process import main
original = ImageEditorHost.build
def build(self, state):
    original(self, state)
    def edit():
        self.window.canvas.annotations.append(('Line', QPointF(20,40), QPointF(150,40), QColor('red'), ''))
        self.window.save_changes()
        self.window.canvas.copy_image()
        self.window.close()
    QTimer.singleShot(0, self.window, edit)
ImageEditorHost.build = build
raise SystemExit(main(['--companion', 'image', '--endpoint', sys.argv[1]]))
"""
    monkeypatch.setattr(quick_capture_companion, "companion_command",
                        lambda kind, endpoint: [sys.executable, "-c", script, endpoint])
    owner = QMainWindow()
    qtbot.addWidget(owner)
    monkeypatch.setattr(owner, "raise_", lambda: pytest.fail("Owner raised"))
    monkeypatch.setattr(owner, "activateWindow", lambda: pytest.fail("Owner activated"))
    writes, notifications, exited = [], [], []
    def save(image, path, image_format):
        writes.append((path, image_format))
        assert image.save(str(path), image_format)
    proxy = companion.ImageEditorCompanion(image_path, owner, save_callback=save if remote else None)
    proxy.saved.connect(notifications.append)
    proxy.exited.connect(lambda: exited.append(True))
    process = proxy.process
    exit_codes = []
    process.finished.connect(lambda code, status: exit_codes.append(code))
    proxy.present()
    try:
        wait_for(lambda: bool(exited))
        assert exit_codes == [0]
        assert notifications == [str(image_path)]
        assert writes == ([(image_path, "PNG")] if remote else [])
        assert QImage(str(image_path)).pixelColor(80, 40) == QColor("red")
        assert qapp.clipboard().image().pixelColor(80, 40) == QColor("red")
    finally:
        if not exited:
            process.kill()
            process.waitForFinished(3000)


def test_native_image_editor_focus_belongs_only_to_child(qtbot, qapp, image_path):
    if sys.platform != "darwin" or qapp.platformName() != "cocoa":
        pytest.skip("Requires the native macOS desktop")
    from sp.app.ui.capture_focus import _MacFocus

    native = _MacFocus()
    original = native.foreground()
    if not original[1] or original[1] == os.getpid():
        pytest.skip("Requires another app initially focused")
    owner = QMainWindow()
    qtbot.addWidget(owner)
    native.activate(original)
    wait_for(lambda: native.foreground()[1] == original[1])
    proxy = image_editor_window.open_image_editor(image_path, owner)
    exited = []
    proxy.exited.connect(lambda: exited.append(True))
    try:
        wait_for(lambda: proxy.channel is not None and not proxy.timer.isActive())
        child_pid = proxy.process.processId()
        assert child_pid != os.getpid()
        wait_for(lambda: native.foreground()[1] == child_pid)
        assert not owner.isActiveWindow()
        assert image_editor_window.open_image_editor(image_path, owner) is proxy
        wait_for(lambda: native.foreground()[1] == child_pid)
        assert not owner.isActiveWindow()
        proxy.close()
        wait_for(lambda: bool(exited))
        assert owner.isVisible()
    finally:
        if not exited:
            proxy.process.kill()
            proxy.process.waitForFinished(3000)
