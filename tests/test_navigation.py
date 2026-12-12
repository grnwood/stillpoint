"""Tests for page navigation (history and hierarchy)."""
from pathlib import Path
from types import SimpleNamespace

import httpx
import hashlib
import json
import pytest
from PySide6.QtWidgets import QApplication, QLineEdit, QListWidget, QMessageBox, QSizePolicy, QToolBar
from PySide6.QtCore import Qt, QTimer, QEvent, QModelIndex
from PySide6.QtGui import QDesktopServices, QKeyEvent, QTextCursor
from PySide6.QtGui import QStandardItem
from PySide6.QtGui import QShortcut, QKeySequence
from PySide6.QtTest import QTest
from sp.app.ui.main_window import MainWindow, OPEN_ROLE, PATH_ROLE


def test_view_full_screen_action_restores_maximized_window(main_window):
    view_menu = next(menu for menu in main_window._menu_roots if menu is not None and menu.title() == "&View")
    full_screen = next(action for action in view_menu.actions() if action.text() == "Full Screen")
    main_window.showMaximized()
    QApplication.processEvents()
    panels = [main_window.left_tab_widget, main_window.right_panel, main_window.toolbar]
    visibility = [panel.isVisible() for panel in panels]

    full_screen.trigger()
    QApplication.processEvents()
    assert main_window.isFullScreen()
    assert full_screen.isChecked()
    assert [panel.isVisible() for panel in panels] == visibility

    full_screen.trigger()
    QApplication.processEvents()
    assert not main_window.isFullScreen()
    assert main_window.isMaximized()
    assert not full_screen.isChecked()


def test_vault_restore_applies_last_full_screen_choice(main_window, monkeypatch, tmp_path):
    from sp.app import config

    token = config.push_active_vault_context(str(tmp_path))
    try:
        with monkeypatch.context() as patch:
            patch.setattr(config, "has_active_vault", lambda: True)
            main_window.showNormal()
            for requested in (True, False):
                main_window._action_full_screen.trigger()
                assert main_window.isFullScreen() is requested
                assert config.load_window_full_screen() is requested

                # Simulate loading the vault with the opposite native window state.
                main_window._vault_switch_in_progress = True
                try:
                    main_window._toggle_full_screen()
                    config.save_window_geometry(bytes(main_window.saveGeometry().toBase64()).decode("ascii"))
                    main_window._restore_geometry()
                    assert main_window.isFullScreen() is requested
                    assert main_window._action_full_screen.isChecked() is requested
                finally:
                    main_window._vault_switch_in_progress = False
    finally:
        config.reset_active_vault_context(token)


def test_shift_f_toggles_full_screen_only_in_vi_navigation(main_window, monkeypatch):
    monkeypatch.setattr(main_window, "_save_current_file", lambda *args, **kwargs: None)
    main_window.showNormal()
    main_window._open_file("/PageA/PageA.md")
    editor = main_window.editor
    editor.setPlainText("Sample text")
    editor.set_vi_mode_enabled(True)
    editor.setFocus()
    QApplication.processEvents()
    original = editor.toPlainText()
    position = editor.textCursor().position()

    QTest.keyClick(editor, Qt.Key_F, Qt.ShiftModifier)
    QApplication.processEvents()
    assert main_window.isFullScreen()
    QTest.keyClick(editor, Qt.Key_F, Qt.ShiftModifier)
    QApplication.processEvents()
    assert not main_window.isFullScreen()
    assert editor.hasFocus()
    assert editor.textCursor().position() == position
    assert editor.toPlainText() == original

    editor._enter_vi_insert_mode()
    QApplication.sendEvent(editor, QKeyEvent(QEvent.KeyPress, Qt.Key_F, Qt.ShiftModifier, "F"))
    assert not main_window.isFullScreen()
    assert editor.toPlainText().count("F") == original.count("F") + 1

    editor.set_vi_mode_enabled(False)
    QApplication.sendEvent(editor, QKeyEvent(QEvent.KeyPress, Qt.Key_F, Qt.ShiftModifier, "F"))
    assert not main_window.isFullScreen()
    assert editor.toPlainText().count("F") == original.count("F") + 2


def test_shift_f_toggles_full_screen_in_markdown_reading_view(main_window):
    main_window.showNormal()
    main_window._open_file("/PageA/PageA.md")
    main_window.editor.set_vi_mode_enabled(False)
    main_window._set_reading_view_enabled(True)
    reader = main_window.reading_view.browser
    QApplication.processEvents()
    assert reader.hasFocus()

    for full_screen in (True, False):
        QTest.keyClick(reader, Qt.Key_F, Qt.ShiftModifier)
        QApplication.processEvents()
        assert main_window.isFullScreen() is full_screen
        assert main_window._reading_view_enabled
        assert reader.hasFocus()


def test_vi_question_opens_keyboard_help_and_slash_opens_find(main_window, monkeypatch):
    from sp.app.ui.keyboard_shortcuts_dialog import KeyboardShortcutsDialog

    monkeypatch.setattr(main_window, "_save_current_file", lambda *args, **kwargs: None)
    main_window._open_file("/PageA/PageA.md")
    editor = main_window.editor
    editor.setPlainText("Sample text")
    editor.set_vi_mode_enabled(True)
    editor.setFocus()
    QApplication.processEvents()

    QTest.keyClick(editor, Qt.Key_Question, Qt.ShiftModifier)
    dialog = main_window.findChild(KeyboardShortcutsDialog)
    assert dialog is not None and dialog.isVisible()
    assert not main_window.find_bar.isVisible()
    QTest.keyClick(dialog, Qt.Key_Escape)
    assert not dialog.isVisible()
    main_window.activateWindow()
    editor.setFocus()
    QApplication.processEvents()

    QTest.keyClick(editor, Qt.Key_Slash)
    QApplication.processEvents()
    assert main_window.find_bar.isVisible()
    assert main_window.find_bar.query_edit.hasFocus()
    QTest.keyClick(main_window.find_bar.query_edit, Qt.Key_Escape)

    editor._enter_vi_insert_mode()
    QApplication.sendEvent(editor, QKeyEvent(QEvent.KeyPress, Qt.Key_Question, Qt.ShiftModifier, "?"))
    assert editor.toPlainText().count("?") == 1
    assert not any(child.isVisible() for child in main_window.findChildren(KeyboardShortcutsDialog))


