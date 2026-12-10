"""Modeless transcript editor for completed audio transcriptions."""
from pathlib import Path

from PySide6.QtCore import QIODevice, QSaveFile, Qt
from PySide6.QtWidgets import (
    QApplication, QDialog, QFileDialog, QHBoxLayout, QMessageBox,
    QPlainTextEdit, QPushButton, QVBoxLayout,
)


class TranscriptWindow(QDialog):
    _open_windows = set()

    def __init__(self, recording_name: str, folder: Path, text: str):
        super().__init__(None, Qt.Window)
        self.setWindowTitle(f"Transcript · {recording_name}")
        self.setAttribute(Qt.WA_DeleteOnClose)
        self.resize(760, 560)
        self._destination = folder / (Path(recording_name).stem + ".txt")

        layout = QVBoxLayout(self)
        self.editor = QPlainTextEdit(text)
        self.editor.setAccessibleName("Audio transcript")
        layout.addWidget(self.editor, 1)
        actions = QHBoxLayout()
        self.copy_button = QPushButton("Copy text")
        self.copy_button.setAutoDefault(False)
        self.copy_button.clicked.connect(lambda: QApplication.clipboard().setText(self.editor.toPlainText()))
        actions.addWidget(self.copy_button)
        self.save_button = QPushButton("Save transcript…")
        self.save_button.setAutoDefault(False)
        self.save_button.clicked.connect(self._save)
        actions.addWidget(self.save_button)
        actions.addStretch()
        layout.addLayout(actions)
        self.editor.setFocus()

        # The editor can stay open after its audio player closes.
        self._open_windows.add(self)
        self.destroyed.connect(lambda: TranscriptWindow._open_windows.discard(self))

    def _save(self):
        filename, _filter = QFileDialog.getSaveFileName(
            self, "Save transcript", str(self._destination), "Text files (*.txt)")
        if not filename:
            return
        output = QSaveFile(filename)
        data = self.editor.toPlainText().encode("utf-8")
        if not output.open(QIODevice.WriteOnly) or output.write(data) != len(data) or not output.commit():
            QMessageBox.warning(self, "Could not save transcript", output.errorString())
            return
        self._destination = Path(filename)
