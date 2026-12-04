"""Isolate the macOS clipboard popup so activation cannot raise StillPoint."""
from PySide6.QtCore import QEvent, QPoint, QProcess, QTimer
from PySide6.QtGui import QImage

from .quick_capture_companion import QuickCaptureCompanion, QuickCaptureHost
from .ui.clipboard_manager import ClipboardEntry, ClipboardHistory, ClipboardPicker
from .ui.capture_focus import capture_focus_restore


class ClipboardCompanion(QuickCaptureCompanion):
    def __init__(self, manager, anchor):
        from . import config
        self.manager = manager
        self._entries = {}
        self._restore_focus = capture_focus_restore()
        state = dict(entries=self._snapshot(), anchor=[anchor.x(), anchor.y()],
                     vi_keys=config.load_vi_mode_enabled())
        super().__init__(manager, state, capture=lambda: None, undo=lambda: None,
                         open_capture=lambda: None, select_vault=lambda: None, _kind="clipboard")
        self.callbacks = dict(copy=self._copy, pin=self._pin, clear=self._clear)
        self.process.started.connect(self._remember_process)

    def _snapshot(self):
        entries = self.manager._history.entries
        self._entries.update((entry.storage_key, entry) for entry in entries)
        # Original MIME data stays in the long-lived clipboard owner. The popup
        # needs only labels, filter text, and a small image preview.
        return [dict(key=entry.storage_key, text=entry.text, label=entry.label,
                     pinned=entry.pinned, image=(None if entry.preview().isNull()
                                                else entry.preview().pixmap(68, 32).toImage()))
                for entry in entries]

    def _copy(self, key):
        self.manager._set_clipboard(self._entries[key] if key is not None else None)

    def _pin(self, key, pinned):
        entry = self._entries[key]
        history = self.manager._history
        history.set_pinned(entry, pinned)
        if pinned and entry not in history.entries:
            history.add(entry)
        return self._snapshot()

    def _clear(self):
        self.manager._history.clear_unpinned()
        return self._snapshot()

    def _remember_process(self):
        if self._restore_focus is not None:
            self._restore_focus.allow_process(int(self.process.processId()))

    def _process_finished(self, *args):
        if self._exited:
            return
        restore, self._restore_focus = self._restore_focus, None
        super()._process_finished(*args)
        if restore is not None:
            QTimer.singleShot(50, restore)

    def _process_error(self, error):
        if error == QProcess.FailedToStart:
            self.manager._shortcut_status(f"Clipboard selector unavailable: {self.process.errorString()}")
            self._process_finished()

    def _startup_timeout(self):
        self.manager._shortcut_status("Clipboard selector unavailable: startup timed out.")
        self.process.kill()


class ClipboardHost(QuickCaptureHost):
    def build(self, state):
        from .ui.diagram_editor_icons import configure_diagram_editor_application
        from .ui.theme import apply_qt_palette
        apply_qt_palette(self.app)
        configure_diagram_editor_application(self.app, "clipboard")
        host = self

        class History(ClipboardHistory):
            def replace(self, entries):
                existing = {entry.storage_key: entry for entry in self.entries}
                self.entries = []
                for entry in entries:
                    clip = existing.get(entry["key"]) or ClipboardEntry(
                        {}, entry["image"] if entry["image"] is not None else QImage(),
                        entry["text"], entry["label"], storage_key=entry["key"])
                    clip.pinned = entry["pinned"]
                    self.entries.append(clip)

            def set_pinned(self, entry, pinned):
                result = host.request("pin", entry.storage_key, pinned)
                if isinstance(result, dict) and result.get("ok") is False:
                    raise OSError(result.get("error", "Could not save pin"))
                entry.pinned = pinned
                self.replace(result)

            def clear_unpinned(self):
                self.replace(host.request("clear"))

        history = History()
        history.replace(state["entries"])
        self.window = ClipboardPicker(history, lambda entry: self.request(
            "copy", entry.storage_key if entry is not None else None))
        self.window.installEventFilter(self)
        self.window.present(QPoint(*state["anchor"]), vi_keys=state["vi_keys"])
        self.channel.send(dict(type="ready"))

    def eventFilter(self, watched, event):
        if watched is self.window and event.type() == QEvent.Hide:
            QTimer.singleShot(0, self._closed)
        return super().eventFilter(watched, event)

    def message(self, message):
        if message.get("type") == "close":
            if self.window is not None:
                self.window.hide()
            else:
                self.app.quit()
        elif message.get("type") == "present":
            if self.window is not None:
                self.window.raise_()
                self.window.activateWindow()
        else:
            super().message(message)