def test_editor_escape_keeps_hidden_vault_and_editor_focus(main_window):
    main_window.editor.set_vi_mode_enabled(False)
    main_window._open_file("/PageA/PageA.md")
    main_window.left_tab_widget.setCurrentWidget(main_window.search_tab)
    main_window._set_left_panel_collapsed(True)
    cursor = main_window.editor.textCursor()
    cursor.setPosition(1)
    main_window.editor.setTextCursor(cursor)
    main_window.editor.setFocus()

    QTest.keyClick(main_window.editor, Qt.Key_Escape)
    QApplication.processEvents()

    assert not main_window._is_left_panel_expanded()
    assert main_window.left_tab_widget.currentWidget() is main_window.search_tab
    assert main_window.editor.hasFocus()


def test_vi_escape_exits_insert_without_revealing_vault(main_window):
    main_window._open_file("/PageA/PageA.md")
    main_window.editor.set_vi_mode_enabled(True)
    main_window.editor._enter_vi_insert_mode()
    main_window.left_tab_widget.setCurrentWidget(main_window.search_tab)
    main_window._set_left_panel_collapsed(True)
    cursor = main_window.editor.textCursor()
    cursor.setPosition(1)
    main_window.editor.setTextCursor(cursor)
    main_window.editor.setFocus()

    QTest.keyClick(main_window.editor, Qt.Key_Escape)
    QApplication.processEvents()

    assert not main_window.editor._vi_insert_mode
    assert main_window.editor.textCursor().position() == 1
    assert main_window.editor.hasFocus()
    assert not main_window._is_left_panel_expanded()

    QTest.keyClick(main_window.editor, Qt.Key_Escape)
    QApplication.processEvents()

    assert not main_window._is_left_panel_expanded()
    assert main_window.left_tab_widget.currentWidget() is main_window.search_tab
    assert main_window.editor.hasFocus()
    assert main_window.editor.textCursor().positionInBlock() == 0


def test_copy_link_status_survives_editor_hover_refresh(main_window):
    main_window._open_file("/PageA/PageA.md")
    main_window.statusBar().hide()

    main_window._copy_current_page_link()
    copied_message = main_window.statusBar().currentMessage()
    assert copied_message.startswith("Copied link: ")
    assert not main_window.statusBar().isHidden()

    # Cursor/link scans emit an empty hover immediately around keyboard actions
    # on some platforms; that must not replace the copy confirmation.
    main_window._on_link_hovered("")
    assert main_window.statusBar().currentMessage() == copied_message


def test_status_bar_surfaces_save_state_and_word_count(main_window):
    main_window._open_file("/PageA/PageA.md")

    assert main_window._save_status_label.text() == "Saved"

    main_window.editor.setPlainText("one two\nthree can't")
    main_window._update_main_word_count()
    assert main_window._cursor_status_label.text().startswith("4 words · Ln ")

    main_window._dirty_flag = True
    main_window._update_dirty_indicator()
    assert main_window._save_status_label.text() == "Unsaved changes"

    main_window._dirty_flag = False
    main_window._update_dirty_indicator()
    assert main_window._save_status_label.text() == "Saved"


def test_editor_footer_shows_heading_level_at_cursor(main_window):
    main_window._open_file("/PageA/PageA.md")
    main_window.editor.set_markdown("## Title\n\nBody text\n")
    main_window._update_main_word_count()
    assert "(Heading 2 - ##)" in main_window._cursor_status_label.text()
    cursor = main_window.editor.document().find("Body")
    main_window.editor.setTextCursor(cursor)
    main_window._update_main_cursor_status()
    assert "Heading" not in main_window._cursor_status_label.text()


def test_unedited_loaded_page_uses_editor_round_trip_as_clean_baseline(
    main_window, monkeypatch
):
    original_post = main_window.http.post

    class _ReadResponse:
        status_code = 200

        @staticmethod
        def raise_for_status():
            return None

        @staticmethod
        def json():
            # Deliberately omit the final newline that the editor adds while
            # rendering; this must not turn navigation into an implicit edit.
            return {"content": "# Untouched\n\nNo edits", "rev": 1, "mtime_ns": 1}

    def post(path, json=None, **kwargs):
        if path == "/api/file/read" and (json or {}).get("path") == "/PageA/PageA.md":
            return _ReadResponse()
        return original_post(path, json=json, **kwargs)

    monkeypatch.setattr(main_window.http, "post", post)
    main_window._open_file("/PageA/PageA.md")

    assert main_window._last_saved_content == main_window.editor.to_markdown()
    assert main_window._is_editor_dirty() is False


def test_macos_main_toolbar_is_compact_and_centers_icon_controls(qapp, monkeypatch):
    monkeypatch.setattr("sp.app.ui.main_window.platform.system", lambda: "Darwin")
    toolbar = QToolBar()
    host = SimpleNamespace(toolbar=toolbar)

    MainWindow._configure_main_toolbar_geometry(host)
    style = MainWindow._main_toolbar_stylesheet(host)

    assert toolbar.iconSize().width() == 18
    assert toolbar.iconSize().height() == 18
    assert toolbar.minimumHeight() == 34
    assert toolbar.maximumHeight() == 34
    assert host._toolbar_height == 28
    assert "min-width: 28px" in style
    assert "min-height: 28px" in style
    assert 'QToolButton[navFilterToggle="true"]' in style


