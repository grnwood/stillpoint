import ctypes
import os
import sys
import time

import pytest
from PySide6.QtCore import QPoint, QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QMainWindow

from sp.app.recorder_companion import present_recorder
from sp.app.ui.capture_focus import _MacFocus


def wait_for(predicate):
    deadline = time.monotonic() + 20
    while not predicate() and time.monotonic() < deadline:
        QTest.qWait(10)
    assert predicate()


@pytest.mark.parametrize("kind", ["voice", "screen"])
def test_native_recorder_activates_only_child_and_reuses_process(qtbot, qapp, kind, monkeypatch):
    if sys.platform != "darwin" or qapp.platformName() != "cocoa":
        pytest.skip("Requires a live macOS desktop")
    native = _MacFocus()
    original = native.foreground()
    if not original[1] or original[1] == os.getpid():
        pytest.skip("Requires another app initially focused")
    owner = QMainWindow()
    qtbot.addWidget(owner)
    qapp.processEvents()
    native.activate(original)
    wait_for(lambda: native.foreground()[1] == original[1])
    raised = []
    monkeypatch.setattr(owner, "raise_", lambda: raised.append(True))
    monkeypatch.setattr(owner, "activateWindow", lambda: raised.append(True))
    activated, exited = [], []
    monitor = QTimer()
    monitor.timeout.connect(lambda: activated.append(True)
                            if native.foreground()[1] == os.getpid() else None)
    monitor.start(5)
    proxy = present_recorder(owner, kind, auto_start=False, anchor=QPoint(100, 100))
    assert proxy._restore_focus is not None
    proxy.exited.connect(lambda: exited.append(True))
    try:
        wait_for(lambda: bool(exited) or (proxy.channel is not None and not proxy.timer.isActive()))
        assert not exited, "Recorder process exited before becoming ready"
        wait_for(lambda: native.foreground()[1] == proxy.process.processId())
        wait_for(lambda: proxy._state == "idle")
        assert proxy.process.processId() != os.getpid()
        assert present_recorder(owner, kind, auto_start=False, anchor=QPoint(100, 100)) is proxy
        proxy.close()
        wait_for(lambda: bool(exited))
        wait_for(lambda: native.foreground()[1] == original[1])
        assert not activated
        assert not raised
    finally:
        monitor.stop()
        if not exited:
            proxy.process.kill()
            proxy.process.waitForFinished(3000)


def test_native_recording_tool_remains_visible_when_app_deactivates(qtbot, qapp):
    if sys.platform != "darwin" or qapp.platformName() != "cocoa":
        pytest.skip("Requires a live macOS desktop")
    from sp.app.ui.screen_record_dialog import ScreenRecordDialog
    native = _MacFocus()
    original = native.foreground()
    if not original[1] or original[1] == os.getpid():
        pytest.skip("Requires another app initially focused")
    panel = ScreenRecordDialog(None, "", None)
    qtbot.addWidget(panel)
    panel.show()
    # Exercise the actual recording-bar layout without starting capture.
    panel._state = "starting"
    panel._compact(True)
    QTest.qWait(400)
    qapp.processEvents()
    window = native.send(ctypes.c_void_p, int(panel.winId()), b"window")
    assert window
    assert not native.send(ctypes.c_bool, window, b"hidesOnDeactivate")
    behavior = native.send(ctypes.c_ulong, window, b"collectionBehavior")
    assert behavior & 1
    assert behavior & (1 << 8)
    native.activate(original)
    wait_for(lambda: native.foreground()[1] == original[1])
    qapp.processEvents()
    assert native.send(ctypes.c_bool, window, b"isVisible")
    panel._state = "idle"
    panel.close()
