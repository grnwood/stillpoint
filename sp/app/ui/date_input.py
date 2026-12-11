"""Resolve typed date expressions after a short pause, keeping the result selected."""
from PySide6.QtCore import QObject, QTimer


class DateInputCompletion(QObject):
    def __init__(self, edit, resolver):
        super().__init__(edit)
        self.edit = edit
        self.resolver = resolver
        self._changing = False
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.setInterval(300)
        self.timer.timeout.connect(self.complete)
        edit.textChanged.connect(self._schedule)
        edit.editingFinished.connect(self.complete)

    def _schedule(self):
        if not self._changing:
            self.timer.start()

    def complete(self):
        self.timer.stop()
        text = self.edit.text()
        try:
            resolved = self.resolver(text)
        except (ValueError, OverflowError):
            return
        if not resolved or resolved == text:
            return
        self._changing = True
        try:
            self.edit.setText(resolved)
            self.edit.selectAll()
        finally:
            self._changing = False
