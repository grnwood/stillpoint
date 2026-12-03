import errno
from pathlib import Path
from types import SimpleNamespace

import pytest
from PySide6.QtCore import QPoint, Qt, QTimer
from PySide6.QtWidgets import QDialog, QMenu, QMessageBox

from sp.attachment_ops import move_attachments
from sp.app.ui import attachments_panel as panel_module


@pytest.fixture
def attachment_pages(tmp_path):
    source = tmp_path / "Source" / "Source.md"
    target = tmp_path / "Target" / "Target.md"
    for page in (source, target):
        page.parent.mkdir()
        page.write_text(f"# {page.stem}\n")
    for name in ("a.pdf", "b.png", "keep.pdf"):
        (source.parent / name).write_bytes(name.encode())
    return tmp_path, source, target


def select_files(panel, names):
    panel.attachments_list.clearSelection()
    for name in names:
        item = next(item for row in range(panel.attachments_list.count())
                    if Path(panel_module._item_path(item := panel.attachments_list.item(row))).name == name)
        item.setSelected(True)


def choose_destination(monkeypatch, target, accepted=True):
    dialogs = []

    class FakeDialog:
        def __init__(self, *args, **kwargs):
            self.options = kwargs
            self.search = SimpleNamespace(setPlaceholderText=lambda text: setattr(self, "hint", text))
            dialogs.append(self)

        def setWindowTitle(self, title):
            self.title = title

        def exec(self):
            return QDialog.Accepted if accepted else QDialog.Rejected

        def selected_path(self):
            return target

    monkeypatch.setattr(panel_module, "JumpToPageDialog", FakeDialog)
    return dialogs


@pytest.mark.parametrize("names", [("a.pdf",), ("a.pdf", "b.png")])
def test_move_selected_attachments_to_target_page_folder(qtbot, attachment_pages, monkeypatch, names):
    root, source, target = attachment_pages
    panel = panel_module.AttachmentsPanel()
    panel.set_vault_root(str(root))
    qtbot.addWidget(panel)
    panel.set_page(source)
    select_files(panel, names)
    dialogs = choose_destination(monkeypatch, "/Target/Target.md")
    changes = []
    panel.attachmentsModified.connect(changes.append)

    def choose_move_action():
        menu = panel.findChildren(QMenu)[-1]
        action = next(action for action in menu.actions() if action.text() == "Move To…")
        menu.close()
        action.trigger()

    QTimer.singleShot(0, choose_move_action)
    selected_item = panel.attachments_list.selectedItems()[0]
    panel._on_attachments_context_menu(panel.attachments_list.visualItemRect(selected_item).center())
    assert dialogs[0].title == "Move To…"
    assert f"Move {len(names)} attachment" in dialogs[0].hint
    for name in names:
        assert not (source.parent / name).exists()
        assert (target.parent / name).read_bytes() == name.encode()
    assert (source.parent / "keep.pdf").read_bytes() == b"keep.pdf"
    assert source.read_text() == "# Source\n"
    assert target.read_text() == "# Target\n"
    assert panel.attachments_list.count() == 3 - len(names)
    assert panel.current_page_path == source
    assert changes == ["attachments moved"]


def test_cancel_attachment_move_preserves_everything(qtbot, attachment_pages, monkeypatch):
    root, source, target = attachment_pages
    panel = panel_module.AttachmentsPanel()
    panel.set_vault_root(str(root))
    qtbot.addWidget(panel)
    panel.set_page(source)
    select_files(panel, ["a.pdf", "b.png"])
    choose_destination(monkeypatch, "/Target/Target.md", accepted=False)
    panel._move_selected_attachments()
    assert (source.parent / "a.pdf").exists()
    assert (source.parent / "b.png").exists()
    assert list(target.parent.iterdir()) == [target]


