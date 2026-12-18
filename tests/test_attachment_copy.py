import json
from pathlib import Path

import httpx
import pytest
from PySide6.QtCore import QPoint, Qt, QTimer
from PySide6.QtWidgets import QMainWindow, QMenu, QMessageBox

from sp import attachment_ops
from sp.attachment_ops import copy_attachments
from sp.app.ui.attachments_panel import AttachmentsPanel, _item_path


@pytest.fixture
def files(tmp_path):
    page = tmp_path / "Page" / "Page.md"
    page.parent.mkdir()
    page.write_text("# Page\n[report.pdf]\n")
    for name in ("report.pdf", "photo.png", "README"):
        (page.parent / name).write_bytes(name.encode() + b"\x00binary")
    return tmp_path, page


def select(panel, names):
    panel.attachments_list.clearSelection()
    for row in range(panel.attachments_list.count()):
        item = panel.attachments_list.item(row)
        if Path(_item_path(item)).name in names:
            item.setSelected(True)


@pytest.mark.parametrize("with_root", [False, True])
def test_context_menu_copies_current_multiselection_and_selects_copies(qtbot, files, with_root):
    root, page = files
    panel = AttachmentsPanel()
    if with_root:
        panel.set_vault_root(str(root))
    qtbot.addWidget(panel)
    panel.set_page(page)
    select(panel, {"report.pdf", "photo.png"})
    changes = []
    panel.attachmentsModified.connect(changes.append)
    def choose_copy():
        menu = panel.findChildren(QMenu)[-1]
        action = next(action for action in menu.actions() if action.text() == "Make a copy")
        menu.close()
        action.trigger()
    QTimer.singleShot(0, choose_copy)
    panel._on_attachments_context_menu(QPoint(-1, -1))
    for name in ("report.pdf", "photo.png"):
        source = page.parent / name
        destination = source.with_name(f"{source.stem}-copy(1){source.suffix}")
        assert destination.read_bytes() == source.read_bytes()
    assert page.read_text() == "# Page\n[report.pdf]\n"
    assert {item.text() for item in panel.attachments_list.selectedItems()} == {"report-copy(1).pdf", "photo-copy(1).png"}
    assert changes == ["attachments copied"]


@pytest.mark.parametrize("name,expected", [
    ("report.pdf", "report-copy(2).pdf"),
    ("report-copy(7).pdf", "report-copy(2).pdf"),
    ("archive.tar.gz", "archive-copy(1).tar.gz"),
    ("README", "README-copy(1)"),
    ("photo.final.PNG", "photo.final-copy(1).PNG"),
])
def test_copy_names_preserve_extensions_and_number_existing_copies(files, name, expected):
    root, page = files
    source = page.parent / name
    source.write_bytes(b"source")
    occupied = page.parent / "REPORT-COPY(1).pdf"
    occupied.write_bytes(b"keep")
    result = copy_attachments(root, "/Page/Page.md", [f"/Page/{name}"])
    assert result == [(source, source.with_name(expected))]
    assert source.with_name(expected).read_bytes() == b"source"
    assert occupied.read_bytes() == b"keep"
    assert source.read_bytes() == b"source"


def test_duplicate_selection_is_only_copied_once(files):
    root, page = files
    assert len(copy_attachments(root, "/Page/Page.md", ["/Page/report.pdf", "/Page/report.pdf"])) == 1


@pytest.mark.parametrize("invalid", ["/Page/Page.md", "/Other/file.pdf", "/Page/missing.pdf", "/../outside.pdf"])
def test_invalid_selection_copies_nothing(files, invalid):
    root, page = files
    with pytest.raises((ValueError, FileNotFoundError)):
        copy_attachments(root, "/Page/Page.md", ["/Page/report.pdf", invalid])
    assert not list(page.parent.glob("*-copy(*)*"))


def test_copy_does_not_follow_a_symlink_outside_the_vault(files, tmp_path):
    root, page = files
    outside = root.parent / f"{root.name}-outside.pdf"
    outside.write_bytes(b"outside")
    (page.parent / "link.pdf").symlink_to(outside)
    try:
        with pytest.raises(ValueError):
            copy_attachments(root, "/Page/Page.md", ["/Page/link.pdf"])
    finally:
        outside.unlink()


