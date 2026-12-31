"""Keyboard navigation for Save/Discard/Cancel confirmations."""
from PySide6.QtCore import QEvent, QPoint, Qt
from PySide6.QtWidgets import QApplication, QMessageBox, QPushButton


def dialog_button_choices(dialog, buttons):
    return sorted((button for button in buttons if button.isVisible() and button.isEnabled()),
                  key=lambda button: (button.mapTo(dialog, QPoint()).y(), button.mapTo(dialog, QPoint()).x()))


def handle_dialog_button_navigation(dialog, event, choices):
    """Move among action buttons in visual order and activate the focused choice."""
    if (event.type() not in (QEvent.ShortcutOverride, QEvent.KeyPress)
            or event.modifiers() & ~Qt.KeypadModifier or not choices):
        return False
    backwards = event.key() in (Qt.Key_Left, Qt.Key_Up, Qt.Key_H, Qt.Key_K)
    forwards = event.key() in (Qt.Key_Right, Qt.Key_Down, Qt.Key_J, Qt.Key_L)
    enter = event.key() in (Qt.Key_Return, Qt.Key_Enter)
    if not (backwards or forwards or enter):
        return False
    event.accept()
    if event.type() == QEvent.ShortcutOverride:
        return True
    current = QApplication.focusWidget()
    if current not in choices:
        current = (dialog.defaultButton() if isinstance(dialog, QMessageBox)
                   else next((button for button in choices
                              if isinstance(button, QPushButton) and button.isDefault()), None))
    if forwards or backwards:
        index = choices.index(current) if current in choices else (-1 if forwards else 0)
        selected = choices[(index + (1 if forwards else -1)) % len(choices)]
        selected.setFocus(Qt.OtherFocusReason)
        if isinstance(dialog, QMessageBox):
            dialog.setDefaultButton(selected)
    elif not event.isAutoRepeat() and current in choices:
        current.click()
    return True


class SaveChangesDialog(QMessageBox):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setOption(QMessageBox.DontUseNativeDialog, True)
        self.installEventFilter(self)

    @classmethod
    def question(cls, parent, title, text, buttons, default_button):
        box = cls(parent)
        box.setIcon(QMessageBox.Question)
        box.setWindowTitle(title)
        box.setText(text)
        box.setStandardButtons(buttons)
        box.setDefaultButton(default_button)
        result = box.exec()
        if box.clickedButton() is None and buttons & QMessageBox.Cancel:
            return QMessageBox.Cancel
        return QMessageBox.StandardButton(result)

    def _choices(self):
        return dialog_button_choices(self, self.buttons())

    def showEvent(self, event):
        super().showEvent(event)
        for button in self.buttons():
            button.setFocusPolicy(Qt.StrongFocus)
            button.installEventFilter(self)
        if self.escapeButton() is None:
            cancel = self.button(QMessageBox.Cancel) or self.button(QMessageBox.No) or next(
                (button for button in self.buttons() if self.buttonRole(button) == QMessageBox.RejectRole), None)
            if cancel is None and len(self.buttons()) == 1:
                cancel = self.buttons()[0]
            if cancel is not None:
                self.setEscapeButton(cancel)
        default = self.defaultButton()
        if default is not None:
            default.setFocus(Qt.OtherFocusReason)

    def eventFilter(self, watched, event):
        if (event.type() in (QEvent.ShortcutOverride, QEvent.KeyPress)
                and not (event.modifiers() & ~Qt.KeypadModifier)):
            choices = self._choices()
            if choices and event.key() == Qt.Key_Escape:
                event.accept()
                if event.type() == QEvent.KeyPress:
                    cancel = self.escapeButton()
                    if cancel in choices:
                        cancel.click()
                return True
            if handle_dialog_button_navigation(self, event, choices):
                return True
        return super().eventFilter(watched, event)


class TaskSaveChangesDialog(SaveChangesDialog):
    """The task editor's two explicit save-or-forget choices."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setStyleSheet("QPushButton:focus { border: 2px solid palette(highlight); }")

    def eventFilter(self, watched, event):
        if (event.type() in (QEvent.ShortcutOverride, QEvent.KeyPress)
                and event.key() == Qt.Key_Escape and not (event.modifiers() & ~Qt.KeypadModifier)):
            event.accept()
            if event.type() == QEvent.KeyPress and not event.isAutoRepeat():
                self.done(QMessageBox.Cancel)
            return True
        return super().eventFilter(watched, event)

    def showEvent(self, event):
        save = self.button(QMessageBox.Save)
        forget = self.button(QMessageBox.Discard)
        if save is not None and forget is not None:
            save.setText("Save changes")
            forget.setText("Forget changes")
            self.setDefaultButton(save)
            self.setTabOrder(save, forget)
        super().showEvent(event)
