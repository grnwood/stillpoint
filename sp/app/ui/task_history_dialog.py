"""Read-only view of a task undo/redo buffer."""
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QAbstractItemView, QDialog, QDialogButtonBox, QHeaderView,
                              QLabel, QTableWidget, QTableWidgetItem, QVBoxLayout)


class TaskHistoryDialog(QDialog):
    def __init__(self, history, parent=None, *, scope="this vault", title="Task edit history"):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setAttribute(Qt.WA_DeleteOnClose)
        self.resize(780, 450)
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel(f"Last {history.limit} task edits in {scope} · read only"))
        self.summary = QLabel()
        self.next_undo = QLabel()
        self.next_redo = QLabel()
        for label in (self.summary, self.next_undo, self.next_redo):
            label.setTextFormat(Qt.PlainText)
            label.setWordWrap(True)
            layout.addWidget(label)
        self.table = QTableWidget(0, 3, self)
        self.table.setAccessibleName("Task edit history")
        self.table.setHorizontalHeaderLabels(["Time", "Edit", "State"])
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.Stretch)
        header.setSectionResizeMode(2, QHeaderView.ResizeToContents)
        layout.addWidget(self.table)
        self.empty = QLabel("No task edits during this session.")
        layout.addWidget(self.empty)
        buttons = QDialogButtonBox(QDialogButtonBox.Close)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.update_history(history)

    def update_history(self, history):
        self.summary.setText(f"{history.cursor} applied · {len(history.entries) - history.cursor} undone"
                             f" · {len(history.entries)} retained")
        undo, redo = history.pending(), history.pending(redo=True)
        self.next_undo.setText(f"Next undo: {undo.description}" if undo else "Next undo: none")
        self.next_redo.setText(f"Next redo: {redo.description}" if redo else "Next redo: none")
        self.table.setRowCount(len(history.entries))
        for row, index in enumerate(reversed(range(len(history.entries)))):
            entry = history.entries[index]
            for column, value in enumerate((entry.timestamp.strftime("%H:%M:%S"), entry.description,
                                            "Applied" if index < history.cursor else "Undone")):
                item = QTableWidgetItem(value)
                item.setToolTip("\n".join(entry.paths))
                self.table.setItem(row, column, item)
        self.table.resizeRowsToContents()
        self.empty.setVisible(not history.entries)


def show_task_history(owner, history, *, parent=None, **options):
    dialog = getattr(owner, "_task_history_dialog", None)
    if dialog is None:
        dialog = owner._task_history_dialog = TaskHistoryDialog(history, parent or owner, **options)

        def closed():
            if owner._task_history_dialog is dialog:
                owner._task_history_dialog = None

        dialog.finished.connect(closed)
    else:
        dialog.update_history(history)
    dialog.show()
    dialog.raise_()
    dialog.activateWindow()
    return dialog
