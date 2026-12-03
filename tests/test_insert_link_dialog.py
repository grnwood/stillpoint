"""Unit tests for Insert Link Dialog behavior."""

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFormLayout

from sp.app.ui.insert_link_dialog import InsertLinkDialog


@pytest.fixture(autouse=True)
def patch_dialog_config(monkeypatch):
    monkeypatch.setattr("sp.app.ui.insert_link_dialog.config.load_dialog_geometry", lambda *_: None)
    monkeypatch.setattr("sp.app.ui.insert_link_dialog.config.save_dialog_geometry", lambda *_: None)
    monkeypatch.setattr("sp.app.ui.insert_link_dialog.config.search_pages", lambda *_: [])


def test_dialog_creation(qapp):
    dialog = InsertLinkDialog()
    assert dialog.windowTitle() == "Insert Link"
    dialog.close()


def test_dialog_uses_expanding_left_aligned_form_layout(qapp):
    dialog = InsertLinkDialog()

    assert dialog.form_layout.fieldGrowthPolicy() == QFormLayout.AllNonFixedFieldsGrow
    assert dialog.form_layout.formAlignment() == (Qt.AlignLeft | Qt.AlignTop)

    dialog.close()


def test_selected_text_seeds_link_name_and_cleans_line_breaks(qapp):
    dialog = InsertLinkDialog(selected_text="Line One\nLine Two")
    qapp.processEvents()

    assert dialog.search.text() == ""
    assert dialog.link_name.text() == "Line One Line Two"

    dialog.close()


def test_selected_colon_path_normalizes_non_http(qapp):
    dialog = InsertLinkDialog()
    dialog.search.setText("  :Page A:Child Node#My Anchor  ")

    assert dialog.selected_colon_path() == ":Page_A:Child_Node#My Anchor"
    dialog.close()


def test_selected_colon_path_preserves_http(qapp):
    dialog = InsertLinkDialog()
    dialog.search.setText("https://example.com/some path")

    assert dialog.selected_colon_path() == "https://example.com/some path"
    dialog.close()


def test_selected_http_path_strips_invisible_clipboard_prefix(qapp):
    dialog = InsertLinkDialog(selected_text="Link label", current_page_path="/Projects/Projects.md")
    dialog.search.setText("New Page")
    qapp.processEvents()
    assert dialog.should_create_new_page() is True

    dialog.search.setText("\u200bhttps://example.com/wiki/Page")
    qapp.processEvents()

    assert dialog.selected_colon_path() == "https://example.com/wiki/Page"
    assert dialog.should_create_new_page() is False
    assert dialog.list_widget.count() == 0
    dialog.close()


def test_selected_http_path_unwraps_markdown_autolink(qapp):
    dialog = InsertLinkDialog(selected_text="Link label")
    url = "https://acme.atlassian.net/wiki/spaces/OM/pages/1234567890/Page"
    dialog.search.setText(f"[{url}]({url})")
    qapp.processEvents()

    assert dialog.selected_colon_path() == url
    assert dialog.selected_link_name() == "Link label"
    assert dialog.should_create_new_page() is False
    assert dialog.list_widget.count() == 0
    dialog.close()


def test_selected_http_path_unwraps_wiki_storage_link(qapp):
    dialog = InsertLinkDialog(selected_text="Link label", current_page_path="/Projects/Projects.md")
    url = "https://acme.atlassian.net/wiki/spaces/OM/pages/1234567890/Page"
    dialog.search.setText(f"[{url}|]")
    qapp.processEvents()

    assert dialog.selected_colon_path() == url
    assert dialog.selected_link_name() == "Link label"
    assert dialog.should_create_new_page() is False
    assert dialog.list_widget.count() == 0
    dialog.close()


def test_link_name_manual_edit_stops_auto_populate(qapp):
    dialog = InsertLinkDialog()

    dialog.search.setText("PageA")
    qapp.processEvents()
    assert dialog.link_name.text() == "PageA"

    dialog.link_name.setText("Custom")
    qapp.processEvents()

    dialog.search.setText("PageB")
    qapp.processEvents()

    assert dialog.link_name.text() == "Custom"
    dialog.close()


def test_http_search_auto_populates_link_name_when_not_manually_edited(qapp):
    dialog = InsertLinkDialog()
    dialog.search.setText("https://example.com")
    qapp.processEvents()

    assert dialog.link_name.text() == "https://example.com"
    assert dialog.list_widget.count() == 0

    dialog.close()


