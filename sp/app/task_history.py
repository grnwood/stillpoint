"""Bounded, per-session undo/redo history for task edits."""
from dataclasses import dataclass, field
from datetime import datetime


@dataclass
class TaskEdit:
    description: str
    paths: list[str]
    undo_id: str | None = None
    receipt: dict | None = None
    timestamp: datetime = field(default_factory=datetime.now)


class TaskEditHistory:
    def __init__(self, limit=10):
        self.limit = limit
        self.entries: list[TaskEdit] = []
        self.cursor = 0

    def record(self, entry):
        self.entries = (self.entries[:self.cursor] + [entry])[-self.limit:]
        self.cursor = len(self.entries)

    def pending(self, redo=False):
        if redo:
            return self.entries[self.cursor] if self.cursor < len(self.entries) else None
        return self.entries[self.cursor - 1] if self.cursor else None

    def moved(self, redo=False):
        self.cursor += 1 if redo else -1
