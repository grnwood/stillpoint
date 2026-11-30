"""The normal Markdown editing surface confined to a task-sized buffer."""
from PySide6.QtCore import Qt
from PySide6.QtGui import QTextCursor

from sp.app import config
from .markdown_editor import MarkdownEditor


class TaskTextEditor(MarkdownEditor):
    def __init__(self, parent=None):
        super().__init__(parent)
        self._pending_task_delete = False
        self.set_page_navigation_enabled(False)
        self.set_ai_actions_enabled(False)
        self.set_vi_cursor_style(config.load_vi_cursor_style())
        self.setPlaceholderText("Task on the first line; indented notes below")
        self.document().setDocumentMargin(5)

    def load_task_text(self, text):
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
        if block.blockNumber() == 0:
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
        if self.textCursor().blockNumber() != 0:
            return super()._vi_open_line_below()
        cursor = self.textCursor()
        cursor.movePosition(QTextCursor.EndOfBlock)
        cursor.insertText("\n\t")
        self.setTextCursor(cursor)
        self._enter_vi_insert_mode()

    def _vi_open_line_above(self):
        if self.textCursor().blockNumber() == 0:
            return self._vi_open_line_below()
        return super()._vi_open_line_above()

    def keyPressEvent(self, event):
        nav = self._vi_feature_enabled and not self._vi_insert_mode
        modifiers = event.modifiers() & ~Qt.KeypadModifier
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
        if nav and modifiers == Qt.NoModifier and event.key() in (Qt.Key_Delete, Qt.Key_Backspace):
            self.delete_task_line()
            event.accept()
            return
        super().keyPressEvent(event)
