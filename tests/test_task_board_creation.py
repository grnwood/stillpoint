from datetime import date

import pytest
from PySide6.QtCore import QPoint, QSettings, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QDialog, QMenu, QMessageBox

from sp.app import config
from sp.app.task_creation import append_new_task, new_task_page_content, new_task_page_path
from sp.app.ui import task_board
from sp.app.ui.save_changes_dialog import SaveChangesDialog
from sp.app.ui.task_quick_editor import TaskQuickEditor
from tests.test_task_board import board_setup


@pytest.fixture(autouse=True)
def isolated_preferences(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "GLOBAL_CONFIG", tmp_path / "preferences.json")
    monkeypatch.setattr(SaveChangesDialog, "question", lambda *args: QMessageBox.Discard)


@pytest.mark.parametrize("reference,expected", [
    ("", "/Journal/2026/12/22/22.md"),
    ("INBOX", "/INBOX/INBOX.md"),
    (":Projects:My_Inbox", "/Projects/My Inbox/My Inbox.md"),
    ("/INBOX/INBOX.md", "/INBOX/INBOX.md"),
    ("Projects/Inbox", "/Projects/Inbox/Inbox.md"),
    ("/Projects/Inbox/Inbox.md", "/Projects/Inbox/Inbox.md"),
])
def test_new_task_destination_resolves_journal_and_custom_pages(reference, expected):
    assert new_task_page_path(reference, today=date(2026, 12, 22)) == expected


@pytest.mark.parametrize("reference", [":", "..", "/../Page/Page.md", "/Page/../Other/Other.md",
                                         "/Page/Other.md", ":INBOX#Tasks", "Page\nOther", ":Page/Other"])
def test_new_task_destination_rejects_invalid_references(reference):
    with pytest.raises(ValueError):
        new_task_page_path(reference)


def test_new_task_destination_settings_default_to_today_and_persist():
    assert config.load_task_board_new_task_page_mode() == "today"
    assert config.load_task_board_new_task_custom_page() == ""
    config.save_task_board_new_task_page_mode("custom")
    config.save_task_board_new_task_custom_page("  :INBOX  ")
    assert config.load_task_board_new_task_page_mode() == "custom"
    assert config.load_task_board_new_task_custom_page() == ":INBOX"
    config.save_task_board_new_task_page_mode("today")
    assert config.load_task_board_new_task_page_mode() == "today"
    assert config.load_task_board_new_task_custom_page() == ":INBOX"


@pytest.mark.parametrize("ending", ["", "\n", "\n\n"])
def test_append_preserves_page_and_uses_task_metadata_and_single_level_notes(tmp_path, ending):
    page = tmp_path / "INBOX/INBOX.md"
    page.parent.mkdir()
    original = "# Inbox\n\nExisting page content" + ending
    page.write_text(original)
    token = config.push_active_vault_context(str(tmp_path))
    try:
        result = append_new_task(tmp_path, "/INBOX/INBOX.md", text="Review launch", priority=2,
                                 tags=["project", "stage_next"], due="2026-12-23",
                                 notes="\tFirst note\n\t\tSecond note")
        content = page.read_text()
        assert content.startswith(original)
        assert "\n\n☐ Review launch !! @project @stage_next <2026-12-23\n" in content
        assert content.endswith("\tFirst note\n\tSecond note\n")
        assert "## Tasks" not in content
        task = result["task"]
        assert content.splitlines()[task["line"] - 1].startswith("☐ Review launch")
        assert task["priority"] == 2
        assert task["tags"] == ["project", "stage_next"]
        assert any(task["id"] == row["id"] for row in config.fetch_tasks(use_cache=False))
        task_board.undo_file_mutation(tmp_path, result)
        assert page.read_text() == original
    finally:
        config.reset_active_vault_context(token)


def test_new_page_preview_is_read_only_and_saved_task_uses_normal_journal_page(tmp_path):
    path = new_task_page_path()
    content = new_task_page_content(tmp_path, path)
    assert content.startswith("# ")
    assert not (tmp_path / "Journal").exists()
    token = config.push_active_vault_context(str(tmp_path))
    try:
        result = append_new_task(tmp_path, path, text="First task")
        assert (tmp_path / path.lstrip("/")).read_text() == content + "☐ First task\n"
        assert result["task"]["line"] == 3
    finally:
        config.reset_active_vault_context(token)


def test_destination_cannot_write_into_nested_vault_or_outside_vault(tmp_path):
    root = tmp_path / "vault"
    root.mkdir()
    with pytest.raises(ValueError):
        append_new_task(root, "/../Outside/Outside.md", text="Task")
    assert not (tmp_path / "Outside").exists()
    (root / "Nested/.stillpoint").mkdir(parents=True)
    with pytest.raises(ValueError):
        append_new_task(root, "/Nested/Page/Page.md", text="Task")
    assert not (root / "Nested/Page").exists()


@pytest.mark.parametrize("lane,stage,status", [(0, None, "todo"), (1, "stage_next", "todo"),
                                              (2, "stage_doing", "todo"), (3, None, "done")])
