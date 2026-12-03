import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QTextDocument
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QDialog

from sp.app import config
from sp.app.ui.insert_link_dialog import InsertLinkDialog
from sp.app.ui.edit_link_dialog import EditLinkDialog


@pytest.fixture(params=["insert", "edit", "legacy_edit"])
def link_dialog(request, qtbot, monkeypatch):
    queries = []

    def search(query):
        queries.append(query)
        return [{"path": "/Alpha/Alpha.md", "title": "Alpha"},
                {"path": "/Alpine/Alpine.md", "title": "Alpine"}]

    monkeypatch.setattr(config, "search_pages", search)
    monkeypatch.setattr(config, "load_dialog_geometry", lambda *args: None)
    monkeypatch.setattr(config, "save_dialog_geometry", lambda *args: None)
    if request.param == "legacy_edit":
        dialog = EditLinkDialog(link_to=":Alpha", link_text="Custom label")
        field, label = dialog.search_edit, dialog.text_edit
    else:
        dialog = InsertLinkDialog(selected_text="Custom label", editing=request.param == "edit",
                                  initial_link_target=":Alpha" if request.param == "edit" else None)
        field, label = dialog.search, dialog.link_name
    qtbot.addWidget(dialog)
    return dialog, field, label, queries


def test_typing_and_backspace_in_results_refine_the_query(link_dialog, qapp):
    dialog, field, label, queries = link_dialog
    field.setText("Al")
    dialog.list_widget.setFocus()
    qapp.processEvents()
    QTest.keyClick(dialog.list_widget, Qt.Key_P)
    assert field.text() == "Alp"
    assert queries[-1] == "Alp"
    assert field.hasFocus()
    assert label.text() == "Custom label"
    dialog.list_widget.setFocus()
    QTest.keyClick(dialog.list_widget, Qt.Key_Backspace)
    assert field.text() == "Al"
    assert queries[-1] == "Al"
    assert label.text() == "Custom label"


def test_result_enter_chooses_page_instead_of_inserting_control_characters(link_dialog):
    dialog, field, label, queries = link_dialog
    field.setText("Al")
    item = next(dialog.list_widget.item(row) for row in range(dialog.list_widget.count())
                if isinstance(dialog.list_widget.item(row).data(Qt.UserRole), str))
    dialog.list_widget.setCurrentItem(item)
    dialog.list_widget.setFocus()
    QTest.keyClick(dialog.list_widget, Qt.Key_Return)
    assert dialog.result() == QDialog.Accepted
    target = dialog.link_to() if isinstance(dialog, EditLinkDialog) else dialog.selected_colon_path()
    assert target.lstrip(":") == "Alpha"
    assert label.text() == "Custom label"


def test_refilter_and_http_url_do_not_get_replaced_by_stale_selection(link_dialog):
    dialog, field, label, queries = link_dialog
    field.setText("Al")
    dialog.list_widget.setFocus()
    field.setText("Different query#anchor")
    assert field.text() == "Different query#anchor"
    assert queries[-1] == "Different query"
    field.setText("https://example.test/path")
    assert field.text() == "https://example.test/path"
    assert dialog.list_widget.count() == 0
    assert label.text() == "Custom label"


def test_result_highlighting_keeps_titles_and_html_entities_intact(link_dialog):
    dialog, field, label, queries = link_dialog
    field.setText("& Alp")
    document = QTextDocument()
    document.setHtml(dialog._highlight_search_term("Alpha & Alpine"))
    assert document.toPlainText() == "Alpha & Alpine"


def test_edit_link_starts_with_page_suggestions(qapp, monkeypatch):
    monkeypatch.setattr(config, "search_pages", lambda query: [{"path": "/Alpha/Alpha.md", "title": "Alpha"}])
    monkeypatch.setattr(config, "load_dialog_geometry", lambda *args: None)
    monkeypatch.setattr(config, "save_dialog_geometry", lambda *args: None)
    dialog = InsertLinkDialog(editing=True, initial_link_target=":Alpha", initial_link_label="My label")
    try:
        assert dialog.list_widget.count() == 1
        assert dialog.list_widget.item(0).data(Qt.UserRole) == ":Alpha"
        assert dialog.link_name.text() == "My label"
    finally:
        dialog.close()


def test_legacy_edit_auto_label_keeps_following_user_query(qapp, monkeypatch):
    monkeypatch.setattr(config, "search_pages", lambda query: [])
    dialog = EditLinkDialog(link_to=":Alpha")
    try:
        dialog.search_edit.setText("Beta")
        assert dialog.text_edit.text() == "Beta"
        dialog.search_edit.setText("Gamma")
        assert dialog.text_edit.text() == "Gamma"
    finally:
        dialog.close()


def test_popup_does_not_steal_focus_back_from_link_label(qtbot, monkeypatch):
    monkeypatch.setattr(config, "search_pages", lambda query: [])
    monkeypatch.setattr(config, "load_dialog_geometry", lambda *args: None)
    monkeypatch.setattr(config, "save_dialog_geometry", lambda *args: None)
    dialog = InsertLinkDialog(as_popup=True)
    qtbot.addWidget(dialog)
    QTest.qWait(20)
    dialog.link_name.setFocus()
    QTest.keyClicks(dialog.link_name, "Custom")
    QTest.qWait(200)
    assert dialog.link_name.hasFocus()
    QTest.keyClicks(dialog.link_name, " label")
    assert dialog.link_name.text() == "Custom label"


@pytest.mark.parametrize("kind", ["edit", "legacy_edit"])
def test_edit_link_initial_target_is_selected_for_replacement(qtbot, qapp, monkeypatch, kind):
    monkeypatch.setattr(config, "search_pages", lambda query: [])
    monkeypatch.setattr(config, "load_dialog_geometry", lambda *args: None)
    monkeypatch.setattr(config, "save_dialog_geometry", lambda *args: None)
    if kind == "edit":
        dialog = InsertLinkDialog(editing=True, initial_link_target=":Old", initial_link_label="Custom")
        field = dialog.search
    else:
        dialog = EditLinkDialog(link_to=":Old", link_text="Custom")
        field = dialog.search_edit
    qtbot.addWidget(dialog)
    qapp.processEvents()
    assert field.selectedText() == ":Old"
    QTest.keyClicks(field, "New")
    assert field.text() == "New"
