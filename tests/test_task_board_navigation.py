from pathlib import Path
from types import SimpleNamespace

import pytest
from PySide6.QtNetwork import QLocalServer
from PySide6.QtWidgets import QWidget

from sp.app.ui import task_board_navigation
from sp.app.ui.task_board import TaskBoardWindow


class FakeWindow(QWidget):
    def __init__(self, vault_root: Path):
        super().__init__()
        self.vault_root = str(vault_root)
        self._remote_mode = False
        self.opened = []

    def _open_file(self, path: str, **kwargs):
        self.opened.append((path, kwargs))


def test_board_navigation_opens_page_in_running_window(qapp, tmp_path: Path):
    vault = tmp_path / "vault"
    page = vault / "app" / "page" / "page.md"
    page.parent.mkdir(parents=True)
    page.write_text("# Page\n", encoding="utf-8")
    window = FakeWindow(vault)
    server = task_board_navigation.BoardNavigationServer(window)
    try:
        assert server.server.isListening(), server.server.errorString()
        assert task_board_navigation.request_open_page(vault, "/app/page/page.md")
        for _ in range(20):
            qapp.processEvents()
            if window.opened:
                break
        assert window.opened == [("/app/page/page.md", {})]

        assert task_board_navigation.request_open_page(vault, "/app/page/page.md", line=9)
        for _ in range(20):
            qapp.processEvents()
            if len(window.opened) == 2:
                break
        assert window.opened[-1] == ("/app/page/page.md", {"source_line": 9})

        assert task_board_navigation.request_open_page(vault, "/missing/missing.md")
        for _ in range(10):
            qapp.processEvents()
        assert len(window.opened) == 2
    finally:
        server.close()
        window.close()
        QLocalServer.removeServer(task_board_navigation.socket_name(vault))


def test_board_navigation_launches_main_at_page(tmp_path: Path, monkeypatch):
    calls = []
    monkeypatch.setattr(task_board_navigation.subprocess, "Popen",
                        lambda command, **kwargs: calls.append((command, kwargs)))
    task_board_navigation.launch_stillpoint_page(tmp_path, "/app/page/page.md")
    command, kwargs = calls[0]
    assert command[-6:] == ["--vault", str(tmp_path.resolve()), "--open-page", "/app/page/page.md", "--port", "0"]
    assert kwargs["stdin"] == task_board_navigation.subprocess.DEVNULL


def test_board_navigation_launch_preserves_source_line(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(task_board_navigation.subprocess, "Popen", lambda command, **kwargs: calls.append(command))
    task_board_navigation.launch_stillpoint_page(tmp_path, "/Page/Page.md", line=37)
    assert calls[0][-2:] == ["--open-line", "37"]


def test_startup_selects_requested_source_line(main_window, qapp):
    main_window._auto_load_initial_file(preferred_path="/PageA/PageA.md", source_line=3)
    qapp.processEvents()
    assert main_window.current_path == "/PageA/PageA.md"
    assert main_window.editor.textCursor().blockNumber() == 2


def test_startup_line_target_overrides_remembered_scroll(main_window, qapp, monkeypatch):
    window = main_window
    path = "/PageA/PageA.md"
    content = "\n".join(f"Task line {line}" for line in range(1, 151))
    monkeypatch.setattr(window.http, "post", lambda *args, **kwargs: SimpleNamespace(
        raise_for_status=lambda: None, json=lambda: {"content": content}))
    monkeypatch.setattr(window, "_schedule_page_hydration", lambda *args, **kwargs: None)
    window._history_cursor_positions[path] = 0
    window._history_scroll_positions[path] = 0
    window.hide()
    window._auto_load_initial_file(preferred_path=path, source_line=120)
    window.show()
    qapp.processEvents()
    assert window.editor.textCursor().blockNumber() == 119
    assert window.editor.verticalScrollBar().value() > 0
    assert window.editor.viewport().rect().intersects(window.editor.cursorRect())


def test_board_links_select_exact_line_across_pages_and_repeated_clicks(main_window, qapp):
    window = main_window
    server = task_board_navigation.BoardNavigationServer(window)
    board = SimpleNamespace(vault_root=Path(window.vault_root), statusBar=window.statusBar)
    try:
        assert server.server.isListening(), server.server.errorString()
        for path, line in [("/PageA/PageA.md", 4), ("/PageA/PageA.md", 1),
                           ("/PageB/PageB.md", 3), ("/PageA/PageA.md", 3),
                           ("/PageB/PageB.md", 1)]:
            TaskBoardWindow.go_to_page(board, {"path": path, "line": line})
            for _ in range(20):
                qapp.processEvents()
                if window.current_path == path and window.editor.textCursor().blockNumber() == line - 1:
                    break
            assert window.current_path == path
            assert window.editor.textCursor().blockNumber() == line - 1
            assert window.editor.textCursor().hasSelection()
    finally:
        server.close()
        QLocalServer.removeServer(task_board_navigation.socket_name(window.vault_root))


@pytest.mark.parametrize("same_page", [False, True])
def test_line_target_survives_deferred_mode_navigation(main_window, qapp, same_page):
    window = main_window
    window._open_file("/PageA/PageA.md")
    path = "/PageA/PageA.md" if same_page else "/PageB/PageB.md"
    closed = []
    window._mode_window = SimpleNamespace(close=lambda: closed.append(True))
    window._open_file(path, source_line=4)
    assert closed == [True]
    window._mode_window = None
    window._mode_window_pending = False
    window._process_mode_pending()
    qapp.processEvents()
    assert window.current_path == path
    assert window.editor.textCursor().blockNumber() == 3