def test_panel_reports_collision_without_moving_any_selection(qtbot, attachment_pages, monkeypatch):
    root, source, target = attachment_pages
    (target.parent / "b.png").write_bytes(b"existing")
    panel = panel_module.AttachmentsPanel()
    panel.set_vault_root(str(root))
    qtbot.addWidget(panel)
    panel.set_page(source)
    select_files(panel, ["a.pdf", "b.png"])
    choose_destination(monkeypatch, "/Target/Target.md")
    errors, changes = [], []
    monkeypatch.setattr(QMessageBox, "warning", lambda *args: errors.append(args[-1]))
    panel.attachmentsModified.connect(changes.append)
    panel._move_selected_attachments()
    assert errors == ["b.png already exists on the destination page."]
    assert changes == []
    assert panel.attachments_list.count() == 3
    assert (source.parent / "a.pdf").exists()
    assert (target.parent / "b.png").read_bytes() == b"existing"


def test_batch_collision_moves_nothing(attachment_pages):
    root, source, target = attachment_pages
    (target.parent / "b.png").write_bytes(b"existing")
    with pytest.raises(FileExistsError):
        move_attachments(root, "/Source/Source.md", "/Target/Target.md", ["/Source/a.pdf", "/Source/b.png"])
    assert (source.parent / "a.pdf").read_bytes() == b"a.pdf"
    assert (source.parent / "b.png").read_bytes() == b"b.png"
    assert not (target.parent / "a.pdf").exists()
    assert (target.parent / "b.png").read_bytes() == b"existing"


@pytest.mark.parametrize("path", ["/Source/Source.md", "/Target/Target.md", "/../outside.pdf", "/Source/missing.pdf"])
def test_attachment_move_rejects_page_foreign_missing_and_outside_files(attachment_pages, path):
    root, source, target = attachment_pages
    with pytest.raises((ValueError, FileNotFoundError)):
        move_attachments(root, "/Source/Source.md", "/Target/Target.md", ["/Source/a.pdf", path])
    assert (source.parent / "a.pdf").exists()
    assert list(target.parent.iterdir()) == [target]


def test_attachment_move_same_page_is_noop(attachment_pages):
    root, source, target = attachment_pages
    assert move_attachments(root, "/Source/Source.md", "/Source/Source.md", ["/Source/a.pdf"]) == []
    assert (source.parent / "a.pdf").exists()


def test_move_failure_rolls_back_completed_files(attachment_pages, monkeypatch):
    from sp import attachment_ops
    root, source, target = attachment_pages
    original = attachment_ops._move_without_replacing

    def fail_second(incoming, outgoing):
        if incoming == source.parent / "b.png":
            raise OSError("Disk error")
        original(incoming, outgoing)

    monkeypatch.setattr(attachment_ops, "_move_without_replacing", fail_second)
    with pytest.raises(OSError, match="Disk error"):
        move_attachments(root, "/Source/Source.md", "/Target/Target.md", ["/Source/a.pdf", "/Source/b.png"])
    for name in ("a.pdf", "b.png"):
        assert (source.parent / name).read_bytes() == name.encode()
        assert not (target.parent / name).exists()


def test_move_supports_destination_on_another_filesystem(attachment_pages, monkeypatch):
    from sp import attachment_ops
    root, source, target = attachment_pages
    monkeypatch.setattr(attachment_ops.os, "link", lambda *args: (_ for _ in ()).throw(OSError(errno.EXDEV, "Cross-device link")))
    move_attachments(root, "/Source/Source.md", "/Target/Target.md", ["/Source/a.pdf"])
    assert not (source.parent / "a.pdf").exists()
    assert (target.parent / "a.pdf").read_bytes() == b"a.pdf"


