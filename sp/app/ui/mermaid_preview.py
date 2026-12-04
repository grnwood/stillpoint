"""Native Mermaid previews and vector exports for the displayed revision."""
from __future__ import annotations

import threading
from dataclasses import dataclass

from PySide6.QtCore import QObject, Signal, Slot
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QMessageBox


@dataclass(frozen=True)
class MermaidPreviewSource:
    text: str
    theme: str
    svg_background: str | None

    def render_svg(self, renderer) -> str:
        result = renderer.render_svg(
            self.text, theme=self.theme, background_color=self.svg_background,
            normalize_for_qtsvg=False,
        )
        if result.success and result.svg_content:
            return result.svg_content
        raise ValueError(_render_error(result))

    def render_preview(self, renderer, png_background: str):
        """Return CLI pixels and their export source, or the SVG fallback."""
        result = renderer.render_png(self.text, theme=self.theme, background_color=png_background, scale=2.0)
        if result.success and result.png_bytes:
            image = QImage.fromData(result.png_bytes, "PNG")
            if not image.isNull():
                return image, self
        try:
            return QImage(), self.render_svg(renderer)
        except ValueError as exc:
            if not result.success:
                raise ValueError(_render_error(result)) from exc
            raise


def _render_error(result) -> str:
    details = result.error_message or "Mermaid render failed"
    if result.stderr and result.stderr != details:
        details += f"\n\nDetails:\n{result.stderr}"
    return details


class MermaidSvgExport(QObject):
    """Coalesce vector requests and deliver them on the owning widget's thread."""
    finished = Signal(str, str)

    def __init__(self, parent, source: MermaidPreviewSource, renderer):
        super().__init__(parent)
        self.source = source
        self.renderer = renderer
        self._callbacks = []
        self._svg = ""
        self._cancelled = False
        self.finished.connect(self._deliver)

    def request(self, callback):
        if self._cancelled:
            return
        if self._svg:
            callback(self._svg)
            return
        if self._callbacks:
            if callback not in self._callbacks:
                self._callbacks.append(callback)
            return
        self._callbacks.append(callback)
        status_bar = getattr(self.parent().window(), "statusBar", None)
        if status_bar is not None:
            status_bar().showMessage("Preparing Mermaid SVG…", 3000)
        threading.Thread(target=self._render, daemon=True).start()

    def _render(self):
        try:
            svg, error = self.source.render_svg(self.renderer), ""
        except Exception as exc:
            svg, error = "", str(exc)
        try:
            self.finished.emit(svg, error)
        except RuntimeError:
            pass  # The preview was closed while the CLI was running.

    @Slot(str, str)
    def _deliver(self, svg, error):
        callbacks, self._callbacks = self._callbacks, []
        if self._cancelled:
            return
        if error:
            QMessageBox.warning(self.parent(), "SVG export failed", error)
            return
        self._svg = svg
        for callback in callbacks:
            if not self._cancelled:
                callback(svg)

    def cancel(self):
        self._cancelled = True
        self._callbacks.clear()