def test_column_creation_prefills_tags_and_saves_to_today(board_setup, monkeypatch, lane, stage, status):
    board, _, _ = board_setup
    board.filter_edit.setText("@ProjectX @stage_blocked")
    board._filter_changed()
    draft_values = []
    def edit(dialog):
        draft_values.append(dict(dialog.item))
        assert dialog.windowTitle() == "New Task"
        assert dialog.item["status"] == status
        assert dialog.item["text"] == ""
        assert dialog.item["tags"] == ["ProjectX", "stage_blocked"] + ([stage] if stage else [])
        assert not (board.vault_root / dialog.item["path"].lstrip("/")).exists()
        dialog.text_edit.load_task_text("New from board")
        dialog.notes_edit.load_task_text("First note\nSecond note")
        return QDialog.Accepted
    monkeypatch.setattr(task_board.TaskQuickEditor, "exec", edit)
    board.new_task(lane)
    path = draft_values[0]["path"]
    assert path == new_task_page_path()
    content = (board.vault_root / path.lstrip("/")).read_text()
    assert content.endswith("\tFirst note\n\tSecond note\n")
    task = next(task for task in board.tasks.values() if task["text"] == "New from board")
    assert task["status"] == status
    assert board._task_lanes[task["id"]] == lane
    assert board.lists[lane].currentItem().data(Qt.UserRole)["id"] == task["id"]
    board.undo_move()
    assert "New from board" not in (board.vault_root / path.lstrip("/")).read_text()


def test_new_task_cancellation_does_not_create_destination(board_setup, monkeypatch):
    board, page, original = board_setup
    config.save_task_board_new_task_page_mode("custom")
    config.save_task_board_new_task_custom_page(":INBOX")
    monkeypatch.setattr(task_board.TaskQuickEditor, "exec", lambda dialog: QDialog.Rejected)
    board.new_task(1)
    assert not (board.vault_root / "INBOX").exists()
    assert page.read_text() == original


def test_column_stage_replaces_conflicting_stage_in_active_filter(board_setup, monkeypatch):
    board, _, _ = board_setup
    board.filter_edit.setText("@ProjectX @stage_doing")
    drafts = []
    def cancel(dialog):
        drafts.append(dialog.item)
        return QDialog.Rejected
    monkeypatch.setattr(task_board.TaskQuickEditor, "exec", cancel)
    board.new_task(1)
    assert drafts[0]["tags"] == ["ProjectX", "stage_next"]


def test_created_task_hidden_by_search_still_saves_and_reports_location(board_setup, monkeypatch):
    board, _, _ = board_setup
    board.filter_edit.setText("unmatched search")
    def edit(dialog):
        dialog.text_edit.load_task_text("Saved task")
        return QDialog.Accepted
    monkeypatch.setattr(task_board.TaskQuickEditor, "exec", edit)
    board.new_task(1)
    assert "☐ Saved task @stage_next" in (board.vault_root / new_task_page_path().lstrip("/")).read_text()
    assert "hidden by the current board filters" in board.statusBar().currentMessage()
    assert not board.tasks


def test_custom_page_creation_keeps_edits_made_while_dialog_is_open(board_setup, monkeypatch):
    board, _, _ = board_setup
    config.save_task_board_new_task_page_mode("custom")
    config.save_task_board_new_task_custom_page(":INBOX")
    page = board.vault_root / "INBOX/INBOX.md"
    page.parent.mkdir()
    page.write_text("# Inbox\n\n")
    def edit(dialog):
        assert dialog.item["path"] == "/INBOX/INBOX.md"
        assert dialog.item["line"] == 3
        assert ":INBOX · line 3" in dialog.source_link.text()
        page.write_text("# Inbox\n\nAdded while editing\n")
        dialog.text_edit.load_task_text("New task")
        return QDialog.Accepted
    monkeypatch.setattr(task_board.TaskQuickEditor, "exec", edit)
    board.new_task(1)
    assert page.read_text() == "# Inbox\n\nAdded while editing\n\n☐ New task @stage_next\n"
    task = next(task for task in board.tasks.values() if task["text"] == "New task")
    assert task["line"] == 5


def test_column_plus_and_empty_context_menu_open_that_columns_editor(board_setup, monkeypatch):
    board, _, _ = board_setup
    opened = []
    monkeypatch.setattr(board, "new_task", opened.append)
    QTest.mouseClick(board._column_add_buttons["stage:@stage_doing"], Qt.LeftButton)
    assert opened == [2]
    actions = []
    class ChooseNewMenu(QMenu):
        def exec(self, _point):
            actions.extend(action.text() for action in self.actions())
            self.actions()[0].trigger()
    monkeypatch.setattr(task_board, "QMenu", ChooseNewMenu)
    board.lists[0].clear()
    board.lists[0]._show_menu(QPoint(10, board.lists[0].viewport().height() - 10))
    assert actions[0] == "New task"
    assert any(action.startswith("Undo Last Change") for action in actions)
    assert any(action.startswith("Redo Last Change") for action in actions)
    assert opened == [2, 0]


