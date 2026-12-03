from pathlib import Path
from types import SimpleNamespace

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest

from sp.app.ui.attachments_panel import AttachmentsPanel


def click(panel, row, modifiers=Qt.NoModifier):
    listing = panel.attachments_list
    QTest.mouseClick(listing.viewport(), Qt.LeftButton, modifiers,
                     listing.visualItemRect(listing.item(row)).center())


@pytest.mark.parametrize("selection", ["range", "individual"])
@pytest.mark.parametrize("delete_with", ["keyboard", "button"])
def test_delete_multiple_local_attachments_keeps_unselected_files(
    qtbot, tmp_path, selection, delete_with,
):
    page = tmp_path / "Page.md"
    page.write_text("# Page")
    for name in ("a.pdf", "b.pdf", "c.pdf"):
        (tmp_path / name).write_bytes(b"attachment")
    panel = AttachmentsPanel()
    panel.resize(400, 300)
    qtbot.addWidget(panel)
    panel.set_page(page)
    click(panel, 0)
    if selection == "range":
        click(panel, 1, Qt.ShiftModifier)
        expected = {"c.pdf"}
    else:
        click(panel, 2, Qt.ControlModifier)
        expected = {"b.pdf"}
    assert len(panel.attachments_list.selectedItems()) == 2
    assert panel.remove_button.isEnabled()
    changes = []
    panel.attachmentsModified.connect(changes.append)
    if delete_with == "keyboard":
        QTest.keyClick(panel.attachments_list, Qt.Key_Delete)
    else:
        QTest.mouseClick(panel.remove_button, Qt.LeftButton)
    assert {p.name for p in tmp_path.iterdir()} == expected | {"Page.md"}
    assert page.read_text() == "# Page"
    assert panel.attachments_list.count() == 1
    assert not panel.remove_button.isEnabled()
    assert changes == ["attachments removed"]


def test_multiselect_remote_delete_sends_all_selected_paths(qtbot, tmp_path, monkeypatch):
    entries = [{"attachment_path": f"/Page/{name}.pdf"} for name in ("a", "b", "c")]
    deleted = []

    class Client:
        def get(self, path, params):
            return SimpleNamespace(status_code=200, raise_for_status=lambda: None,
                                   json=lambda: {"attachments": list(entries)})

        def post(self, path, json):
            assert path == "/files/delete"
            deleted.extend(json["paths"])
            entries[:] = [e for e in entries if e["attachment_path"] not in deleted]
            return SimpleNamespace(status_code=200, raise_for_status=lambda: None)

    panel = AttachmentsPanel(api_client=Client())
    panel.set_remote_mode(True, "https://example.test")
    panel.set_remote_vault_root("/vault")
    monkeypatch.setattr(panel, "_get_remote_cache_root", lambda: tmp_path)
    panel.resize(400, 300)
    qtbot.addWidget(panel)
    panel.set_page(Path("/vault/Page/Page.md"))
    click(panel, 0)
    click(panel, 2, Qt.ControlModifier)
    assert len(panel.attachments_list.selectedItems()) == 2
    QTest.keyClick(panel.attachments_list, Qt.Key_Delete)
    assert deleted == ["/Page/a.pdf", "/Page/c.pdf"]
    assert panel.attachments_list.count() == 1


def test_macos_backspace_deletes_selected_attachment(qtbot, tmp_path, monkeypatch):
    monkeypatch.setattr("sp.app.ui.attachments_panel.sys.platform", "darwin")
    page = tmp_path / "Page.md"
    page.write_text("# Page")
    attachment = tmp_path / "a.pdf"
    attachment.write_bytes(b"attachment")
    panel = AttachmentsPanel()
    qtbot.addWidget(panel)
    panel.set_page(page)
    click(panel, 0)
    QTest.keyClick(panel.attachments_list, Qt.Key_Backspace)
    assert not attachment.exists()
    assert page.exists()