@pytest.mark.parametrize("selected_count", [0, 1, 2])
def test_attachment_context_menu_move_supports_single_and_multi_selection(qtbot, attachment_pages, monkeypatch, selected_count):
    root, source, target = attachment_pages
    panel = panel_module.AttachmentsPanel()
    panel.set_vault_root(str(root))
    qtbot.addWidget(panel)
    panel.set_page(source)
    select_files(panel, ["a.pdf", "b.png"][:selected_count])
    captured = []
    def inspect_menu():
        menu = panel.findChildren(QMenu)[-1]
        captured.append(menu)
        menu.close()

    QTimer.singleShot(0, inspect_menu)
    panel._on_attachments_context_menu(QPoint(-1, -1))
    action = next(action for action in captured[0].actions() if action.text() == "Move To…")
    assert action.isEnabled() == bool(selected_count)
    assert len(panel.attachments_list.selectedItems()) == selected_count


def test_remote_batch_move_updates_index_and_both_attachment_lists(qtbot, attachment_pages, monkeypatch):
    from sp.server import api
    root, source, target = attachment_pages
    monkeypatch.setattr(api, "_get_vault_root", lambda: root)
    removed, added, requests = [], [], []
    monkeypatch.setattr(api.config, "delete_attachment_entry", removed.append)
    monkeypatch.setattr(api.config, "upsert_attachment_entry", lambda *args: added.append(args))
    entries = ["/Source/a.pdf", "/Source/b.png", "/Source/keep.pdf"]

    class Client:
        def get(self, path, params):
            page = params.get("page_path")
            paths = entries if page == "/Source/Source.md" else [record[1] for record in added]
            return SimpleNamespace(status_code=200, raise_for_status=lambda: None,
                                   json=lambda: {"attachments": [{"attachment_path": p} for p in paths]})

        def post(self, path, json):
            requests.append((path, json))
            assert path == "/files/move"
            result = api.move_file_attachments(api.AttachmentMovePayload(**json))
            entries[:] = [p for p in entries if p not in removed]
            return SimpleNamespace(status_code=200, raise_for_status=lambda: None, json=lambda: result)

    panel = panel_module.AttachmentsPanel(api_client=Client())
    panel.set_remote_mode(True, "https://example.test")
    panel.set_remote_vault_root(str(root))
    monkeypatch.setattr(panel, "_get_remote_cache_root", lambda: root / "cache")
    qtbot.addWidget(panel)
    panel.set_page(source)
    select_files(panel, ["a.pdf", "b.png"])
    choose_destination(monkeypatch, "/Target/Target.md")
    panel._page_attachment_cache["/Target/Target.md"] = set()
    panel._move_selected_attachments()
    assert requests == [("/files/move", {"page_path": "/Source/Source.md", "target_page_path": "/Target/Target.md",
                                         "attachment_paths": ["/Source/a.pdf", "/Source/b.png"]})]
    assert removed == ["/Source/a.pdf", "/Source/b.png"]
    assert added == [("/Target/Target.md", "/Target/a.pdf", str(target.parent / "a.pdf")),
                     ("/Target/Target.md", "/Target/b.png", str(target.parent / "b.png"))]
    assert panel.attachments_list.count() == 1
    panel.set_page(target)
    assert panel.attachments_list.count() == 2
    assert (target.parent / "a.pdf").read_bytes() == b"a.pdf"


def test_api_move_collision_is_409_and_preserves_index(attachment_pages, monkeypatch):
    from fastapi import HTTPException
    from sp.server import api
    root, source, target = attachment_pages
    (target.parent / "b.png").write_bytes(b"existing")
    monkeypatch.setattr(api, "_get_vault_root", lambda: root)
    removed = []
    monkeypatch.setattr(api.config, "delete_attachment_entry", removed.append)
    with pytest.raises(HTTPException) as error:
        api.move_file_attachments(api.AttachmentMovePayload(
            page_path="/Source/Source.md", target_page_path="/Target/Target.md",
            attachment_paths=["/Source/a.pdf", "/Source/b.png"]))
    assert error.value.status_code == 409
    assert removed == []
    assert (source.parent / "a.pdf").exists()