def test_filter_can_be_removed(qapp):
    filter_cleared = {"called": False}

    def clear_filter() -> None:
        filter_cleared["called"] = True

    dialog = InsertLinkDialog(
        filter_prefix="/PageA",
        filter_label=":PageA",
        clear_filter_cb=clear_filter,
    )

    assert dialog.filter_banner is not None
    assert ":PageA" in dialog.filter_banner.text()

    dialog._on_remove_filter("remove")

    assert filter_cleared["called"] is True
    assert dialog.filter_banner is not None
    assert not dialog.filter_banner.isVisible()

    dialog.close()


def test_return_key_accepts_dialog_when_text_exists(qapp):
    from PySide6.QtTest import QTest

    dialog = InsertLinkDialog()
    dialog.show()
    dialog.search.setText(":PageA")

    QTest.keyClick(dialog.search, Qt.Key_Return)
    qapp.processEvents()

    assert dialog.result() == dialog.Accepted
    dialog.close()


def test_create_option_is_shown_for_nonexistent_target(qapp, monkeypatch):
    monkeypatch.setattr("sp.app.ui.insert_link_dialog.config.search_pages", lambda *_: [])
    dialog = InsertLinkDialog(current_page_path="/Projects/Projects.md")
    dialog.show()
    dialog.search.setText("Plan 2026")
    qapp.processEvents()

    first = dialog.list_widget.item(0)
    assert first is not None
    payload = first.data(Qt.UserRole)
    assert isinstance(payload, dict)
    assert payload.get("create") is True
    assert payload.get("target") == ":Projects:Plan_2026"
    assert "Create new page 'Plan 2026' at 'Projects'" in first.text()

    dialog.list_widget.setCurrentRow(0)
    assert dialog._activate_current() is True
    assert dialog.should_create_new_page() is True
    assert dialog.selected_colon_path() == ":Projects:Plan_2026"
    dialog.close()


def test_create_option_is_still_shown_when_leaf_name_exists_elsewhere(qapp, monkeypatch):
    monkeypatch.setattr(
        "sp.app.ui.insert_link_dialog.config.search_pages",
        lambda *_: [{"path": "/Work/Plan_2026/Plan_2026.md", "title": "Plan 2026"}],
    )
    dialog = InsertLinkDialog(current_page_path="/Projects/Projects.md")
    dialog.show()
    dialog.search.setText("Plan 2026")
    qapp.processEvents()

    assert dialog.list_widget.count() >= 1
    payload = dialog.list_widget.item(0).data(Qt.UserRole)
    assert isinstance(payload, dict)
    assert payload.get("create") is True
    assert payload.get("target") == ":Projects:Plan_2026"
    assert dialog.should_create_new_page() is True
    dialog.close()


def test_create_option_not_shown_when_target_exists_under_current_parent(qapp, monkeypatch):
    monkeypatch.setattr(
        "sp.app.ui.insert_link_dialog.config.search_pages",
        lambda *_: [{"path": "/Projects/Plan_2026/Plan_2026.md", "title": "Plan 2026"}],
    )
    dialog = InsertLinkDialog(current_page_path="/Projects/Projects.md")
    dialog.show()
    dialog.search.setText("Plan 2026")
    qapp.processEvents()

    assert dialog.list_widget.count() == 1
    payload = dialog.list_widget.item(0).data(Qt.UserRole)
    assert not isinstance(payload, dict)
    assert dialog.should_create_new_page() is False
    dialog.close()


def test_anchor_does_not_trigger_create_when_base_page_exists(qapp, monkeypatch):
    monkeypatch.setattr(
        "sp.app.ui.insert_link_dialog.config.search_pages",
        lambda *_: [{"path": "/Journal/2026/02/17/17/17.md", "title": "Tuesday, February 17 2026"}],
    )
    dialog = InsertLinkDialog(current_page_path="/Projects/Projects.md")
    dialog.show()
    dialog.search.setText(":Journal:2026:02:17:17#cush-sap")
    qapp.processEvents()

    assert dialog.list_widget.count() >= 1
    first_payload = dialog.list_widget.item(0).data(Qt.UserRole)
    assert not isinstance(first_payload, dict)
    dialog.close()


def test_anchor_is_preserved_when_accepting_existing_page(qapp, monkeypatch):
    monkeypatch.setattr(
        "sp.app.ui.insert_link_dialog.config.search_pages",
        lambda *_: [{"path": "/Journal/2026/02/17/17/17.md", "title": "Tuesday, February 17 2026"}],
    )
    dialog = InsertLinkDialog(current_page_path="/Projects/Projects.md")
    dialog.show()
    dialog.search.setText(":Journal:2026:02:17:17#cush-sap")
    qapp.processEvents()

    dialog.list_widget.setCurrentRow(0)
    assert dialog._activate_current() is True
    assert dialog.should_create_new_page() is False
    assert dialog.selected_colon_path() == ":Journal:2026:02:17:17#cush-sap"
    dialog.close()


