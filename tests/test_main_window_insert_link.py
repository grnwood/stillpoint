from __future__ import annotations

from PySide6.QtGui import QTextCursor
from PySide6.QtWidgets import QDialog

from sp.app.ui.main_window import MainWindow


class _FakeInsertLinkDialogCreateAnchorWithCustomLabel:
    def __init__(self, *args, **kwargs):
        self.search = type("_Search", (), {"setFocus": lambda self: None})()

    def exec(self):
        return QDialog.Accepted

    def selected_colon_path(self):
        return ":Journal:2026:06:23#dk-questions"

    def selected_link_name(self):
        return "My label"

    def should_create_new_page(self):
        return True


class _FakeInsertLinkDialogCreateAnchorWithAutoLabel:
    def __init__(self, *args, **kwargs):
        self.search = type("_Search", (), {"setFocus": lambda self: None})()

    def exec(self):
        return QDialog.Accepted

    def selected_colon_path(self):
        return ":Journal:2026:06:23#dk-questions"

    def selected_link_name(self):
        return ":Journal:2026:06:23#dk-questions"

    def should_create_new_page(self):
        return True


class _FakeInsertExternalLinkDialog:
    def __init__(self, *args, **kwargs):
        self.search = type("_Search", (), {"setFocus": lambda self: None})()

    def exec(self):
        return QDialog.Accepted

    def selected_colon_path(self):
        url = "https://acme.atlassian.net/wiki/spaces/OM/pages/6570344460/0.1+Enterprise+Integration+Architecture"
        return f"[{url}|]"

    def selected_link_name(self):
        return "this is link text"

    def should_create_new_page(self):
        return False


def _build_main_window(qapp, monkeypatch):
    monkeypatch.setattr("sp.app.ui.main_window.config.has_active_vault", lambda: True)
    monkeypatch.setattr("sp.app.ui.main_window.config.load_vi_mode_enabled", lambda: False)
    monkeypatch.setattr("sp.app.ui.main_window.config.load_vi_cursor_style", lambda: "line")
    monkeypatch.setattr("sp.app.ui.markdown_editor.config.load_prefer_short_links", lambda: True)

    win = MainWindow("http://127.0.0.1:8765")
    win.editor.setPlainText("Dealing with")
    cursor = win.editor.textCursor()
    cursor.movePosition(QTextCursor.End)
    win.editor.setTextCursor(cursor)
    win.current_path = "/Projects/Projects.md"
    return win


def test_insert_link_create_new_with_anchor_and_custom_label_keeps_label(qapp, monkeypatch):
    monkeypatch.setattr(
        "sp.app.ui.main_window.InsertLinkDialog",
        _FakeInsertLinkDialogCreateAnchorWithCustomLabel,
    )

    win = _build_main_window(qapp, monkeypatch)

    monkeypatch.setattr(
        win,
        "_ensure_inline_link_target_page",
        lambda target, template_name="": (":Journal:2026:06:23", True),
    )

    win._insert_link()

    assert "Dealing with [:Journal:2026:06:23#dk-questions|My label]" in win.editor.to_markdown()
    win.close()


def test_insert_link_create_new_with_anchor_and_auto_label_omits_label(qapp, monkeypatch):
    monkeypatch.setattr(
        "sp.app.ui.main_window.InsertLinkDialog",
        _FakeInsertLinkDialogCreateAnchorWithAutoLabel,
    )

    win = _build_main_window(qapp, monkeypatch)

    monkeypatch.setattr(
        win,
        "_ensure_inline_link_target_page",
        lambda target, template_name="": (":Journal:2026:06:23", True),
    )

    win._insert_link()

    assert "Dealing with [:Journal:2026:06:23#dk-questions|:Journal:2026:06:23#dk-questions]" in win.editor.to_markdown()
    win.close()


def test_insert_external_link_over_selection_survives_reload(qapp, monkeypatch):
    monkeypatch.setattr(
        "sp.app.ui.main_window.InsertLinkDialog",
        _FakeInsertExternalLinkDialog,
    )
    win = _build_main_window(qapp, monkeypatch)
    win.editor.setPlainText("this is link text")
    cursor = win.editor.textCursor()
    cursor.select(QTextCursor.Document)
    win.editor.setTextCursor(cursor)
    monkeypatch.setattr(win, "_save_current_file", lambda *args, **kwargs: None)

    win._insert_link()

    url = "https://acme.atlassian.net/wiki/spaces/OM/pages/6570344460/0.1+Enterprise+Integration+Architecture"
    expected = f"[{url}|this is link text]\n"
    assert win.editor.to_markdown() == expected
    win.editor.set_markdown(win.editor.to_markdown())
    qapp.processEvents()
    assert win.editor.to_markdown() == expected
    win.close()


