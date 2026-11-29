from pathlib import Path

from PySide6.QtNetwork import QLocalServer
from PySide6.QtWidgets import QWidget

from sp.app.ui import task_board_navigation


class FakeWindow(QWidget):
    def __init__(self, vault_root: Path):
        super().__init__()
        self.vault_root = str(vault_root)
        self._remote_mode = False
        self.opened = []

    def _open_file(self, path: str):
        self.opened.append(path)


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
        assert window.opened == ["/app/page/page.md"]

        assert task_board_navigation.request_open_page(vault, "/missing/missing.md")
        for _ in range(10):
            qapp.processEvents()
        assert window.opened == ["/app/page/page.md"]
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
