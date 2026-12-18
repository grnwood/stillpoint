from __future__ import annotations

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest

from sp.app.ui.main_window import QuickVaultPicker


@pytest.mark.parametrize("reading", [False, True])
def test_context_menu_vault_index_opens_picker_below_location(main_window, qapp, reading):
    main_window._open_file("/PageA/PageA.md")
    main_window._set_reading_view_enabled(reading)
    surface = main_window.reading_view.browser if reading else main_window.editor
    menu = surface.createStandardContextMenu()
    actions = menu.actions()
    location = next(action for action in actions if action.text() == "Where am I?")
    index_action = actions[actions.index(location) + 1]
    assert index_action.text() == "Vault Index"
    # Shared menu builders must not add a second copy of either action.
    from sp.app.ui.page_location_dialog import add_where_am_i_action
    add_where_am_i_action(menu, main_window.editor)
    assert len([action for action in menu.actions() if action.text() == "Vault Index"]) == 1
    index_action.trigger()
    qapp.processEvents()
    picker = main_window._quick_vault_picker
    assert picker is not None and picker.isVisible()
    assert picker.tree.currentIndex().data(Qt.UserRole + 2) == "/PageA/PageA.md"
    assert main_window._reading_view_enabled == reading
    picker.hide()
    menu.deleteLater()


def test_reading_v_picker_navigates_native_keys_and_returns_to_reader(main_window, qapp):
    from PySide6.QtGui import QKeySequence, QShortcut

    main_window._open_file("/PageB/PageB.md")
    main_window._set_reading_view_enabled(True)
    main_window.reading_view.set_vi_enabled(True)
    main_window.reading_view.focus_reader()
    QTest.keyClick(main_window.reading_view.browser, Qt.Key_V)
    qapp.processEvents()
    picker = main_window._quick_vault_picker
    assert picker is not None and picker.isVisible()
    assert picker.tree.hasFocus()

    # Navigation must reach the tree ahead of shortcut/menu processing.
    intercepted = []
    shortcut = QShortcut(QKeySequence("J"), picker.tree)
    shortcut.setContext(Qt.WidgetWithChildrenShortcut)
    shortcut.activated.connect(lambda: intercepted.append(True))
    QTest.keyClick(picker.windowHandle(), Qt.Key_J)
    assert picker.tree.currentIndex().data(Qt.UserRole + 2) == "/PageC/PageC.md"
    assert intercepted == []
    QTest.keyClick(picker.windowHandle(), Qt.Key_K)
    assert picker.tree.currentIndex().data(Qt.UserRole + 2) == "/PageB/PageB.md"
    QTest.keyClick(picker.windowHandle(), Qt.Key_J)
    QTest.keyClick(picker.windowHandle(), Qt.Key_Return)
    QTest.qWait(100)
    assert main_window.current_path == "/PageC/PageC.md"
    assert main_window._reading_view_enabled
    assert main_window.reading_view.browser.hasFocus()
    assert main_window.reading_view.last_markdown == main_window.editor.to_markdown()

    QTest.keyClick(main_window.reading_view.browser, Qt.Key_V)
    qapp.processEvents()
    picker = main_window._quick_vault_picker
    assert picker.isVisible()
    QTest.keyClick(picker.windowHandle(), Qt.Key_Escape)
    qapp.processEvents()
    assert not picker.isVisible()
    assert main_window.current_path == "/PageC/PageC.md"
    assert main_window.reading_view.browser.hasFocus()


def test_reading_v_picker_requires_vi_mode(main_window, qapp):
    main_window._open_file("/PageA/PageA.md")
    main_window._set_reading_view_enabled(True)
    main_window.reading_view.set_vi_enabled(False)
    QTest.keyClick(main_window.reading_view.browser, Qt.Key_V)
    qapp.processEvents()
    assert main_window._quick_vault_picker is None


def test_quick_vault_picker_highlights_current_page(main_window, qapp) -> None:
    main_window._open_file("/PageA/Child1/Child1.md")
    qapp.processEvents()

    main_window._show_quick_vault_picker()
    qapp.processEvents()

    picker = main_window._quick_vault_picker
    assert picker is not None
    current = picker.tree.currentIndex()
    assert current.isValid()
    assert current.data(Qt.UserRole + 2) == "/PageA/Child1/Child1.md"


def test_quick_vault_picker_highlights_current_page_in_filtered_mode(main_window, qapp) -> None:
    main_window._nav_filter_path = "/PageA"
    main_window._populate_vault_tree()
    main_window._open_file("/PageA/Child1/Child1.md")
    qapp.processEvents()

    main_window._show_quick_vault_picker()
    qapp.processEvents()

    picker = main_window._quick_vault_picker
    assert picker is not None
    current = picker.tree.currentIndex()
    assert current.isValid()
    assert current.data(Qt.UserRole + 2) == "/PageA/Child1/Child1.md"


