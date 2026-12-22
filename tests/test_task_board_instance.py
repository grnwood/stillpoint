import uuid

from PySide6.QtWidgets import QWidget

from sp.app.ui import task_board
from sp.app.ui.task_board_instance import TaskBoardInstance, activate_running_board, surface_board


def test_running_board_is_activated_and_second_instance_is_rejected(qapp, tmp_path):
    name = "stillpoint-board-test-" + uuid.uuid4().hex
    lock_path = tmp_path / "board.lock"
    owner = TaskBoardInstance(name=name, lock_path=lock_path)
    contender = TaskBoardInstance(name=name, lock_path=lock_path)
    activations = []
    owner.activated.connect(lambda: activations.append(True))
    try:
        assert owner.claim()
        assert activate_running_board(name)
        for _ in range(10):
            qapp.processEvents()
        assert activations == [True]
        assert not contender.claim()
        for _ in range(10):
            qapp.processEvents()
        assert activations == [True, True]
        # Closing a rejected contender must leave the original server alive.
        contender.close()
        assert activate_running_board(name)
        owner.close()
        assert contender.claim()
    finally:
        owner.close()
        contender.close()


def test_activation_arriving_during_startup_is_delivered_after_window_exists(qapp, tmp_path):
    name = "stillpoint-board-test-" + uuid.uuid4().hex
    owner = TaskBoardInstance(name=name, lock_path=tmp_path / "board.lock")
    try:
        assert owner.claim()
        assert activate_running_board(name)
        activations = []
        owner.activated.connect(lambda: activations.append(True))
        for _ in range(10):
            qapp.processEvents()
        assert activations == [True]
    finally:
        owner.close()


def test_selected_tags_arriving_at_startup_and_reopening_are_delivered(qapp, tmp_path):
    name = "stillpoint-board-test-" + uuid.uuid4().hex
    owner = TaskBoardInstance(name=name, lock_path=tmp_path / "board.lock")
    contender = TaskBoardInstance(name=name, lock_path=tmp_path / "board.lock")
    try:
        assert owner.claim()
        assert activate_running_board(name, filter_text="@alpha @beta")
        filters = []
        owner.filterRequested.connect(filters.append)
        for _ in range(10):
            qapp.processEvents()
        assert filters == ["@alpha @beta"]
        assert not contender.claim(filter_text="")
        for _ in range(10):
            qapp.processEvents()
        assert filters == ["@alpha @beta", ""]
    finally:
        owner.close()
        contender.close()


def test_launch_surfaces_existing_board_without_spawning(monkeypatch, tmp_path):
    monkeypatch.setattr(task_board, "activate_running_board", lambda: True)
    monkeypatch.setattr(task_board.subprocess, "Popen", lambda *a, **kw: (_ for _ in ()).throw(
        AssertionError("Must not spawn a second board")))
    assert task_board.launch(tmp_path) is None


def test_surface_board_restores_minimized_window(qtbot, qapp):
    window = QWidget()
    qtbot.addWidget(window)
    window.showMinimized()
    qapp.processEvents()
    assert window.isMinimized()
    surface_board(window)
    qapp.processEvents()
    assert window.isVisible()
    assert not window.isMinimized()


def test_windows_activation_grants_focus_to_existing_board(monkeypatch):
    from types import SimpleNamespace
    from sp.app.ui import task_board_instance as module
    calls = []
    class Socket:
        def connectToServer(self, name): pass
        def waitForConnected(self, timeout): return True
        def write(self, data): calls.append(("write", data))
        def bytesToWrite(self): return 0
        def disconnectFromServer(self): pass
    def allow(pid): calls.append(("foreground", pid))
    monkeypatch.setattr(module, "QLocalSocket", Socket)
    monkeypatch.setattr(module, "QLockFile", lambda path: SimpleNamespace(getLockInfo=lambda: (12345, "host", "StillPoint")))
    monkeypatch.setattr(module.sys, "platform", "win32")
    monkeypatch.setattr(module.ctypes, "WinDLL", lambda *args, **kwargs:
                        SimpleNamespace(AllowSetForegroundWindow=allow), raising=False)
    assert module.activate_running_board("board-test")
    assert calls == [("foreground", 12345), ("write", b"activate\n")]