def test_reveal_attachments_focuses_first_visible_file_and_supports_vi(qtbot, qapp, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QTabWidget, QVBoxLayout, QWidget
    from sp.app import config
    from sp.app.ui.main_window import MainWindow

    monkeypatch.setattr(config, "load_vi_mode_enabled", lambda: True)
    page = tmp_path / "Page.md"
    page.write_text("# Page")
    for name in ("a.pdf", "b.pdf", "hidden.png"):
        (tmp_path / name).write_bytes(b"attachment")
    host = QWidget()
    tabs = QTabWidget()
    QVBoxLayout(host).addWidget(tabs)
    panel = AttachmentsPanel()
    tabs.addTab(QWidget(), "Other")
    tabs.addTab(panel, "Attachments")
    qtbot.addWidget(host)
    panel.set_page(page)
    panel.group_button.setChecked(True)
    panel.filename_filter.setText(".pdf")
    owner = SimpleNamespace(_ensure_right_panel_visible=lambda: None,
                            right_panel=SimpleNamespace(tabs=tabs, attachments_panel=panel))
    MainWindow._focus_attachments_tab(owner)
    qapp.processEvents()
    listing = panel.attachments_list
    assert tabs.currentWidget() is panel
    assert listing.hasFocus()
    assert Path(listing.currentItem().data(Qt.UserRole)).name == "a.pdf"
    assert len(listing.selectedItems()) == 1
    for key, expected in ((Qt.Key_J, "b.pdf"), (Qt.Key_K, "a.pdf"),
                          (Qt.Key_Down, "b.pdf"), (Qt.Key_Up, "a.pdf")):
        QTest.keyClick(listing, key)
        assert Path(listing.currentItem().data(Qt.UserRole)).name == expected
    panel.focus_first_attachment()
    assert len(listing.selectedItems()) == 1


def test_focus_empty_attachment_list_does_not_request_invalid_row(qtbot, tmp_path):
    page = tmp_path / "Page.md"
    page.write_text("# Page")
    panel = AttachmentsPanel()
    qtbot.addWidget(panel)
    panel.set_page(page)
    panel.focus_first_attachment()
    assert panel.attachments_list.hasFocus()
    assert panel.attachments_list.currentItem() is None
    assert panel.attachments_list.selectedItems() == []
    QTest.keyClick(panel.attachments_list, Qt.Key_Return)
    assert panel.attachments_list.currentItem() is None


@pytest.mark.parametrize("key", [Qt.Key_Return, Qt.Key_Enter])
@pytest.mark.parametrize("suffix", ["pdf", "mmd"])
def test_enter_opens_focused_attachment_like_double_click(qtbot, tmp_path, monkeypatch, key, suffix):
    from PySide6.QtCore import QEvent
    from PySide6.QtGui import QKeyEvent
    from PySide6.QtWidgets import QApplication

    page = tmp_path / "Page.md"
    page.write_text("# Page")
    attachment = tmp_path / f"example.{suffix}"
    attachment.write_bytes(b"attachment")
    opened = []
    monkeypatch.setattr("sp.app.ui.attachments_panel.open_path_in_system", opened.append)
    panel = AttachmentsPanel()
    panel.mermaidEditorRequested.connect(opened.append)
    qtbot.addWidget(panel)
    panel.set_page(page)
    panel.group_button.setChecked(True)
    panel.focus_first_attachment()
    listing = panel.attachments_list
    listing.setCurrentCell(listing.currentRow(), 2)
    modifiers = Qt.KeypadModifier if key == Qt.Key_Enter else Qt.NoModifier
    QTest.keyClick(listing, key, modifiers)
    assert [str(path) for path in opened] == [str(attachment)]
    # Holding Enter must not launch additional viewers/editors.
    QApplication.sendEvent(listing, QKeyEvent(QEvent.KeyPress, key, modifiers, "", True))
    assert len(opened) == 1
