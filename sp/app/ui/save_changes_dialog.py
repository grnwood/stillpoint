"""Keyboard navigation for Save/Discard/Cancel confirmations."""
from PySide6.QtCore import QEvent, QPoint, Qt
from PySide6.QtWidgets import QApplication, QMessageBox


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
        return sorted((button for button in self.buttons() if button.isVisible() and button.isEnabled()),
                      key=lambda button: (button.mapTo(self, QPoint()).y(), button.mapTo(self, QPoint()).x()))

    def showEvent(self, event):
        super().showEvent(event)
        for button in self.buttons():
            button.setFocusPolicy(Qt.StrongFocus)
            button.installEventFilter(self)
        if self.escapeButton() is None:
            cancel = self.button(QMessageBox.Cancel) or next(
                (button for button in self.buttons() if self.buttonRole(button) == QMessageBox.RejectRole), None)
            if cancel is not None:
                self.setEscapeButton(cancel)
        default = self.defaultButton()
        if default is not None:
            default.setFocus(Qt.OtherFocusReason)

    def eventFilter(self, watched, event):
        if (event.type() in (QEvent.ShortcutOverride, QEvent.KeyPress)
                and not (event.modifiers() & ~Qt.KeypadModifier)):
            left = event.key() in (Qt.Key_Left, Qt.Key_H, Qt.Key_K)
            right = event.key() in (Qt.Key_Right, Qt.Key_J, Qt.Key_L)
            enter = event.key() in (Qt.Key_Return, Qt.Key_Enter)
            escape = event.key() == Qt.Key_Escape
            choices = self._choices()
            if choices and (left or right or enter or escape):
                event.accept()
                if event.type() == QEvent.KeyPress:
                    current = QApplication.focusWidget()
                    if escape:
                        cancel = self.escapeButton()
                        if cancel in choices:
                            cancel.click()
                    elif left or right:
                        initial = current if current in choices else self.defaultButton()
                        index = choices.index(initial) if initial in choices else -1
                        selected = choices[(index + (1 if right else -1)) % len(choices)]
                        selected.setFocus(Qt.OtherFocusReason)
                        self.setDefaultButton(selected)
                    elif not event.isAutoRepeat():
                        selected = current if current in choices else self.defaultButton()
                        if selected in choices:
                            selected.click()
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
