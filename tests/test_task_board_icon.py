from types import SimpleNamespace

import pytest

from sp.app.ui import task_board
from sp.app.ui import diagram_editor_icons as icons


@pytest.mark.parametrize("frozen", [False, True])
@pytest.mark.parametrize("initial_filter", [None, "@alpha @beta", ""])
def test_board_startup_configures_application_identity_before_showing_window(tmp_path, monkeypatch, frozen, initial_filter):
    from sp.app import gui_gc

    calls, filters = [], []
    signal = SimpleNamespace(connect=lambda callback: None)
    app = SimpleNamespace(aboutToQuit=signal, exec=lambda: 0)
    instance = SimpleNamespace(claim=lambda **kwargs: filters.append(kwargs["filter_text"]) or True, close=lambda: None,
                               activated=signal, filterRequested=signal)
    monkeypatch.setattr(task_board.sys, "frozen", frozen, raising=False)
    monkeypatch.setattr(task_board, "configure_diagram_editor_process", lambda slug: calls.append(("process", slug)))
    monkeypatch.setattr(task_board, "QApplication", lambda args: calls.append(("application", args)) or app)
    monkeypatch.setattr(task_board, "configure_diagram_editor_application", lambda target, slug: calls.append(("icon", slug)))
    monkeypatch.setattr(task_board, "TaskBoardInstance", lambda target: instance)
    def window(root, **kwargs):
        filters.append(kwargs["initial_filter"])
        return SimpleNamespace(show=lambda: calls.append(("show", root)), apply_launch_filter=lambda text: None)
    monkeypatch.setattr(task_board, "TaskBoardWindow", window)
    monkeypatch.setattr(gui_gc, "install_gui_gc", lambda target: None)
    monkeypatch.setattr(task_board.config, "push_active_vault_context", lambda root: None)
    assert task_board.main([str(tmp_path)] + (["--filter", initial_filter] if initial_filter is not None else [])) == 0
    assert calls == [("process", "kanban"), ("application", []), ("icon", "kanban"), ("show", tmp_path)]
    assert filters == [initial_filter, initial_filter]


def test_board_window_and_application_use_same_badged_icon(qapp):
    expected = icons.get_diagram_editor_icon("kanban")
    assert not expected.isNull()
    assert task_board.board_icon().cacheKey() == expected.cacheKey()


def test_board_application_identity_uses_native_mac_icon(qapp, monkeypatch):
    from sp.app.folder_navigator import icon as native
    calls = []
    monkeypatch.setattr(icons.sys, "platform", "darwin")
    monkeypatch.setattr(native, "_set_macos_application_icon", lambda path: calls.append(path) or True)
    icons.configure_diagram_editor_application(qapp, "kanban")
    assert qapp.applicationName() == "StillPoint Kanban"
    assert qapp.applicationDisplayName() == "StillPoint Kanban"
    assert calls and calls[0].name == "Kanban.icns"