def test_concurrent_filename_collision_is_not_overwritten(files, monkeypatch):
    root, page = files
    original = attachment_ops._copy_without_replacing
    def collide(source, destination):
        if destination.name == "report-copy(1).pdf":
            destination.write_bytes(b"concurrent file")
        original(source, destination)
    monkeypatch.setattr(attachment_ops, "_copy_without_replacing", collide)
    copied = copy_attachments(root, "/Page/Page.md", ["/Page/report.pdf"])
    assert copied[0][1].name == "report-copy(2).pdf"
    assert (page.parent / "report-copy(1).pdf").read_bytes() == b"concurrent file"


def test_failed_copy_cleans_partial_file(files, monkeypatch):
    root, page = files
    def fail(incoming, outgoing):
        outgoing.write(b"partial")
        raise OSError("disk full")
    monkeypatch.setattr(attachment_ops.shutil, "copyfileobj", fail)
    with pytest.raises(OSError, match="disk full"):
        copy_attachments(root, "/Page/Page.md", ["/Page/report.pdf"])
    assert not list(page.parent.glob("*-copy(*)*"))
    assert (page.parent / "report.pdf").read_bytes() == b"report.pdf\x00binary"


def test_batch_failure_removes_already_completed_copies(files, monkeypatch):
    root, page = files
    original = attachment_ops._copy_without_replacing
    def fail_second(source, destination):
        if source.name == "photo.png":
            raise OSError("disk full")
        original(source, destination)
    monkeypatch.setattr(attachment_ops, "_copy_without_replacing", fail_second)
    with pytest.raises(OSError, match="disk full"):
        copy_attachments(root, "/Page/Page.md", ["/Page/report.pdf", "/Page/photo.png"])
    assert not list(page.parent.glob("*-copy(*)*"))


def test_remote_copy_retries_auth_updates_index_and_selects_new_file(qtbot, files, monkeypatch):
    from sp.server import api
    root, page = files
    monkeypatch.setattr(api, "_get_vault_root", lambda: root)
    added, requests = [], []
    monkeypatch.setattr(api.config, "upsert_attachment_entry", lambda *args: added.append(args))
    def request(req):
        if req.method == "GET":
            return httpx.Response(200, json={"attachments": [
                {"attachment_path": "/Page/" + path.name} for path in page.parent.iterdir() if path != page]})
        assert req.url.path == "/files/copy"
        requests.append(json.loads(req.content))
        if len(requests) == 1:
            return httpx.Response(401)
        payload = api.AttachmentCopyPayload(**requests[-1])
        return httpx.Response(200, json=api.copy_file_attachments(payload))
    with httpx.Client(base_url="https://vault.test", transport=httpx.MockTransport(request)) as client:
        panel = AttachmentsPanel(api_client=client, auth_prompt=lambda: True)
        panel.set_remote_mode(True, "https://vault.test")
        panel.set_remote_vault_root("/vault")
        monkeypatch.setattr(panel, "_get_remote_cache_root", lambda: root / "cache")
        qtbot.addWidget(panel)
        panel.set_page(Path("/vault/Page/Page.md"))
        select(panel, {"report.pdf"})
        panel._copy_selected_attachments()
        assert requests == [{"page_path": "/Page/Page.md", "attachment_paths": ["/Page/report.pdf"]}] * 2
        assert added == [("/Page/Page.md", "/Page/report-copy(1).pdf", str(page.parent / "report-copy(1).pdf"))]
        assert panel.attachments_list.currentItem().data(Qt.UserRole)["path"] == "/Page/report-copy(1).pdf"
        assert (page.parent / "report.pdf").read_bytes() == (page.parent / "report-copy(1).pdf").read_bytes()


@pytest.mark.parametrize("selected_count,read_only", [(0, False), (1, False), (2, False), (1, True)])
def test_copy_action_requires_selection_and_writable_page(qtbot, files, selected_count, read_only):
    root, page = files
    host = QMainWindow()
    panel = AttachmentsPanel()
    host.setCentralWidget(panel)
    host._ensure_writable = lambda *args, **kwargs: not read_only
    qtbot.addWidget(host)
    panel.set_page(page)
    for row in range(selected_count):
        panel.attachments_list.item(row).setSelected(True)
    actions = []
    def inspect():
        menu = panel.findChildren(QMenu)[-1]
        actions.append(next(action for action in menu.actions() if action.text() == "Make a copy"))
        menu.close()
    QTimer.singleShot(0, inspect)
    panel._on_attachments_context_menu(QPoint(-1, -1))
    assert actions[0].isEnabled() == (bool(selected_count) and not read_only)
    if read_only:
        panel._copy_selected_attachments()
        assert not list(page.parent.glob("*-copy(*)*"))
