"""Capture the physical keys used by native global shortcut registration."""
import sys

from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QKeyEvent
from PySide6.QtWidgets import QKeySequenceEdit, QLineEdit

from .recording_hotkeys import MAC_KEY_CODES


_MAC_LETTERS_AND_DIGITS = {code: name for name, code in MAC_KEY_CODES.items()
                          if len(name) == 1 and name.isalnum()}


def _physical_option_event(event):
    if sys.platform != "darwin" or not event.modifiers() & Qt.AltModifier:
        return event
    if not (event.nativeVirtualKey() or event.nativeScanCode() or event.nativeModifiers()):
        return event  # Synthetic Qt events do not identify a physical key.
    letter = _MAC_LETTERS_AND_DIGITS.get(event.nativeVirtualKey())
    if letter is None:
        return event
    # Option+N, for example, can arrive as a dead tilde rather than Key_N.
    # Match Carbon's physical key registration instead of the composed text.
    return QKeyEvent(event.type(), ord(letter), event.modifiers(),
                     event.nativeScanCode(), event.nativeVirtualKey(), event.nativeModifiers(),
                     letter, event.isAutoRepeat(), event.count())


class GlobalHotkeyEdit(QKeySequenceEdit):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.findChildren(QLineEdit):
            field.installEventFilter(self)

    def eventFilter(self, watched, event):
        if isinstance(watched, QLineEdit) and event.type() in (QEvent.KeyPress, QEvent.KeyRelease):
            normalized = _physical_option_event(event)
            if normalized is not event:
                if event.type() == QEvent.KeyPress:
                    self.keyPressEvent(normalized)
                else:
                    self.keyReleaseEvent(normalized)
                event.accept()
                return True
        return super().eventFilter(watched, event)

    def keyPressEvent(self, event):
        super().keyPressEvent(_physical_option_event(event))

    def keyReleaseEvent(self, event):
        super().keyReleaseEvent(_physical_option_event(event))