def test_screen_recording_action_is_beside_voice_note_and_in_palette(qapp, monkeypatch):
    win = _build_main_window(qapp, monkeypatch)
    actions = win.toolbar.actions()
    voice_index = actions.index(win._record_voice_note_action)
    assert actions[voice_index + 1] is win._record_screen_action
    assert not win._record_screen_action.icon().isNull()
    assert any(action is win._record_screen_action for _, action in win._collect_menu_actions())
    calls = []
    monkeypatch.setattr(win, "_focus_attachments_tab", lambda: calls.append("attachments"))
    monkeypatch.setattr(win.right_panel.attachments_panel, "_record_screen", lambda: calls.append("record"))
    win._record_screen_action.trigger()
    assert calls == ["attachments", "record"]
    win.close()


def test_task_board_view_action_is_found_by_board_and_kanban(qapp, monkeypatch, tmp_path):
    from sp.app.ui import task_board
    monkeypatch.setattr("sp.app.ui.main_window.config.load_task_boards_enabled", lambda: True)
    monkeypatch.setattr("sp.app.ui.main_window.config.load_feature_tasks_enabled", lambda: True)
    win = _build_main_window(qapp, monkeypatch)
    win.vault_root = str(tmp_path)
    win._remote_mode = False
    calls = []
    monkeypatch.setattr(task_board, "launch", calls.append)
    try:
        entries = win._collect_menu_actions()
        action = win._action_task_board
        assert ("View / Task Board (Kanban)", action) in entries
        assert action.isVisible() and action.isEnabled()
        for query in ("board", "kanban"):
            win._command_bar.open(entries, query=query)
            labels = [win._command_bar._list.item(row).text() for row in range(win._command_bar._list.count())]
            assert "View / Task Board (Kanban)" in labels
        action.trigger()
        assert calls == [tmp_path]
    finally:
        win._command_bar.hide()
        win.vault_root = None
        win.close()


def test_task_board_action_tracks_availability_in_menu_and_palette(qapp, monkeypatch, tmp_path):
    enabled = [True]
    monkeypatch.setattr("sp.app.ui.main_window.config.load_task_boards_enabled", lambda: enabled[0])
    win = _build_main_window(qapp, monkeypatch)
    win._feature_tasks_enabled = True
    win.vault_root = str(tmp_path)
    win._remote_mode = False
    try:
        assert any(action is win._action_task_board for _, action in win._collect_menu_actions())
        for setting in ("preference", "remote", "tasks"):
            enabled[0] = setting != "preference"
            win._remote_mode = setting == "remote"
            win._feature_tasks_enabled = setting != "tasks"
            assert not any(action is win._action_task_board for _, action in win._collect_menu_actions())
            assert not win._action_task_board.isVisible()
        enabled[0] = True
        win._remote_mode = False
        win._feature_tasks_enabled = True
        win.vault_root = None
        win._sync_task_board_action()
        assert not win._action_task_board.isEnabled()
    finally:
        win.vault_root = None
        win.close()


def test_global_recording_start_uses_current_page_and_checks_writability(qapp, monkeypatch):
    win = _build_main_window(qapp, monkeypatch)
    calls = []
    monkeypatch.setattr(win, "_focus_attachments_tab", lambda: calls.append("attachments"))
    monkeypatch.setattr(win, "_ensure_writable", lambda *args, **kwargs: True)
    monkeypatch.setattr(win.right_panel.attachments_panel, "_record_screen",
                        lambda *, auto_start=False: calls.append(auto_start))
    win._start_screen_recording_from_hotkey()
    assert calls == ["attachments", True]
    monkeypatch.setattr(win, "_show_from_tray", lambda: calls.append("show"))
    monkeypatch.setattr(win, "_ensure_writable", lambda *args, **kwargs: False)
    win._start_screen_recording_from_hotkey()
    assert calls == ["attachments", True, "show"]
    assert "writable local page" in win.statusBar().currentMessage()
    win.close()