def test_quick_vault_picker_centers_current_page_on_open(main_window, qapp, monkeypatch) -> None:
    tree_state = [
        {
            "name": f"Page{index:02d}",
            "path": f"/Page{index:02d}",
            "open_path": f"/Page{index:02d}/Page{index:02d}.md",
            "children": [],
        }
        # Leave enough rows below the target to center it with macOS's taller
        # popup too; Qt cannot center a row past the scroll bar's maximum.
        for index in range(1, 41)
    ]

    original_get = main_window.http.get

    def fake_get(path, params=None):
        if path == "/api/vault/tree":
            from tests.conftest import _TestHttpResponse

            return _TestHttpResponse(
                payload={"tree": [{"path": "/", "children": [dict(child) for child in tree_state]}], "version": 1},
                url=f"http://localhost{path}",
            )
        if path == "/api/vault/tree/expand-path":
            from tests.conftest import _TestHttpResponse

            return _TestHttpResponse(
                payload={"segments": {"/": [dict(child) for child in tree_state]}},
                url=f"http://localhost{path}",
            )
        return original_get(path, params=params)

    monkeypatch.setattr(main_window.http, "get", fake_get)
    main_window.current_path = "/Page20/Page20.md"

    main_window._show_quick_vault_picker()
    qapp.processEvents()
    qapp.processEvents()

    picker = main_window._quick_vault_picker
    assert picker is not None
    current = picker.tree.currentIndex()
    assert current.isValid()
    rect = picker.tree.visualRect(current)
    viewport_center_y = picker.tree.viewport().rect().center().y()
    assert abs(rect.center().y() - viewport_center_y) <= max(24, rect.height())


def test_quick_vault_picker_shows_pretty_labels_for_underscored_pages(main_window, qapp, monkeypatch) -> None:
    tree_state = [
        {
            "name": "Roles_And_Stuff",
            "path": "/Roles_And_Stuff",
            "open_path": "/Roles_And_Stuff/Roles_And_Stuff.md",
            "children": [],
        }
    ]

    original_get = main_window.http.get

    def fake_get(path, params=None):
        if path == "/api/vault/tree":
            from tests.conftest import _TestHttpResponse

            return _TestHttpResponse(
                payload={"tree": [{"path": "/", "children": [dict(child) for child in tree_state]}], "version": 1},
                url=f"http://localhost{path}",
            )
        return original_get(path, params=params)

    monkeypatch.setattr(main_window.http, "get", fake_get)

    main_window._show_quick_vault_picker()
    qapp.processEvents()

    picker = main_window._quick_vault_picker
    assert picker is not None
    index = picker.tree.model().index(0, 0)
    assert index.isValid()
    assert index.data(Qt.DisplayRole) == "Roles And Stuff"


def test_quick_vault_picker_activation_uses_normal_open_path(main_window, monkeypatch, qapp) -> None:
    main_window._open_file("/PageA/PageA.md")
    qapp.processEvents()
    main_window.editor.insertPlainText("\nDirty change")
    qapp.processEvents()

    saved: list[tuple[bool, str]] = []

    def fake_save_current_file(auto: bool = False, reason: str = "", **kwargs) -> None:
        saved.append((auto, reason))
        main_window._last_saved_content = main_window.editor.to_markdown()
        main_window.editor.document().setModified(False)
        main_window._dirty_flag = False

    monkeypatch.setattr(main_window, "_save_current_file", fake_save_current_file)

    main_window._activate_quick_vault_picker_target("/PageB/PageB.md")
    qapp.processEvents()

    assert saved == [(True, "page switch")]
    assert main_window.current_path == "/PageB/PageB.md"
    assert main_window.page_history[-1] == "/PageB/PageB.md"


def test_quick_vault_picker_navigation_includes_expanded_children(main_window, qapp) -> None:
    main_window._show_quick_vault_picker()
    qapp.processEvents()

    picker = main_window._quick_vault_picker
    assert picker is not None

    root_index = picker.tree.currentIndex()
    if not root_index.isValid():
        root_index = picker.tree.model().index(0, 0)
        picker.tree.setCurrentIndex(root_index)

    picker._move_right()
    qapp.processEvents()
    picker._move_selection(1)
    qapp.processEvents()

    current = picker.tree.currentIndex()
    assert current.isValid()
    assert current.data(Qt.UserRole + 2) == "/PageA/Child1/Child1.md"


def test_quick_vault_picker_parent_page_is_openable(main_window, qapp) -> None:
    main_window._show_quick_vault_picker()
    qapp.processEvents()

    picker = main_window._quick_vault_picker
    assert picker is not None

    index = picker.tree.model().index(0, 0)
    assert index.isValid()
    assert bool(index.data(Qt.UserRole + 1)) is True
    assert index.data(Qt.UserRole + 2) == "/PageA/PageA.md"

    picker._activate_index(index)
    qapp.processEvents()

    assert main_window.current_path == "/PageA/PageA.md"


def test_quick_vault_picker_backslash_collapses_all(main_window, qapp) -> None:
    main_window._show_quick_vault_picker()
    qapp.processEvents()

    picker = main_window._quick_vault_picker
    assert picker is not None

    index = picker.tree.model().index(0, 0)
    picker.tree.setCurrentIndex(index)
    picker._move_right()
    qapp.processEvents()
    picker._move_selection(1)
    qapp.processEvents()

    assert picker.tree.isExpanded(index)

    picker._collapse_all()
    qapp.processEvents()

    assert not picker.tree.isExpanded(index)
    assert picker.tree.currentIndex() == index


