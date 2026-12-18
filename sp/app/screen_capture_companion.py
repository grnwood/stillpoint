"""Region capture in an isolated process; the owner freezes and saves images."""
from PySide6.QtCore import QTimer, QRect
from PySide6.QtGui import QGuiApplication, QPixmap
from PySide6.QtWidgets import QApplication

from .quick_capture_companion import QuickCaptureCompanion, QuickCaptureHost, unpack


class ScreenCaptureCompanion(QuickCaptureCompanion):
    def __init__(self, parent, desktop, geometry, save_image, restore_focus):
        from . import config
        state = dict(desktop=desktop.toImage(), dpr=desktop.devicePixelRatio(),
                     geometry=[geometry.x(), geometry.y(), geometry.width(), geometry.height()],
                     writable=save_image is not None, active_vault=config.get_active_vault())
        window = parent.window()
        owner = getattr(window, "_stillpoint_owner", window)
        super().__init__(owner, state, capture=lambda: None, undo=lambda: None,
                         open_capture=lambda: None, select_vault=lambda: None, _kind="screen_capture")
        self.callbacks = dict(save=save_image, copy=self._copy_image)
        self._restore_focus = restore_focus
        self.process.started.connect(self._remember_process)

    @staticmethod
    def _copy_image(image):
        # Keep clipboard ownership in the long-lived owner on X11 as well.
        QApplication.clipboard().setImage(image)
        return True

    def _remember_process(self):
        allow = getattr(self._restore_focus, "allow_process", None)
        if allow is not None:
            allow(int(self.process.processId()))

    def raise_(self):
        pass

    def activateWindow(self):
        self.present()

    def _process_finished(self, *args):
        if self._exited:
            return
        restore, self._restore_focus = self._restore_focus, None
        super()._process_finished(*args)
        if restore is not None:
            QTimer.singleShot(50, restore)


class ScreenCaptureHost(QuickCaptureHost):
    def message(self, message):
        kind = message.get("type")
        if kind == "close":
            if self.window is not None:
                self.window.close()
            else:
                self.app.quit()
        elif kind == "present" and self.window is not None:
            self.window.show()
            self.window.raise_()
            self.window.activateWindow()
        else:
            super().message(message)

    def _image_request(self, action, image):
        result = self.request(action, image)
        if isinstance(result, dict) and result.get("ok") is False:
            raise RuntimeError(result.get("error", "Capture could not be saved."))
        return result

    def build(self, state):
        from .ui.screen_capture import ScreenCaptureOverlay
        from .ui.diagram_editor_icons import configure_diagram_editor_application
        from .ui.quick_capture_overlay import _activate_capture_application
        from .ui.theme import apply_qt_palette
        from . import config
        if state.get("active_vault"):
            self._vault_context = config.push_active_vault_context(state["active_vault"])
        apply_qt_palette(self.app)
        configure_diagram_editor_application(self.app, "screen_capture")
        desktop = QPixmap.fromImage(state["desktop"])
        desktop.setDevicePixelRatio(state["dpr"])
        geometry = QRect(*state["geometry"])
        self.window = ScreenCaptureOverlay(desktop, geometry,
            (lambda image: self._image_request("save", image)) if state["writable"] else None)
        self.window._copy_capture_image = lambda image: self._image_request("copy", image)
        # Native dialogs can postpone deferred widget deletion. Finish the
        # helper when the capture closes, rather than waiting for destruction.
        self.window.captureClosed.connect(self._closed)
        screen = QGuiApplication.screenAt(geometry.center())
        if screen is not None:
            self.window.setScreen(screen)
            self.window.setGeometry(geometry)
        self.window.show()
        self.window.raise_()
        self.window.activateWindow()
        _activate_capture_application()
        self.channel.send(dict(type="ready"))
