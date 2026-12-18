"""The normal Markdown editing surface confined to a task-sized buffer."""
from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QTextCursor

from sp.app import config
from .markdown_editor import MarkdownEditor


def flat_note_text(text):
    """Each comment gets its single storage indent from the task editor."""
    return "\n".join(line.lstrip(" \t").replace("\t", " ")
                     for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"))


class TaskTextEditor(MarkdownEditor):
    notesRequested = Signal(str)

    def __init__(self, parent=None, *, role="buffer"):
        super().__init__(parent)
        self.role = role
        self._pending_task_delete = False
        self.set_page_navigation_enabled(False)
        self.set_ai_actions_enabled(False)
        self.set_vi_cursor_style(config.load_vi_cursor_style())
        self.setPlaceholderText("Task on the first line; indented notes below")
        self.document().setDocumentMargin(5)

    def load_task_text(self, text):
        if self.role == "notes":
            text = flat_note_text(text)
        elif self.role == "title":
            text = text.replace("\t", " ")
        self.set_markdown(text, fast_initial_load=True)
        # The page editor appends a final empty paragraph. The bounded popup
        # keeps its cursor at the actual task/notes rather than that paragraph.
        cursor = self.textCursor()
        cursor.movePosition(QTextCursor.End)
        if self.toPlainText().endswith("\n"):
            cursor.deletePreviousChar()
        cursor.movePosition(QTextCursor.Start)
        self.setTextCursor(cursor)
        self.document().clearUndoRedoStacks()

    def task_text(self):
        return self.to_markdown().rstrip("\n")

    def focusOutEvent(self, event):
        self._pending_task_delete = False
        super().focusOutEvent(event)

    def delete_task_line(self):
        cursor = self.textCursor()
        block = cursor.block()
        cursor.beginEditBlock()
        if block.blockNumber() == 0 and self.role != "notes":
            # Clearing the title must not promote a note into the task title.
            cursor.movePosition(QTextCursor.StartOfBlock)
            cursor.movePosition(QTextCursor.EndOfBlock, QTextCursor.KeepAnchor)
        elif block.next().isValid():
            cursor.movePosition(QTextCursor.StartOfBlock)
            cursor.movePosition(QTextCursor.NextBlock, QTextCursor.KeepAnchor)
        else:
            cursor.movePosition(QTextCursor.StartOfBlock)
            cursor.movePosition(QTextCursor.PreviousCharacter)
            cursor.movePosition(QTextCursor.End, QTextCursor.KeepAnchor)
        cursor.removeSelectedText()
        cursor.endEditBlock()
        self.setTextCursor(cursor)
        self.ensureCursorVisible()

    def _vi_open_line_below(self):
        if self.role == "title":
            self.notesRequested.emit("")
            return
        if self.role == "notes":
            return super()._vi_open_line_below()
        if self.textCursor().blockNumber() != 0:
            return super()._vi_open_line_below()
        cursor = self.textCursor()
        cursor.movePosition(QTextCursor.EndOfBlock)
        cursor.insertText("\n\t")
        self.setTextCursor(cursor)
        self._enter_vi_insert_mode()

    def _vi_open_line_above(self):
        if self.role == "title":
            self.notesRequested.emit("")
            return
        if self.role == "notes":
            return super()._vi_open_line_above()
        if self.textCursor().blockNumber() == 0:
            return self._vi_open_line_below()
        return super()._vi_open_line_above()

    def keyPressEvent(self, event):
        nav = self._vi_feature_enabled and not self._vi_insert_mode
        modifiers = event.modifiers() & ~Qt.KeypadModifier
        if self.role in ("title", "notes") and event.key() in (Qt.Key_Tab, Qt.Key_Backtab):
            self.focusNextPrevChild(event.key() != Qt.Key_Backtab and not modifiers & Qt.ShiftModifier)
            event.accept()
            return
        if self.role == "title" and event.key() in (Qt.Key_Return, Qt.Key_Enter) and modifiers in (Qt.NoModifier, Qt.ShiftModifier):
            self.notesRequested.emit("")
            event.accept()
            return
        if nav and modifiers == Qt.NoModifier and event.key() == Qt.Key_D:
            if not event.isAutoRepeat():
                if self._pending_task_delete:
                    self.delete_task_line()
                    self._pending_task_delete = False
                else:
                    self._pending_task_delete = True
            event.accept()
            return
        self._pending_task_delete = False
        if nav and modifiers == Qt.NoModifier and event.key() == Qt.Key_Delete:
            self.delete_task_line()
            event.accept()
            return
        super().keyPressEvent(event)

    def _insert_markdown_text(self, text):
        if getattr(self, "role", None) == "notes":
            text = flat_note_text(text)
        elif getattr(self, "role", None) == "title":
            text = text.replace("\t", " ")
        return super()._insert_markdown_text(text)

    def insertFromMimeData(self, source):
        if self.role != "title":
            return super().insertFromMimeData(source)
        cursor = self.textCursor()
        notes = None
        cursor.beginEditBlock()
        try:
            super().insertFromMimeData(source)
            if "\n" in self.task_text():
                _title, _, notes = self.task_text().partition("\n")
                cursor.movePosition(QTextCursor.Start)
                cursor.movePosition(QTextCursor.EndOfBlock)
                cursor.movePosition(QTextCursor.End, QTextCursor.KeepAnchor)
                cursor.removeSelectedText()
                self.setTextCursor(cursor)
        finally:
            cursor.endEditBlock()
        if notes is not None:
            self.notesRequested.emit(notes)
