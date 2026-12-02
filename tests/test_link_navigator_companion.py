import os
import time
from types import SimpleNamespace

from PySide6.QtTest import QTest
from PySide6.QtWidgets import QMainWindow

from sp.app import config
from sp.app.link_navigator_companion import LinkNavigatorCompanion


def wait_for(predicate):
    deadline = time.monotonic() + 20
    while not predicate() and time.monotonic() < deadline:
        QTest.qWait(10)
    assert predicate()


def test_link_navigation_commands_keep_owner_in_background():
    from sp.app.ui.main_window import MainWindow
    calls = []
    proxy = SimpleNamespace(_is_link_navigator_companion=True,
                            set_page=lambda path: calls.append(("page", path)))
    owner = SimpleNamespace(current_path="/Page.md", vault_root_name="",
        _split_link_anchor=lambda path: (path, ""), _normalize_editor_path=lambda path: path,
        _anchor_slug=lambda anchor: "", _scroll_to_anchor_slug=lambda slug: None,
        _open_file=lambda path: calls.append(("open", path)),
        _finish_link_panel_activation=lambda path, **kwargs: MainWindow._finish_link_panel_activation(owner, path, **kwargs),
        _navigate_history_back=lambda **kwargs: calls.append(("back", kwargs)),
        _navigate_history_forward=lambda **kwargs: calls.append(("forward", kwargs)),
        _go_home=lambda: calls.append("home"), _navigate_hierarchy_up=lambda: calls.append("up"),
        _navigate_hierarchy_down=lambda: calls.append("down"))
    MainWindow._open_link_from_panel(owner, "/Other.md", True, navigator=proxy)
    assert calls == [("open", "/Other.md"), ("page", "/Other.md")]
    proxy.owner = owner
    for command in ("back", "forward", "home", "up", "down"):
        LinkNavigatorCompanion._command(proxy, command)
    assert ("back", {"focus_editor": False}) in calls
    assert ("forward", {"focus_editor": False}) in calls
    assert all(command in calls for command in ("home", "up", "down"))


def test_link_navigator_process_has_separate_identity_and_closes_without_owner(qtbot, tmp_path, monkeypatch):
    owner = QMainWindow()
    owner.current_path = None
    owner.vault_root = str(tmp_path)
    owner._open_page_editor_window = lambda *args: None
    owner._open_link_from_panel = lambda *args, **kwargs: None
    monkeypatch.setattr(config, "get_active_vault", lambda: None)
    qtbot.addWidget(owner)
    proxy = LinkNavigatorCompanion(owner)
    ready, exited = [], []
    proxy.ready.connect(lambda: ready.append(True))
    proxy.exited.connect(lambda: exited.append(True))
    try:
        proxy.present()
        wait_for(lambda: bool(ready))
        assert proxy.process.processId() != os.getpid()
        assert proxy.application_name == "StillPoint Link Navigator"
        assert proxy.has_application_icon
        proxy.set_page(None)
        proxy.close()
        wait_for(lambda: bool(exited))
        assert owner.isVisible()
        assert not owner._companion_windows
    finally:
        if not exited:
            proxy.process.kill()
            proxy.process.waitForFinished(3000)