def test_creation_retries_invalid_input_without_losing_title(board_setup, monkeypatch):
    board, _, _ = board_setup
    attempts, warnings = [], []
    def edit(dialog):
        attempts.append(dialog)
        if len(attempts) == 1:
            dialog.text_edit.load_task_text("Keep this title")
            dialog.due.setText("invalid date")
        else:
            assert dialog is attempts[0]
            assert dialog.text_edit.task_text() == "Keep this title"
            dialog.due.setText("clear")
        return QDialog.Accepted
    monkeypatch.setattr(task_board.TaskQuickEditor, "exec", edit)
    monkeypatch.setattr(task_board.QMessageBox, "warning", lambda *args: warnings.append(args[-1]))
    board.new_task(1)
    assert len(attempts) == 2 and len(warnings) == 1
    assert sum(task["text"] == "Keep this title" for task in board.tasks.values()) == 1


@pytest.mark.parametrize("vi_mode", [False, True])
def test_new_task_editor_is_ready_to_type_title(qtbot, vi_mode):
    editor = TaskQuickEditor(dict(text="", notes="", path="/INBOX/INBOX.md", line=3),
                             new_task=True, vi_mode=vi_mode)
    qtbot.addWidget(editor)
    assert editor.text_edit.hasFocus()
    if vi_mode:
        assert editor.text_edit._vi_insert_mode
    QTest.keyClicks(editor.text_edit, "Plan next steps")
    assert editor.text_edit.task_text() == "Plan next steps"


def test_red_header_close_uses_unsaved_edit_prompt(qtbot, monkeypatch):
    editor = TaskQuickEditor({"text": "Task"})
    qtbot.addWidget(editor)
    assert editor.close_button.text() == "×"
    assert editor.close_button.cursor().shape() == Qt.PointingHandCursor
    editor.text_edit.load_task_text("Changed task")
    choices = []
    def keep_editing(*args):
        choices.append(args)
        return QMessageBox.Cancel
    monkeypatch.setattr(SaveChangesDialog, "question", keep_editing)
    QTest.mouseClick(editor.close_button, Qt.LeftButton)
    assert editor.isVisible() and choices
    assert editor.text_edit.task_text() == "Changed task"
    monkeypatch.setattr(SaveChangesDialog, "question", lambda *args: QMessageBox.Discard)
    QTest.mouseClick(editor.close_button, Qt.LeftButton)
    assert not editor.isVisible()


@pytest.fixture
def board_preferences(qtbot, monkeypatch, tmp_path):
    from sp.app.ui import preferences_dialog, screen_capture, video_preferences
    for module in (preferences_dialog, screen_capture, video_preferences):
        monkeypatch.setattr(module, "QSettings", lambda *args: QSettings(str(tmp_path / "settings.ini"), QSettings.IniFormat))
    monkeypatch.setattr(config, "has_active_vault", lambda: False)
    monkeypatch.setattr(QMessageBox, "warning", lambda *args: None)
    dialog = preferences_dialog.PreferencesDialog()
    qtbot.addWidget(dialog)
    for field in (dialog.quick_capture_hotkey_edit, dialog.focus_stillpoint_hotkey_edit,
                  dialog.clipboard_hotkey_edit, dialog.screen_capture_preferences.hotkey,
                  dialog.audio_preferences.recording_hotkey, *dialog.video_preferences.hotkeys.values()):
        field.clear()
    yield dialog


def test_board_preferences_hide_disabled_settings_and_restore_values(board_preferences):
    dialog = board_preferences
    assert dialog.task_board_settings.isHidden()
    dialog.task_boards_checkbox.setChecked(True)
    assert not dialog.task_board_settings.isHidden()
    assert dialog.task_board_new_task_page_combo.currentData() == "today"
    assert dialog.task_board_new_task_custom_edit.isHidden()
    dialog.task_board_new_task_page_combo.setCurrentIndex(1)
    assert not dialog.task_board_new_task_custom_edit.isHidden()
    dialog.task_board_new_task_custom_edit.setText(":INBOX")
    dialog.task_boards_checkbox.setChecked(False)
    assert dialog.task_board_settings.isHidden()
    dialog.task_boards_checkbox.setChecked(True)
    assert dialog.task_board_new_task_custom_edit.text() == ":INBOX"
    dialog.accept()
    assert config.load_task_board_new_task_page_mode() == "custom"
    assert config.load_task_board_new_task_custom_page() == ":INBOX"
    assert config.load_task_boards_enabled()
    from sp.app.ui.preferences_dialog import PreferencesDialog
    reopened = PreferencesDialog()
    try:
        assert reopened.task_boards_checkbox.isChecked()
        assert not reopened.task_board_settings.isHidden()
        assert reopened.task_board_new_task_page_combo.currentData() == "custom"
        assert reopened.task_board_new_task_custom_edit.text() == ":INBOX"
    finally:
        reopened.close()


def test_board_preferences_reject_empty_custom_page(board_preferences, monkeypatch):
    dialog = board_preferences
    dialog.task_boards_checkbox.setChecked(True)
    dialog.task_board_new_task_page_combo.setCurrentIndex(1)
    warnings = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *args: warnings.append(args[1]))
    dialog.accept()
    assert warnings == ["Task Boards"]
    assert dialog.result() != QDialog.Accepted