class TestHistoryNavigation:
    """Test history navigation (Alt+Left/Right, Alt+H/L)."""

    def test_option_arrow_shortcuts_preempt_editor_cursor_navigation(self, main_window):
        shortcuts = main_window.findChildren(QShortcut)
        for sequence in ("Alt+Left", "Alt+Right"):
            matches = [shortcut for shortcut in shortcuts if shortcut.key() == QKeySequence(sequence)]
            assert matches
            assert all(shortcut.context() == Qt.WindowShortcut for shortcut in matches)
    
    def test_history_back_navigation(self, main_window):
        """Test navigating backward through page history."""
        # Open several pages
        main_window._open_file("/PageA/PageA.md")
        QApplication.processEvents()
        main_window._open_file("/PageB/PageB.md")
        QApplication.processEvents()
        main_window._open_file("/PageC/PageC.md")
        QApplication.processEvents()
        
        # Verify we're at PageC
        assert main_window.current_path == "/PageC/PageC.md"
        assert len(main_window.page_history) == 3
        assert main_window.history_index == 2
        
        # Navigate back to PageB
        main_window._navigate_history_back()
        QApplication.processEvents()
        assert main_window.current_path == "/PageB/PageB.md"
        assert main_window.history_index == 1
        
        # Navigate back to PageA
        main_window._navigate_history_back()
        QApplication.processEvents()
        assert main_window.current_path == "/PageA/PageA.md"
        assert main_window.history_index == 0
        
        # Can't go back further
        main_window._navigate_history_back()
        QApplication.processEvents()
        assert main_window.current_path == "/PageA/PageA.md"
        assert main_window.history_index == 0
    
    def test_history_forward_navigation(self, main_window):
        """Test navigating forward through page history."""
        # Open several pages
        main_window._open_file("/PageA/PageA.md")
        QApplication.processEvents()
        main_window._open_file("/PageB/PageB.md")
        QApplication.processEvents()
        main_window._open_file("/PageC/PageC.md")
        QApplication.processEvents()
        
        # Navigate back twice
        main_window._navigate_history_back()
        QApplication.processEvents()
        main_window._navigate_history_back()
        QApplication.processEvents()
        assert main_window.current_path == "/PageA/PageA.md"
        
        # Navigate forward to PageB
        main_window._navigate_history_forward()
        QApplication.processEvents()
        assert main_window.current_path == "/PageB/PageB.md"
        assert main_window.history_index == 1
        
        # Navigate forward to PageC
        main_window._navigate_history_forward()
        QApplication.processEvents()
        assert main_window.current_path == "/PageC/PageC.md"
        assert main_window.history_index == 2
        
        # Can't go forward further
        main_window._navigate_history_forward()
        QApplication.processEvents()
        assert main_window.current_path == "/PageC/PageC.md"
        assert main_window.history_index == 2
    
    def test_history_no_duplicates(self, main_window):
        """Test that opening same page twice doesn't create duplicate history."""
        main_window._open_file("/PageA/PageA.md")
        QApplication.processEvents()
        main_window._open_file("/PageB/PageB.md")
        QApplication.processEvents()
        # Open PageA again
        main_window._open_file("/PageA/PageA.md")
        QApplication.processEvents()
        
        # History should be: PageA, PageB, PageA
        assert len(main_window.page_history) == 3
        assert main_window.page_history == ["/PageA/PageA.md", "/PageB/PageB.md", "/PageA/PageA.md"]
    
    def test_history_truncates_forward_on_new_page(self, main_window):
        """Test that opening new page after going back truncates forward history."""
        # Open PageA, PageB, PageC
        main_window._open_file("/PageA/PageA.md")
        QApplication.processEvents()
        main_window._open_file("/PageB/PageB.md")
        QApplication.processEvents()
        main_window._open_file("/PageC/PageC.md")
        QApplication.processEvents()
        
        # Go back to PageB
        main_window._navigate_history_back()
        QApplication.processEvents()
        assert main_window.history_index == 1
        
        # Open PageA - should truncate PageC from history
        main_window._open_file("/PageA/PageA.md")
        QApplication.processEvents()
        
        assert len(main_window.page_history) == 3
        assert main_window.page_history[-1] == "/PageA/PageA.md"
        assert "/PageC/PageC.md" not in main_window.page_history[main_window.history_index:]
    
    def test_history_navigation_no_tree_pollution(self, main_window):
        """Test that history navigation doesn't add pages from tree selection changes."""
        # Open PageA and PageB
        main_window._open_file("/PageA/PageA.md")
        QApplication.processEvents()
        main_window._open_file("/PageB/PageB.md")
        QApplication.processEvents()
        
        initial_history_len = len(main_window.page_history)
        
        # Navigate back - should not add root or any other page to history
        main_window._navigate_history_back()
        QApplication.processEvents()
        
        # History length should not change
        assert len(main_window.page_history) == initial_history_len
        assert main_window.current_path == "/PageA/PageA.md"

    def test_ctrl_tab_cycles_recent_pages_forward(self, main_window, monkeypatch):
        # History cycling is now a real QShortcut (registered at construction time
        # so it can preempt Cocoa's default Ctrl+Tab key-view navigation on macOS),
        # so we verify the wiring by locating and activating the shortcut object
        # rather than simulating a raw KeyPress through eventFilter.
        from sp.app.ui.keyboard_shortcuts import history_cycle_sequences

        calls: list[tuple[str, bool]] = []
        monkeypatch.setattr(main_window, "_cycle_popup", lambda mode, reverse=False: calls.append((mode, reverse)))

        forward_seq, _ = history_cycle_sequences()
        shortcuts = main_window.findChildren(QShortcut)
        forward = next(s for s in shortcuts if s.key().toString() == QKeySequence(forward_seq).toString())
        forward.activated.emit()

        assert calls == [("history", False)]

    def test_ctrl_shift_tab_cycles_recent_pages_backward(self, main_window, monkeypatch):
        from sp.app.ui.keyboard_shortcuts import history_cycle_sequences

        calls: list[tuple[str, bool]] = []
        monkeypatch.setattr(main_window, "_cycle_popup", lambda mode, reverse=False: calls.append((mode, reverse)))

        _, backward_seq = history_cycle_sequences()
        shortcuts = main_window.findChildren(QShortcut)
        backward = next(s for s in shortcuts if s.key().toString() == QKeySequence(backward_seq).toString())
        backward.activated.emit()

        assert calls == [("history", True)]

    def test_recent_page_switch_forces_save_before_replacing_editor(self, main_window, monkeypatch):
        main_window._open_file("/PageA/PageA.md")
        QApplication.processEvents()
        main_window.editor.moveCursor(QTextCursor.End)
        main_window.editor.insertPlainText("Unsaved change")
        QApplication.processEvents()

        calls = []

        def fake_save(*args, **kwargs):
            calls.append(kwargs)
            main_window._last_saved_content = main_window.editor.to_markdown()
            main_window._dirty_flag = False
            main_window.editor.document().setModified(False)

        monkeypatch.setattr(main_window, "_save_current_file", fake_save)

        main_window._open_file("/PageB/PageB.md")
        assert calls == [
            {
                "auto": True,
                "reason": "page switch",
                "force": True,
                "allow_when_suspended": True,
            }
        ]
        assert main_window.current_path == "/PageB/PageB.md"

    def test_recent_page_switch_stays_put_when_save_fails(self, main_window, monkeypatch):
        main_window._open_file("/PageA/PageA.md")
        QApplication.processEvents()
        main_window.editor.moveCursor(QTextCursor.End)
        main_window.editor.insertPlainText("Unsaved change")
        QApplication.processEvents()
        monkeypatch.setattr(main_window, "_save_current_file", lambda *args, **kwargs: None)

        main_window._open_file("/PageB/PageB.md")
        assert main_window.current_path == "/PageA/PageA.md"
        assert "action was cancelled" in main_window.statusBar().currentMessage()

    def test_page_switch_surfaces_cloud_write_failure_reason(self, main_window, monkeypatch):
        main_window._open_file("/PageA/PageA.md")
        QApplication.processEvents()
        main_window.editor.moveCursor(QTextCursor.End)
        main_window.editor.insertPlainText("Unsaved change")
        QApplication.processEvents()
        original_post = main_window.http.post

        def post(path, *args, **kwargs):
            if path == "/api/file/write":
                return httpx.Response(
                    500,
                    json={"detail": {"message": "Cloud provider denied the write"}},
                    request=httpx.Request("POST", "http://stillpoint.test/api/file/write"),
                )
            return original_post(path, *args, **kwargs)

        monkeypatch.setattr(main_window.http, "post", post)

        main_window._open_file("/PageB/PageB.md")

        assert main_window.current_path == "/PageA/PageA.md"
        assert "Cloud provider denied the write" in main_window.statusBar().currentMessage()
        assert main_window._save_status_label.text() == "Save failed"

    def test_manual_save_reports_editor_path_mismatch(self, main_window):
        main_window._open_file("/PageA/PageA.md")
        QApplication.processEvents()
        main_window.editor.moveCursor(QTextCursor.End)
        main_window.editor.insertPlainText("Unsaved change")
        main_window.editor._current_path = "/PageB/PageB.md"

        main_window._save_current_file(auto=False, reason="manual save")

        assert "editor page does not match the active page" in main_window.statusBar().currentMessage()
        assert main_window._save_status_label.text() == "Save failed"

    def test_manual_save_reports_read_only_vault(self, main_window, monkeypatch):
        main_window._open_file("/PageA/PageA.md")
        QApplication.processEvents()
        main_window.editor.moveCursor(QTextCursor.End)
        main_window.editor.insertPlainText("Unsaved change")
        main_window._read_only = True
        alerts: list[str] = []
        monkeypatch.setattr(main_window, "_alert", alerts.append)

        main_window._save_current_file(auto=False, reason="manual save")

        assert alerts == ["Vault is read-only because another StillPoint window holds the lock.\nCannot save changes."]
        assert "read-only" in main_window.statusBar().currentMessage()
        assert main_window._save_status_label.text() == "Save failed"

    def test_dirty_buffer_checkpoint_is_written_and_cleared_after_save(self, main_window):
        main_window._init_editor_recovery_for_vault()
        main_window._open_file("/PageA/PageA.md")
        QApplication.processEvents()
        main_window.editor.moveCursor(QTextCursor.End)
        main_window.editor.insertPlainText("Recovered later")

        assert main_window._checkpoint_current_recovery_draft("test failure") is True
        recovery_path = main_window._editor_recovery_path
        assert recovery_path is not None and recovery_path.is_file()
        payload = json.loads(recovery_path.read_text(encoding="utf-8"))
        assert "Recovered later" in payload["drafts"]["/PageA/PageA.md"]["content"]

        original_post = main_window.http.post

        def post(path, json=None, headers=None):
            if path == "/api/file/write":
                content = str((json or {}).get("content") or "")
                return httpx.Response(
                    200,
                    json={
                        "ok": True,
                        "rev": 2,
                        "mtime_ns": 2,
                        "content_sha256": hashlib.sha256(content.encode("utf-8")).hexdigest(),
                    },
                    request=httpx.Request("POST", "http://stillpoint.test/api/file/write"),
                )
            return original_post(path, json=json)

        main_window.http.post = post
        main_window._save_current_file(auto=False, reason="manual save")

        payload = json.loads(recovery_path.read_text(encoding="utf-8"))
        assert "/PageA/PageA.md" not in payload["drafts"]

    def test_reopening_page_offers_and_restores_recovery_draft(self, main_window, monkeypatch):
        main_window._init_editor_recovery_for_vault()
        page_path = "/PageB/PageB.md"
        draft_text = "# PageB\n\nRecovered unsaved text\n"
        main_window._editor_recovery["drafts"] = {
            page_path: {
                "content": draft_text,
                "base_content_sha256": "old",
                "saved_at": "2026-11-02T20:00:00+00:00",
                "cursor_position": len(draft_text),
                "reason": "save failure",
            }
        }
        assert main_window._persist_editor_recovery() is True
        clicked: dict[int, object] = {}

        def exec_recover(box):
            clicked[id(box)] = next(button for button in box.buttons() if button.text() == "Recover Draft")
            return 0

        monkeypatch.setattr(QMessageBox, "exec", exec_recover)
        monkeypatch.setattr(QMessageBox, "clickedButton", lambda box: clicked.get(id(box)))

        main_window._open_file(page_path)

        assert main_window.editor.to_markdown() == draft_text
        assert main_window._is_editor_dirty()
        assert page_path in main_window._editor_recovery["drafts"]
        assert "Recovered unsaved edits" in main_window.statusBar().currentMessage()

    def test_edit_page_source_saves_before_opening_external_editor(self, main_window, monkeypatch):
        events = []
        monkeypatch.setattr(
            main_window,
            "_save_before_page_transition",
            lambda reason: events.append(("save", reason)) or True,
        )
        monkeypatch.setattr(
            QDesktopServices,
            "openUrl",
            lambda url: events.append(("open", url.toLocalFile())) or True,
        )
        monkeypatch.setattr(QMessageBox, "exec", lambda self: QMessageBox.Cancel)

        main_window._view_page_source("/PageA/PageA.md")

        assert events[0] == ("save", "edit page source")
        assert events[1][0] == "open"

    def test_recent_history_chicklets_keep_journal_pages_when_nav_hides_journal(self, main_window):
        main_window._show_journal_in_nav = False
        main_window.page_history = [
            "/Projects/Alpha/Alpha.md",
            "/Journal/2026/05/18/18.md",
        ]

        main_window._refresh_history_buttons()

        history_paths = [btn.property("history_path") for btn in main_window.history_buttons]
        assert "/Journal/2026/05/18/18.md" in history_paths
        assert any(btn.text() == "18-May-26" for btn in main_window.history_buttons)

    def test_journal_calendar_toggle_keeps_explicit_folder_choice(self, main_window, monkeypatch):
        from sp.app import config

        saved: list[bool] = []
        monkeypatch.setattr(config, "save_journal_calendar_enabled", lambda value: saved.append(bool(value)))
        monkeypatch.setattr(main_window, "_populate_vault_tree", lambda: None)
        main_window._action_toggle_journal.setEnabled(True)
        main_window.journal_tree_button.setEnabled(True)
        main_window._set_show_journal_in_nav(False)
        assert main_window.journal_tree_button.isChecked()
        assert not main_window._show_journal_in_nav

        command_labels = [label for label, _action in main_window._collect_menu_actions()]
        assert "Vault / Show Journal Calendar" in command_labels
        assert "Vault / Browse Journal Folders" not in command_labels

        main_window._action_toggle_journal.trigger()
        assert main_window._show_journal_in_nav is True
        assert not main_window.journal_navigator.folder_action.isChecked()
        assert not main_window.journal_tree_button.isChecked()
        assert main_window.journal_navigator.isHidden()
        main_window._sync_journal_navigator("/Journal/2026/12/05/05.md")
        assert not main_window.journal_navigator.toggle.isChecked()
        main_window._set_show_journal_in_nav(False)
        assert main_window._show_journal_in_nav is True

        main_window.journal_tree_button.click()
        assert main_window._show_journal_in_nav is False
        assert not main_window.journal_navigator.folder_action.isChecked()
        assert main_window._action_toggle_journal.isChecked()
        assert not main_window.journal_navigator.isHidden()
        assert saved[-2:] == [False, True]
        main_window.journal_navigator.folder_action.trigger()
        assert main_window._show_journal_in_nav
        assert main_window.journal_tree_button.isChecked()
        main_window.journal_tree_button.click()
        main_window.journal_tree_button.click()
        assert main_window._show_journal_in_nav
        main_window.journal_navigator.folder_action.trigger()
        assert not main_window._show_journal_in_nav
        path = "/Journal/2026/12/05/Meeting/Meeting.md"
        main_window._nav_filter_path = "/PageA"
        assert main_window._ensure_journal_visible_for_path(path)
        assert main_window._show_journal_in_nav
        assert main_window._pending_selection == path
        assert main_window._nav_filter_path is None
        assert main_window.journal_tree_button.isChecked()

    def test_recent_history_chicklets_prettify_underscored_page_names(self, main_window):
        main_window.page_history = ["/Roles_And_Stuff/Roles_And_Stuff.md"]

        main_window._refresh_history_buttons()

        assert [btn.text() for btn in main_window.history_buttons] == ["Roles And Stuff"]

    def test_recent_history_reuses_unchanged_chicklets(self, main_window):
        main_window.page_history = ["/PageA/PageA.md", "/PageB/PageB.md"]
        main_window._refresh_history_buttons()
        original = {
            str(btn.property("history_path")): btn
            for btn in main_window.history_buttons
        }

        main_window.page_history.append("/PageC/PageC.md")
        main_window._refresh_history_buttons()
        refreshed = {
            str(btn.property("history_path")): btn
            for btn in main_window.history_buttons
        }

        assert refreshed["/PageA/PageA.md"] is original["/PageA/PageA.md"]
        assert refreshed["/PageB/PageB.md"] is original["/PageB/PageB.md"]
        assert "/PageC/PageC.md" in refreshed

    def test_active_chicklet_update_only_restyles_old_and_new_paths(self, main_window, monkeypatch):
        main_window.page_history = [
            "/PageA/PageA.md",
            "/PageB/PageB.md",
            "/PageC/PageC.md",
        ]
        main_window._refresh_history_buttons()
        main_window.current_path = "/PageA/PageA.md"
        main_window._top_nav_active_path = main_window.current_path
        styled: list[str] = []
        monkeypatch.setattr(
            main_window,
            "_apply_history_button_style",
            lambda _btn, path: styled.append(path),
        )

        main_window.current_path = "/PageB/PageB.md"
        MainWindow._update_active_page_chicklets(main_window)

        assert set(styled) == {"/PageA/PageA.md", "/PageB/PageB.md"}
        assert "/PageC/PageC.md" not in styled

    def test_top_nav_chicklets_include_accent_hover_style(self, main_window):
        main_window._vault_accent_color = "#3B82F6"
        main_window.bookmarks = ["/PageA/PageA.md"]
        main_window.page_history = ["/PageB/PageB.md"]

        main_window._refresh_bookmark_buttons()
        main_window._refresh_history_buttons()

        bookmark_style = next(iter(main_window.bookmark_buttons.values())).styleSheet()
        history_style = main_window.history_buttons[0].styleSheet()

        assert "QPushButton:hover" in bookmark_style
        assert "#3B82F6" in bookmark_style
        assert "QPushButton:hover" in history_style
        assert "#3B82F6" in history_style

    def test_top_nav_chicklets_include_theme_normal_colors(self, main_window):
        main_window.bookmarks = ["/PageA/PageA.md"]
        main_window.page_history = ["/PageB/PageB.md"]

        main_window._refresh_bookmark_buttons()
        main_window._refresh_history_buttons()

        bookmark_style = next(iter(main_window.bookmark_buttons.values())).styleSheet()
        history_style = main_window.history_buttons[0].styleSheet()

        assert "background:" in bookmark_style
        assert "color:" in bookmark_style
        assert "border-color:" in bookmark_style
        assert next(iter(main_window.bookmark_buttons.values())).property("topNavChicklet") == "true"
        assert "background:" in history_style
        assert "color:" in history_style
        assert "border-color:" in history_style
        assert main_window.history_buttons[0].property("topNavChicklet") == "true"

        main_window._apply_top_nav_container_styles()
        assert "QWidget#historyBar" in main_window.history_bar.styleSheet()
        assert "border-top:" in main_window.history_bar.styleSheet()

    def test_top_nav_chicklet_border_adapts_when_light_global_border_meets_dark_vault_bg(self):
        border = MainWindow._top_nav_border_for_background("#e5e7eb", "#161c24")

        assert border != "#e5e7eb"

    def test_recent_history_uses_scroll_arrows_instead_of_button_shrinking(self, main_window):
        main_window.page_history = [f"/Page{idx}/Page{idx}.md" for idx in range(1, 10)]

        main_window.show()
        QApplication.processEvents()
        main_window._refresh_history_buttons()
        main_window.history_scroll_area.setFixedWidth(120)
        QApplication.processEvents()
        main_window._update_history_strip_width()
        main_window._sync_history_scroll_range()
        main_window._update_history_scroll_buttons()

        assert main_window.history_scroll_area.horizontalScrollBar().maximum() > 0
        assert main_window.history_scroll_left.isVisible()
        assert main_window.history_scroll_right.isVisible()
        assert all(btn.sizePolicy().horizontalPolicy() == QSizePolicy.Fixed for btn in main_window.history_buttons)

    def test_active_recent_history_chicklet_triggers_scroll_into_view(self, main_window, monkeypatch):
        main_window.page_history = [
            f"/LongRecentPage{idx}/LongRecentPage{idx}.md" for idx in range(1, 10)
        ]
        main_window.show()
        QApplication.processEvents()
        main_window._refresh_history_buttons()
        main_window.history_scroll_area.setFixedWidth(90)
        QApplication.processEvents()
        main_window._update_history_strip_width()
        main_window._sync_history_scroll_range()
        main_window._update_history_scroll_buttons()

        visible_calls: list[str] = []
        original_helper = main_window._ensure_history_button_visible

        def record_visible(btn):
            visible_calls.append(str(btn.property("history_path") or ""))
            original_helper(btn)

        monkeypatch.setattr(main_window, "_ensure_history_button_visible", record_visible)
        main_window.current_path = "/LongRecentPage9/LongRecentPage9.md"
        MainWindow._update_active_page_chicklets(main_window)
        QApplication.processEvents()

        assert "/LongRecentPage9/LongRecentPage9.md" in visible_calls

    def test_explicit_heading_picker_uses_persistent_popup(self, main_window, monkeypatch):
        calls: list[tuple[object, bool]] = []

        monkeypatch.setattr(
            main_window,
            "_show_heading_picker_popup",
            lambda global_pos, prefer_above=False: calls.append((global_pos, prefer_above)),
        )

        main_window._request_heading_picker_popup()

        assert len(calls) == 1

    def test_heading_picker_allows_plain_vi_keys_in_filter(self, main_window, qapp, monkeypatch):
        # Force the Windows/Linux vi-navigation chord so this test is deterministic
        # regardless of host OS (macOS uses Meta+J/K - see test_keyboard_shortcuts.py).
        monkeypatch.setattr("sp.app.ui.keyboard_shortcuts.platform.system", lambda: "Linux")
        main_window._toc_headings = [
            {"title": "Alpha", "line": 1, "level": 1, "position": 0},
            {"title": "Beta", "line": 2, "level": 1, "position": 10},
            {"title": "Gamma", "line": 3, "level": 1, "position": 20},
        ]

        main_window._show_heading_picker_popup(main_window.editor.mapToGlobal(main_window.editor.rect().center()))
        qapp.processEvents()

        popup = main_window._heading_picker
        assert popup is not None
        filter_edit = popup.findChild(QLineEdit)
        list_widget = popup.findChild(QListWidget)
        assert filter_edit is not None
        assert list_widget is not None

        QTest.keyClicks(filter_edit, "jklh")
        assert filter_edit.text() == "jklh"

        filter_edit.clear()
        qapp.processEvents()
        assert list_widget.currentRow() == 0

        QTest.keyClick(filter_edit, Qt.Key_Down)
        assert list_widget.currentRow() == 1
        assert filter_edit.hasFocus()
        QTest.keyClick(filter_edit, Qt.Key_Up)
        assert list_widget.currentRow() == 0
        assert filter_edit.hasFocus()

        QTest.keyClick(filter_edit, Qt.Key_J, Qt.ControlModifier | Qt.ShiftModifier)
        assert list_widget.currentRow() == 1

        QTest.keyClick(filter_edit, Qt.Key_K, Qt.ControlModifier | Qt.ShiftModifier)
        assert list_widget.currentRow() == 0

        popup.close()

    def test_context_menu_parent_path_uses_filtered_root_for_whitespace(self, main_window):
        main_window._nav_filter_path = "/PageA"
        assert main_window._context_menu_parent_path(QModelIndex()) == "/PageA"

    def test_context_menu_parent_path_uses_selected_folder_and_skips_filter_banner(self, main_window):
        from sp.app.ui.main_window import PATH_ROLE, FILTER_BANNER

        first_index = main_window.tree_model.index(0, 0)
        assert first_index.isValid()
        assert main_window._context_menu_parent_path(first_index) == "/PageA"

        banner = QStandardItem("Filtered")
        banner.setData(FILTER_BANNER, PATH_ROLE)
        main_window._nav_filter_path = "/PageB"
        main_window.tree_model.invisibleRootItem().appendRow(banner)
        assert main_window._context_menu_parent_path(banner.index()) == "/PageB"


