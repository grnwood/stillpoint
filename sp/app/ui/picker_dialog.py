"""Shared terminal-style chrome for small navigation and editing pickers."""
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QFont, QFontDatabase, QFontInfo, QPalette
from PySide6.QtWidgets import QDialog, QLabel, QVBoxLayout

from .screen_positioning import clamp_popup_top_left, popup_available_geometry
from .task_inspector_style import task_inspector_colors


class PickerDialog(QDialog):
    """A modal-compatible popup with theme colors and an in-content title."""

    picker_width_fraction = 0.0
    picker_font_scale = 1.0

    def __init__(self, parent=None):
        super().__init__(parent, Qt.Popup | Qt.FramelessWindowHint | Qt.NoDropShadowWindowHint)
        self.setObjectName("hackerPickerDialog")
        font = QFontDatabase.systemFont(QFontDatabase.FixedFont)
        if not QFontInfo(font).fixedPitch():
            families = QFontDatabase.families()
            for family in ("Menlo", "Consolas", "DejaVu Sans Mono", "Liberation Mono", "Courier New"):
                if family in families:
                    font = QFont(family, max(10, font.pointSize()))
                    break
        if self.picker_font_scale != 1.0:
            if font.pointSizeF() > 0:
                font.setPointSizeF(font.pointSizeF() * self.picker_font_scale)
            elif font.pixelSize() > 0:
                font.setPixelSize(max(1, round(font.pixelSize() * self.picker_font_scale)))
        self.setFont(font)
        colors = task_inspector_colors(parent or self)
        palette = self.palette()
        for role, color in ((QPalette.Window, colors.BACKGROUND), (QPalette.Base, colors.SURFACE),
                            (QPalette.Text, colors.TEXT), (QPalette.WindowText, colors.TEXT),
                            (QPalette.Button, colors.SURFACE), (QPalette.ButtonText, colors.TEXT),
                            (QPalette.Highlight, colors.ACCENT), (QPalette.HighlightedText, colors.ON_ACCENT)):
            palette.setColor(role, QColor(color))
        self.setPalette(palette)
        self.setStyleSheet(
            f"QDialog#hackerPickerDialog {{ background: {colors.BACKGROUND}; "
            f"border: 1px solid {colors.DIVIDER}; border-radius: 6px; }}"
        )
        self.picker_header = QLabel(self)
        self.picker_header.setObjectName("pickerHeader")
        self.picker_header.setTextFormat(Qt.PlainText)
        self.picker_header.setWordWrap(True)
        self.picker_header.setStyleSheet(
            f"color: {colors.ACCENT}; font-weight: bold; padding: 4px 0;"
        )
        self.picker_header.hide()
        self.windowTitleChanged.connect(self._update_picker_title)
        self._header_added = False

    def _update_picker_title(self, title):
        self.picker_header.setText("▸ " + title.upper())

    def showEvent(self, event):
        # Subclasses build their own layouts and may override the title (Move
        # To is one example), so attach the shared header just before showing.
        layout = self.layout()
        if not self._header_added and isinstance(layout, QVBoxLayout):
            layout.insertWidget(0, self.picker_header)
            layout.setContentsMargins(16, 14, 16, 14)
            self.picker_header.show()
            self._header_added = True
        parent = self.parentWidget()
        center = parent.mapToGlobal(parent.rect().center()) if parent else None
        available = popup_available_geometry(anchor=center, parent=parent)
        if self.picker_width_fraction:
            reference_width = parent.window().width() if parent else available.width()
            self.setMinimumWidth(min(available.width(), int(reference_width * self.picker_width_fraction + 0.999)))
        self.resize(min(self.width(), available.width()), min(self.height(), available.height()))
        if not self.testAttribute(Qt.WA_Moved):
            center = center or available.center()
            self.move(center - self.rect().center())
        self.move(clamp_popup_top_left(self.pos(), self.size(), available))
        super().showEvent(event)
