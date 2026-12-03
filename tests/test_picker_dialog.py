"""Shared popup presentation must preserve dismissal and dialog titles."""
import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QFontInfo
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QLineEdit, QVBoxLayout

from sp.app.ui.picker_dialog import PickerDialog


def test_picker_header_tracks_title_without_duplicating_on_reopen(qapp):
    dialog = PickerDialog()
    dialog.setWindowTitle("Jump to Page")
    layout = QVBoxLayout(dialog)
    search = QLineEdit()
    layout.addWidget(search)
    try:
        assert dialog.windowType() == Qt.Popup
        assert dialog.windowFlags() & Qt.FramelessWindowHint
        assert QFontInfo(dialog.font()).fixedPitch()
        dialog.show()
        qapp.processEvents()
        assert layout.itemAt(0).widget() is dialog.picker_header
        assert dialog.picker_header.text() == "▸ JUMP TO PAGE"
        dialog.setWindowTitle("Move To…")
        assert dialog.picker_header.text() == "▸ MOVE TO…"
        QTest.keyClick(search, Qt.Key_Escape)
        assert not dialog.isVisible()
        dialog.show()
        qapp.processEvents()
        assert layout.count() == 2
    finally:
        dialog.close()


@pytest.mark.parametrize("mode", ["jump", "bookmarks", "insert_link", "create_new", "move_text"])
def test_page_picker_modes_share_chromeless_style(qapp, monkeypatch, mode):
    from sp.app.ui.jump_dialog import JumpToPageDialog

    monkeypatch.setattr("sp.app.ui.jump_dialog.config.search_pages", lambda *_: [])
    monkeypatch.setattr("sp.app.ui.jump_dialog.config.load_dialog_geometry", lambda *_: None)
    dialog = JumpToPageDialog(launch_mode=mode, geometry_key=None)
    try:
        assert isinstance(dialog, PickerDialog)
        assert dialog.windowType() == Qt.Popup
        assert dialog.picker_header.text() == "▸ " + dialog.windowTitle().upper()
    finally:
        dialog.close()


@pytest.mark.parametrize("kind", ["jump", "insert", "edit"])
@pytest.mark.parametrize("font_size", [18, 30])
def test_text_heavy_pickers_use_wide_layout_and_full_application_font(qapp, monkeypatch, kind, font_size):
    from PySide6.QtGui import QFontDatabase
    from PySide6.QtWidgets import QWidget
    from sp.app import config
    from sp.app.ui.jump_dialog import JumpToPageDialog
    from sp.app.ui.insert_link_dialog import InsertLinkDialog
    from sp.app.ui.edit_link_dialog import EditLinkDialog

    monkeypatch.setattr(config, "search_pages", lambda *_: [])
    monkeypatch.setattr(config, "load_dialog_geometry", lambda *_: None)
    monkeypatch.setattr(config, "save_dialog_geometry", lambda *_: None)
    previous_font = qapp.font()
    font = QFontDatabase.systemFont(QFontDatabase.GeneralFont)
    font.setPointSize(font_size)
    qapp.setFont(font)
    parent = QWidget()
    parent.resize(1200, 800)
    dialog = {"jump": JumpToPageDialog, "insert": InsertLinkDialog,
              "edit": EditLinkDialog}[kind](parent=parent)
    try:
        dialog.show()
        qapp.processEvents()
        assert dialog.width() >= min(round(parent.width() * .6), qapp.primaryScreen().availableGeometry().width())
        assert dialog.font().family() == font.family()
        assert dialog.font().pointSizeF() == font_size
        assert dialog.list_widget.font().pointSizeF() == font_size
        assert not QFontInfo(dialog.font()).fixedPitch()
    finally:
        dialog.close()
        parent.close()
        qapp.setFont(previous_font)