class TestHierarchyNavigation:
    """Test hierarchy navigation (Alt+J/K for up/down)."""
    
    def test_navigate_up_to_parent(self, main_window):
        """Test navigating up to parent page."""
        # Open child page
        main_window._open_file("/PageA/Child1/Child1.md")
        QApplication.processEvents()
        
        # Navigate up
        main_window._navigate_hierarchy_up()
        QApplication.processEvents()
        
        assert main_window.current_path == "/PageA/PageA.md"
    
    def test_navigate_up_to_root(self, main_window):
        """Test navigating up to root page."""
        main_window._open_file("/PageA/PageA.md")
        QApplication.processEvents()
        
        # Navigate up to root
        main_window._navigate_hierarchy_up()
        QApplication.processEvents()
        
        assert main_window.current_path == main_window._vault_root_page_path()
    
    def test_navigate_up_at_root(self, main_window):
        """Test that navigating up at root stays at root."""
        main_window._open_file(main_window._vault_root_page_path())
        QApplication.processEvents()
        
        # Try to navigate up - should stay at root
        main_window._navigate_hierarchy_up()
        QApplication.processEvents()
        
        assert main_window.current_path == main_window._vault_root_page_path()
    
    def test_navigate_down_to_first_child(self, main_window):
        """Test navigating down to first child page."""
        main_window._open_file("/PageA/PageA.md")
        QApplication.processEvents()
        
        # Navigate down to first child (alphabetically)
        main_window._navigate_hierarchy_down()
        QApplication.processEvents()
        
        # Should open Child1 (first alphabetically)
        assert main_window.current_path == "/PageA/Child1/Child1.md"
    
    def test_navigate_down_no_children(self, main_window):
        """Test navigating down when page has no children."""
        # PageB has no children
        main_window._open_file("/PageB/PageB.md")
        QApplication.processEvents()
        
        current = main_window.current_path
        
        # Try to navigate down - should stay on same page
        main_window._navigate_hierarchy_down()
        QApplication.processEvents()
        
        assert main_window.current_path == current
    
    def test_hierarchy_navigation_no_history_pollution(self, main_window):
        """Test that hierarchy navigation doesn't add to history."""
        main_window._open_file("/PageA/Child1/Child1.md")
        QApplication.processEvents()
        
        initial_history_len = len(main_window.page_history)
        
        # Navigate up - should not add to history
        main_window._navigate_hierarchy_up()
        QApplication.processEvents()
        
        # History length should not change
        assert len(main_window.page_history) == initial_history_len
        
        # Navigate down - should not add to history
        main_window._navigate_hierarchy_down()
        QApplication.processEvents()
        
        assert len(main_window.page_history) == initial_history_len