def test_anchor_is_preserved_in_auto_label_for_existing_page(qapp, monkeypatch):
    monkeypatch.setattr(
        "sp.app.ui.insert_link_dialog.config.search_pages",
        lambda *_: [{"path": "/Journal/2026/06/23/23/23.md", "title": "Tuesday, June 23 2026"}],
    )
    dialog = InsertLinkDialog(current_page_path="/Projects/Projects.md")
    dialog.show()
    dialog.search.setText(":Journal:2026:06:23#dk-questions")
    qapp.processEvents()

    dialog.list_widget.setCurrentRow(0)

    assert dialog.selected_colon_path() == ":Journal:2026:06:23#dk-questions"
    assert dialog.selected_link_name() == ":Journal:2026:06:23#dk-questions"
    dialog.close()


def test_editing_auto_short_label_keeps_label_auto_when_target_changes_to_anchor(qapp, monkeypatch):
    monkeypatch.setattr("sp.app.ui.insert_link_dialog.config.load_prefer_short_links", lambda: True)
    monkeypatch.setattr(
        "sp.app.ui.insert_link_dialog.config.search_pages",
        lambda *_: [{"path": "/Journal/2026/06/23/23/23.md", "title": "Tuesday, June 23 2026"}],
    )
    dialog = InsertLinkDialog(
        current_page_path="/Projects/Projects.md",
        editing=True,
        initial_link_target=":Journal:2026:06:23",
        initial_link_label="23",
    )
    dialog.show()
    dialog.search.setText(":Journal:2026:06:23#dk-questions")
    qapp.processEvents()

    assert dialog.selected_colon_path() == ":Journal:2026:06:23#dk-questions"
    assert dialog.selected_link_name() == ":Journal:2026:06:23#dk-questions"
    dialog.close()


@pytest.mark.parametrize("editing", [False, True])
def test_choosing_result_fills_target_and_preserves_custom_label(qapp, monkeypatch, editing):
    from PySide6.QtTest import QTest

    monkeypatch.setattr("sp.app.ui.insert_link_dialog.config.search_pages",
                        lambda *_: [{"path": "/Projects/LongPage/LongPage.md", "title": "Long page"}])
    dialog = InsertLinkDialog(editing=editing, selected_text="My custom label")
    try:
        dialog.show()
        dialog.search.setText("Long#tasks")
        qapp.processEvents()
        item = next(dialog.list_widget.item(i) for i in range(dialog.list_widget.count())
                    if isinstance(dialog.list_widget.item(i).data(Qt.UserRole), str))
        QTest.mouseClick(dialog.list_widget.viewport(), Qt.LeftButton,
                         pos=dialog.list_widget.visualItemRect(item).center())
        assert dialog.search.text() == ":Projects:LongPage#tasks"
        assert dialog.link_name.text() == "My custom label"
        assert dialog.selected_colon_path() == ":Projects:LongPage#tasks"
    finally:
        dialog.close()


def test_edit_link_result_fills_target_and_preserves_custom_label(qapp, monkeypatch):
    from PySide6.QtTest import QTest
    from sp.app.ui.edit_link_dialog import EditLinkDialog

    monkeypatch.setattr("sp.app.ui.edit_link_dialog.config.search_pages",
                        lambda *_: [{"path": "/Projects/LongPage/LongPage.md", "title": "Long page"}])
    dialog = EditLinkDialog(link_to=":Old#tasks", link_text="My custom label")
    try:
        dialog.show()
        qapp.processEvents()
        item = dialog.list_widget.item(0)
        QTest.mouseClick(dialog.list_widget.viewport(), Qt.LeftButton,
                         pos=dialog.list_widget.visualItemRect(item).center())
        assert dialog.search_edit.text() == "Projects:LongPage#tasks"
        assert dialog.text_edit.text() == "My custom label"
    finally:
        dialog.close()


def test_insert_link_keyboard_choice_updates_target_without_replacing_query_during_refresh(qapp, monkeypatch):
    from PySide6.QtTest import QTest

    monkeypatch.setattr("sp.app.ui.insert_link_dialog.config.search_pages",
                        lambda *_: [{"path": "/Projects/LongPage/LongPage.md", "title": "Long page"}])
    dialog = InsertLinkDialog(selected_text="My label")
    try:
        dialog.show()
        dialog.search.setText("Long#tasks")
        qapp.processEvents()
        assert dialog.search.text() == "Long#tasks"
        dialog.search.setFocus()
        QTest.keyClick(dialog.search, Qt.Key_Down)
        assert dialog.search.text() == ":Projects:LongPage#tasks"
        assert dialog.link_name.text() == "My label"
    finally:
        dialog.close()
