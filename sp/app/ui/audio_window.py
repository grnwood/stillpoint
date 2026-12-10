"""Movable, modeless tool windows shared by the recorder and audio player."""
import ctypes
import sys

from PySide6.QtCore import QEasingCurve, QEvent, QPropertyAnimation, QTimer, Qt
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QDialog


class AudioWindow(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent, Qt.Tool | Qt.WindowTitleHint | Qt.WindowCloseButtonHint)
        self.setWindowModality(Qt.NonModal)
        self._drag_handles = []
        self._drag_offset = None

    def enable_desktop_recording_controls(self):
        self._desktop_recording_controls = sys.platform == "darwin" and QGuiApplication.platformName() == "cocoa"
        if self._desktop_recording_controls:
            # Qt's Cocoa tool panels hide on deactivation. Use an independent
            # floating window, including for recordings attached to a page.
            self.setParent(None, Qt.Window | Qt.WindowTitleHint | Qt.WindowCloseButtonHint
                           | Qt.WindowStaysOnTopHint)
            self.setAttribute(Qt.WA_MacAlwaysShowToolWindow, True)

    def _create_recording_bar_animation(self):
        animation = QPropertyAnimation(self, b"geometry", self)
        animation.setDuration(380)
        animation.setEasingCurve(QEasingCurve.InOutCubic)
        return animation

    def showEvent(self, event):
        super().showEvent(event)
        if not getattr(self, "_desktop_recording_controls", False):
            return
        # Cocoa's Qt plugin finalizes panel flags after showEvent returns.
        QTimer.singleShot(0, self, self._configure_desktop_recording_controls)

    def _configure_desktop_recording_controls(self):
        from .capture_focus import _MacFocus
        try:
            native = _MacFocus()
            window = native.send(ctypes.c_void_p, int(self.winId()), b"window")
            if not window:
                return
            native.send(None, window, b"setHidesOnDeactivate:", (ctypes.c_bool,), (False,))
            behavior = native.send(ctypes.c_ulong, window, b"collectionBehavior")
            # NSWindowCollectionBehaviorCanJoinAllSpaces | FullScreenAuxiliary:
            # keep recording controls reachable in other apps' desktop Spaces,
            # including full-screen apps on another display.
            # Qt.Tool sets MoveToActiveSpace, which Cocoa forbids combining
            # with CanJoinAllSpaces. FullScreenPrimary is also exclusive.
            behavior &= ~((1 << 1) | (1 << 7))
            native.send(None, window, b"setCollectionBehavior:", (ctypes.c_ulong,),
                        (behavior | 1 | (1 << 8),))
        except (OSError, AttributeError, TypeError):
            pass  # Qt's always-show attribute still keeps inactive panels visible.

    def add_drag_handle(self, widget):
        self._drag_handles.append(widget)
        widget.setCursor(Qt.OpenHandCursor)
        widget.installEventFilter(self)

    def eventFilter(self, watched, event):
        if watched in getattr(self, "_drag_handles", ()):
            if event.type() == QEvent.MouseButtonPress and event.button() == Qt.LeftButton:
                window = self.windowHandle()
                # Native movement also works on Wayland, where direct window
                # positioning is restricted. Other backends can use the fallback.
                if window is None or not window.startSystemMove():
                    self._drag_offset = event.globalPosition().toPoint() - self.pos()
                return True
            if event.type() == QEvent.MouseMove and self._drag_offset is not None:
                self.move(event.globalPosition().toPoint() - self._drag_offset)
                return True
            if event.type() == QEvent.MouseButtonRelease and event.button() == Qt.LeftButton:
                self._drag_offset = None
                return True
        return super().eventFilter(watched, event)