class TestCursorPositionMemory:
    """Test that navigation remembers cursor positions."""
    
    def test_history_remembers_cursor_position(self, main_window):
        """Test that going back/forward restores cursor positions."""
        # Open PageA and set cursor position
        main_window._open_file("/PageA/PageA.md")
        QApplication.processEvents()
        cursor = main_window.editor.textCursor()
        cursor.setPosition(10)
        main_window.editor.setTextCursor(cursor)
        
        # Open PageB
        main_window._open_file("/PageB/PageB.md")
        QApplication.processEvents()
        
        # Go back to PageA
        main_window._navigate_history_back()
        QApplication.processEvents()
        
        # Cursor should be restored (approximately, accounting for display format changes)
        restored_pos = main_window.editor.textCursor().position()
        assert restored_pos >= 8  # Allow some tolerance for format changes
    
    def test_hierarchy_remembers_cursor_position(self, main_window):
        """Test that hierarchy navigation restores cursor positions."""
        # Open parent page and set cursor position
        main_window._open_file("/PageA/PageA.md")
        QApplication.processEvents()
        cursor = main_window.editor.textCursor()
        cursor.setPosition(10)
        main_window.editor.setTextCursor(cursor)
        
        # Navigate down then back up
        main_window._navigate_hierarchy_down()
        QApplication.processEvents()
        main_window._navigate_hierarchy_up()
        QApplication.processEvents()
        
        # Should be back at PageA with cursor restored
        assert main_window.current_path == "/PageA/PageA.md"
        restored_pos = main_window.editor.textCursor().position()
        assert restored_pos >= 8