def test_quick_vault_picker_ignores_reopen_while_visible(main_window, qapp, monkeypatch) -> None:
    main_window.editor.set_vi_mode_enabled(True)
    main_window.editor.setFocus(Qt.OtherFocusReason)
    qapp.processEvents()

    QTest.keyClick(main_window.editor, Qt.Key_V)
    qapp.processEvents()

    picker = main_window._quick_vault_picker
    assert picker is not None
    assert picker.isVisible()

    reopen_attempts: list[tuple[object, bool]] = []

    def fail_if_reopened(global_pos=None, prefer_above: bool = False) -> None:
        reopen_attempts.append((global_pos, prefer_above))

    monkeypatch.setattr(picker, "open_at", fail_if_reopened)

    main_window._show_quick_vault_picker()
    qapp.processEvents()

    assert reopen_attempts == []


def test_quick_vault_picker_recreates_hidden_popup_after_vi_insert_cycle(main_window, qapp) -> None:
    main_window.editor.set_vi_mode_enabled(True)
    main_window.editor.setFocus(Qt.OtherFocusReason)
    qapp.processEvents()

    QTest.keyClick(main_window.editor, Qt.Key_V)
    qapp.processEvents()

    first_picker = main_window._quick_vault_picker
    assert first_picker is not None
    assert first_picker.isVisible()

    first_picker.hide()
    qapp.processEvents()

    QTest.keyClick(main_window.editor, Qt.Key_I)
    qapp.processEvents()
    QTest.keyClick(main_window.editor, Qt.Key_Escape)
    qapp.processEvents()

    QTest.keyClick(main_window.editor, Qt.Key_V)
    qapp.processEvents()

    second_picker = main_window._quick_vault_picker
    assert second_picker is not None
    assert second_picker is not first_picker
    assert second_picker.isVisible()


def test_quick_vault_picker_recomputes_index_after_tree_reset(main_window, qapp, monkeypatch) -> None:
    main_window._open_file("/PageA/Child1/Child1.md")
    qapp.processEvents()

    picker = QuickVaultPicker(main_window, main_window)

    original_expand = picker._expand_ancestors

    def reset_tree_during_expand(index) -> None:
        original_expand(index)
        main_window._populate_vault_tree()

    monkeypatch.setattr(picker, "_expand_ancestors", reset_tree_during_expand)

    original_set_current_index = picker.tree.setCurrentIndex
    selected_validity: list[bool] = []

    def record_selected_index(index) -> None:
        selected_validity.append(index.isValid())
        original_set_current_index(index)

    monkeypatch.setattr(picker.tree, "setCurrentIndex", record_selected_index)

    picker.open_at()
    qapp.processEvents()

    assert selected_validity
    assert all(selected_validity)
    assert picker.tree.currentIndex().isValid()
    picker.close()


def test_quick_vault_picker_uses_snapshot_model(main_window, qapp) -> None:
    main_window._show_quick_vault_picker()
    qapp.processEvents()

    picker = main_window._quick_vault_picker
    assert picker is not None
    assert picker.tree.model() is not main_window.tree_model


def test_quick_vault_picker_scopes_to_journal_when_hidden(main_window, qapp, monkeypatch) -> None:
    main_window._journal_calendar_enabled = False
    journal_tree = [
        {
            "path": "/",
            "children": [
                {
                    "name": "Journal",
                    "path": "/Journal",
                    "open_path": "/Journal/Journal.md",
                    "children": [
                        {
                            "name": "2026",
                            "path": "/Journal/2026",
                            "children": [
                                {
                                    "name": "04",
                                    "path": "/Journal/2026/04",
                                    "children": [
                                        {
                                            "name": "29",
                                            "path": "/Journal/2026/04/29",
                                            "open_path": "/Journal/2026/04/29/29.md",
                                            "children": [],
                                        }
                                    ],
                                }
                            ],
                        }
                    ],
                }
            ],
        }
    ]

    original_get = main_window.http.get

    def fake_get(path, params=None):
        if path == "/api/vault/tree":
            include_journal = str((params or {}).get("include_journal") or "").lower() == "true"
            tree_path = (params or {}).get("path")
            if include_journal and tree_path == "/Journal":
                from tests.conftest import _TestHttpResponse

                return _TestHttpResponse(payload={"tree": journal_tree, "version": 1}, url=f"http://localhost{path}")
        return original_get(path, params=params)

    monkeypatch.setattr(main_window.http, "get", fake_get)
    main_window._show_journal_in_nav = False
    main_window.current_path = "/Journal/2026/04/29/29.md"

    main_window._show_quick_vault_picker()
    qapp.processEvents()

    picker = main_window._quick_vault_picker
    assert picker is not None
    assert picker._root_path == "/Journal"
    assert picker._label.text() == "Journal index"
    current = picker.tree.currentIndex()
    assert current.isValid()
    assert current.data(Qt.UserRole + 2) == "/Journal/2026/04/29/29.md"
