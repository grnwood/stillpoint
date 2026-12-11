"""An independent macOS image editor, with saves bridged to its source owner."""
from pathlib import Path

from PySide6.QtCore import QProcess, Signal
from PySide6.QtGui import QGuiApplication, QImageReader
from PySide6.QtWidgets import QApplication, QMessageBox, QWidget

from .quick_capture_companion import QuickCaptureCompanion, QuickCaptureHost


class ImageEditorCompanion(QuickCaptureCompanion):
    saved = Signal(str)

    def __init__(self, path, owner, *, read_only=False, save_callback=None,
                 vault_root=None, source_path=None):
        from . import config

        self.path = Path(path).resolve()
        reader = QImageReader(str(self.path))
        if not reader.canRead():
            raise OSError(reader.errorString() or "Could not load this image.")
        self._source_file = self.path
        self._save_callback = save_callback
        screen = owner.screen() if isinstance(owner, QWidget) else QGuiApplication.primaryScreen()
        state = dict(path=str(self.path), read_only=read_only, remote_save=save_callback is not None,
                     vault_root=str(vault_root) if vault_root else None, source_path=source_path,
                     active_vault=config.get_active_vault(), screen=screen.name() if screen else None)
        super().__init__(owner, state, capture=lambda: None, undo=lambda: None,
                         open_capture=lambda: None, select_vault=lambda: None, _kind="image")
        self._label = "Image editor"
        self.callbacks = dict(save=self._save_original, copy=self._copy_image)

    def _save_original(self, image, image_format):
        if self.state["read_only"] or self._save_callback is None:
            raise RuntimeError("The original image cannot be saved from this editor.")
        self._save_callback(image, self._source_file, image_format)
        return {"ok": True}

    @staticmethod
    def _copy_image(image):
        # Retain clipboard ownership in the long-lived process after closing.
        QApplication.clipboard().setImage(image)
        return {"ok": True}

    def _message(self, message):
        if message.get("type") == "saved":
            from .ui.image_editor_window import refresh_open_image_resources

            self.path = Path(message["path"]).resolve()
            refresh_open_image_resources(self.path)
            self.saved.emit(str(self.path))
        elif message.get("type") == "close_cancelled":
            self._closing = False
            self.owner.setProperty("_sp_closing", False)
        else:
            super()._message(message)

    def _process_finished(self, *args):
        if self.channel is not None:
            self.channel.read()
        super()._process_finished(*args)

    def _process_error(self, error):
        if error == QProcess.FailedToStart:
            self._show_error(f"Image editor could not start: {self.process.errorString()}")
            self._process_finished()

    def _startup_timeout(self):
        self._show_error("Image editor did not finish starting. Please try again.")
        self.process.kill()

    def _show_error(self, text):
        QMessageBox.warning(self.owner if isinstance(self.owner, QWidget) else None,
                            "Image editor unavailable", text)


class ImageEditorHost(QuickCaptureHost):
    def build(self, state):
        from . import config
        from .ui.diagram_editor_icons import configure_diagram_editor_application
        from .ui.image_editor_window import ImageEditorWindow, get_image_editor_icon
        from .ui.theme import apply_qt_palette

        if state.get("active_vault"):
            self._vault_context = config.push_active_vault_context(state["active_vault"])
        apply_qt_palette(self.app)
        configure_diagram_editor_application(self.app, "image")
        self.app.setWindowIcon(get_image_editor_icon())
        callback = (lambda image, path, image_format: self._image_request("save", image, image_format)
                    ) if state["remote_save"] else None
        self.window = ImageEditorWindow(state["path"], read_only=state["read_only"],
                                        save_callback=callback, vault_root=state.get("vault_root"),
                                        source_path=state.get("source_path"))
        self.window.canvas._copy_capture_image = lambda image: self._image_request("copy", image)
        self.window.saved.connect(lambda path: self.channel.send(dict(type="saved", path=path)))
        self.window.closeCancelled.connect(lambda: self.channel.send(dict(type="close_cancelled")))
        self.window.destroyed.connect(self._closed)
        screen = next((s for s in self.app.screens() if s.name() == state.get("screen")), None)
        if screen is not None:
            self.window.setScreen(screen)
            bounds = screen.availableGeometry()
            self.window.resize(min(self.window.width(), bounds.width()), min(self.window.height(), bounds.height()))
            self.window.move(bounds.center() - self.window.rect().center())
        self._present()
        self.channel.send(dict(type="ready"))

    def _image_request(self, action, *args):
        result = self.request(action, *args)
        if not isinstance(result, dict) or result.get("ok") is not True:
            raise RuntimeError(result.get("error", "Image editor did not receive a reply.")
                               if isinstance(result, dict) else "Image editor did not receive a reply.")
        return result

    def _present(self):
        from .ui.application_activation import activate_application

        self.window.showNormal()
        self.window.raise_()
        self.window.activateWindow()
        activate_application()

    def message(self, message):
        if message.get("type") == "present" and self.window is not None:
            self._present()
        elif message.get("type") == "close":
            if self.window is not None:
                self.window.close()
            else:
                self.app.quit()
        else:
            super().message(message)