class TestTreeClickGuard:
    def test_clicking_page_requests_tree_focus(self, qapp):
        from sp.app.ui.main_window import OPEN_ROLE
        item = QStandardItem("Page")
        item.setData("/Page/Page.md", OPEN_ROLE)
        requests = []
        host = SimpleNamespace(
            _cancel_tree_nav_open=lambda: None,
            current_path=None,
            _request_tree_open=lambda target, **kwargs: requests.append((target, kwargs)),
        )
        MainWindow._on_tree_row_clicked(host, item)
        assert requests == [("/Page/Page.md", {"focus_target": "tree"})]

    def test_tree_clicks_queue_latest_target_until_editor_ready(self, main_window, monkeypatch):
        root = main_window.tree_model.invisibleRootItem()
        first_index = main_window.tree_model.indexFromItem(root.child(0))
        second_index = main_window.tree_model.indexFromItem(root.child(1))

        readiness = iter([False, False, True])
        monkeypatch.setattr(main_window.editor, "is_ready_for_page_switch", lambda: next(readiness))
        monkeypatch.setattr(main_window, "_arm_pending_tree_open", lambda: None)

        opened: list[str] = []
        monkeypatch.setattr(
            main_window,
            "_open_file",
            lambda path, *args, **kwargs: (opened.append(path), setattr(main_window, "current_path", path)),
        )

        main_window._on_tree_row_clicked(first_index)
        main_window._on_tree_row_clicked(second_index)

        assert opened == []
        assert main_window._pending_tree_open_path == "/PageB/PageB.md"
        assert main_window._pending_tree_open_focus_target == "tree"

        main_window._drain_pending_tree_open()

        assert opened == ["/PageB/PageB.md"]
        assert main_window._pending_tree_open_path is None
        assert main_window.tree_view.hasFocus()

    def test_tree_open_requests_are_dropped_during_vault_switch(self, main_window, monkeypatch):
        opened: list[str] = []
        monkeypatch.setattr(
            main_window,
            "_open_file",
            lambda path, *args, **kwargs: opened.append(path),
        )

        main_window._vault_switch_in_progress = True
        main_window._request_tree_open("/PageA/PageA.md", focus_target="editor")

        assert opened == []
        assert main_window._pending_tree_open_path is None
        assert main_window._pending_tree_open_focus_target is None

    def test_prepare_vault_switch_ui_reset_clears_pending_state(self, main_window, monkeypatch):
        root = main_window.tree_model.invisibleRootItem()
        first_index = main_window.tree_model.indexFromItem(root.child(0))
        main_window.tree_view.setCurrentIndex(first_index)
        main_window.current_path = "/PageA/PageA.md"
        main_window._pending_tree_open_path = "/PageB/PageB.md"
        main_window._pending_tree_open_focus_target = "editor"
        main_window._pending_tree_open_retry_armed = True
        main_window._pending_selection = "/PageC/PageC.md"

        unloaded: list[str] = []
        monkeypatch.setattr(main_window.editor, "unload_for_delete", lambda: unloaded.append("ok"))

        current_pages: list[tuple[object, object]] = []
        monkeypatch.setattr(
            main_window.right_panel,
            "set_current_page",
            lambda path, title: current_pages.append((path, title)),
        )

        main_window._prepare_vault_switch_ui_reset()

        assert unloaded == ["ok"]
        assert main_window.current_path is None
        assert main_window._pending_tree_open_path is None
        assert main_window._pending_tree_open_focus_target is None
        assert main_window._pending_tree_open_retry_armed is False
        assert main_window._pending_selection is None
        assert main_window._skip_next_selection_open is True
        assert not main_window.tree_view.currentIndex().isValid()
        assert current_pages == [(None, None)]

    def test_hidden_journal_page_does_not_queue_tree_selection(self, main_window, monkeypatch):
        journal_path = "/Journal/2026/07/11/11.md"
        main_window.current_path = journal_path
        main_window._show_journal_in_nav = False
        main_window._pending_selection = journal_path
        main_window._deferred_nav_tree_refresh_target = journal_path
        ensured: list[str] = []
        monkeypatch.setattr(main_window, "_ensure_tree_path_loaded", lambda path, **kwargs: ensured.append(path))

        main_window._sync_nav_tree_to_active_page()

        assert ensured == []
        assert main_window._pending_selection is None
        assert main_window._deferred_nav_tree_refresh_target is None

    def test_command_bar_contains_save_page_move_and_locate_actions(self, main_window, monkeypatch):
        entries = dict(main_window._collect_menu_actions())

        assert "File / Save" in entries
        assert entries["File / Save"].shortcut() == QKeySequence(QKeySequence.Save)
        assert "File / Move Page…" in entries
        assert "Go / Locate in Page Tree" in entries

        calls = []
        monkeypatch.setattr(main_window, "_save_current_file", lambda **kwargs: calls.append(kwargs))
        entries["File / Save"].trigger()
        assert calls == [{"auto": False, "reason": "manual save"}]


