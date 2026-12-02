from PySide6.QtCore import QObject, QSettings, Signal
from PySide6.QtTest import QTest

from sp.app import config
from sp.app.companion_process import CompanionHost
from sp.app import diagram_editor_process


def test_mindmap_restores_windowed_position_instead_of_forcing_fullscreen(qtbot, qapp, tmp_path, monkeypatch):
    class Socket(QObject):
        disconnected = Signal()
        def waitForBytesWritten(self, *args): return True
    class Channel(QObject):
        received = Signal(dict)
        def __init__(self):
            super().__init__()
            self.socket = Socket()
        def send(self, message): pass
    settings = QSettings(str(tmp_path / "geometry.ini"), QSettings.IniFormat)
    monkeypatch.setattr(diagram_editor_process, "QSettings", lambda *args: settings)
    monkeypatch.setattr(config, "get_active_vault", lambda: None)
    state = dict(kind="mindmap", active_vault=None, path=None, text="",
                 geometry_scope=str(tmp_path), screen=qapp.primaryScreen().name())
    first = CompanionHost(qapp, Channel())
    first.build(state)
    qtbot.addWidget(first.window)
    first.window.showNormal()
    first.window.setGeometry(40, 50, 700, 500)
    QTest.qWait(40)
    expected = first.window.geometry()
    first.window.close()
    second = CompanionHost(qapp, Channel())
    second.build(state)
    qtbot.addWidget(second.window)
    QTest.qWait(40)
    assert second._geometry_restored
    assert not second.window.isFullScreen()
    assert second.window.geometry() == expected
    second.window.close()