if __name__ == "__main__":
    pytest.main([__file__, "-v"])


@pytest.mark.parametrize("ratio", [1, 2])
@pytest.mark.parametrize("size", [16, 18])
def test_tinted_icons_preserve_logical_size(qapp, monkeypatch, tmp_path, ratio, size):
    import sp.app.ui.main_window as module
    from PySide6.QtCore import QSize
    from PySide6.QtGui import QColor, QIcon, QPixmap

    path = tmp_path / "icon.svg"
    path.write_text("placeholder")
    source = QPixmap(size * ratio, size * ratio)
    source.setDevicePixelRatio(ratio)
    source.fill(Qt.white)
    captured = []

    def icon_factory(value):
        if isinstance(value, str):
            return SimpleNamespace(pixmap=lambda *args: source)
        captured.append(value)
        return QIcon(value)

    monkeypatch.setattr(module, "QIcon", icon_factory)
    icon = MainWindow._load_icon(SimpleNamespace(), path, QColor("red"), size=size)
    assert icon is not None
    tinted = captured[0]
    assert tinted.devicePixelRatio() == ratio
    assert tinted.deviceIndependentSize().toSize() == QSize(size, size)
    # Missing DPR metadata paints into only a quarter of the backing pixels.
    image = tinted.toImage()
    assert image.pixelColor(image.width() - 1, image.height() - 1) == QColor("red")


@pytest.mark.parametrize("ratio", [1, 2])
def test_badged_icons_preserve_retina_size_and_overlay_position(qapp, monkeypatch, ratio):
    import sp.app.ui.main_window as module
    from PySide6.QtGui import QColor, QIcon, QPixmap

    def pixmap(size, color):
        result = QPixmap(size * ratio, size * ratio)
        result.setDevicePixelRatio(ratio)
        result.fill(color)
        return result

    base = SimpleNamespace(isNull=lambda: False, pixmap=lambda *args: pixmap(24, Qt.blue))
    badge = SimpleNamespace(pixmap=lambda *args: pixmap(12, Qt.red))
    captured = []

    def icon_factory(value):
        captured.append(value)
        return QIcon(value)

    monkeypatch.setattr(module, "QIcon", icon_factory)
    MainWindow._badge_icon(SimpleNamespace(_ai_badge_icon=badge), base)
    result = captured[0]
    assert result.devicePixelRatio() == ratio
    image = result.toImage()
    assert image.pixelColor(2 * ratio, 2 * ratio) == QColor(Qt.blue)
    assert image.pixelColor(20 * ratio, 20 * ratio) == QColor(Qt.red)
    assert image.pixelColor(23 * ratio, 23 * ratio) == QColor(Qt.blue)


def test_heading_link_resolves_destination_before_deferred_outline_refresh(qapp):
    from sp.app.ui.markdown_editor import MarkdownEditor

    editor = MarkdownEditor()
    try:
        editor.set_markdown("# Source\n\nSome source text before the heading.\n\n## Tasks\nSource tasks\n")
        editor.refresh_heading_outline()
        old_position = next(entry["position"] for entry in editor._heading_outline
                            if entry["title"] == "Tasks")
        editor.set_markdown("# Destination\n\n## Tasks\n\n### Write Moment Friend Value\n\n"
                            "A paragraph with different length and wrapping.\n\n"
                            "Cross-reference :Overview:OverviewSub1#tasks for aligned tasks notes.\n")
        # Follow immediately, before the queued heading scan runs.
        assert editor.jump_to_anchor("tasks")
        assert editor.textCursor().blockNumber() == 2
        assert "Tasks" in editor.textCursor().block().text()
        assert editor.textCursor().position() != old_position
    finally:
        editor.close()


def test_heading_link_does_not_reuse_heading_missing_from_destination(qapp):
    from sp.app.ui.markdown_editor import MarkdownEditor

    editor = MarkdownEditor()
    try:
        editor.set_markdown("# Source\n\n## Tasks\n")
        editor.refresh_heading_outline()
        editor.set_markdown("# Destination\n\nNo tasks heading here.\n")
        assert not editor.jump_to_anchor("tasks")
    finally:
        editor.close()


def test_left_navigation_actions_open_collapsed_rail_at_quarter_screen(main_window, monkeypatch):
    from PySide6.QtCore import QRect

    monkeypatch.setattr("sp.app.ui.main_window.popup_available_geometry",
                        lambda **_: QRect(0, 0, 1600, 1000))
    monkeypatch.setattr(main_window, "_is_search_index_populated", lambda: True)
    main_window.resize(1400, 900)
    main_window.show()
    QApplication.processEvents()
    assert main_window.tags_tab is not None
    monkeypatch.setattr(main_window, "_feature_tags_enabled", True)
    for action, tab in ((main_window._focus_vault_tab, main_window.left_tab_widget.widget(0)),
                        (main_window._focus_tags_tab, main_window.tags_tab),
                        (main_window._search_across_vault, main_window.search_tab)):
        main_window._set_left_panel_collapsed(True)
        main_window._saved_left_width = 180
        action()
        QApplication.processEvents()
        assert main_window._is_left_panel_expanded()
        assert main_window.left_tab_widget.currentWidget() is tab
        assert main_window._saved_left_width == 400
        assert abs(main_window.main_splitter.sizes()[0] - 400) <= 2
        # Repeating navigation while open preserves a manually chosen width.
        sizes = main_window.main_splitter.sizes()
        main_window.main_splitter.setSizes([450, sum(sizes) - 450])
        actual = main_window.main_splitter.sizes()[0]
        action()
        assert main_window.main_splitter.sizes()[0] == actual
