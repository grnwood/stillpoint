"""Theme and vault-accent colors shared by task inspection and editing."""
from dataclasses import dataclass

from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import QApplication

from sp.app import config
from .theme import chrome_colors, theme_color
from .path_utils import path_to_colon


def task_source_location(task):
    page = path_to_colon(str(task.get("path") or ""))
    source = f":{page.lstrip(':')}" if page else "—"
    return source + (f" · line {task['line']}" if task.get("line") else "")


@dataclass(frozen=True)
class TaskInspectorColors:
    BACKGROUND: str
    SURFACE: str
    DIVIDER: str
    ACCENT: str
    TITLE: str
    LABEL: str
    TEXT: str
    MUTED: str
    ERROR: str
    ON_ACCENT: str


def task_inspector_colors(source=None, accent_color=None):
    accent = QColor(accent_color or "")
    parent = source
    while not accent.isValid() and parent is not None:
        accent = QColor(getattr(parent, "_vault_accent_color", None) or "")
        parent = parent.parentWidget() if hasattr(parent, "parentWidget") else None
    if not accent.isValid():
        accent = QColor(config.load_vault_accent_color() or "")
    colors = chrome_colors(source, accent if accent.isValid() else None)
    background, text = QColor(colors["window"]), QColor(colors["text"])
    muted = QColor(*(round(text.getRgb()[i] * .65 + background.getRgb()[i] * .35) for i in range(3)))
    accent = QColor(colors["accent"])
    brightness = accent.red() * .299 + accent.green() * .587 + accent.blue() * .114
    error = theme_color("ui.task_inspector.error", "#b91c1c" if background.lightness() >= 128 else "#ffb4a9")
    return TaskInspectorColors(
        colors["window"], colors["base"], colors["border"], accent.name(),
        accent.name(), accent.name(), colors["text"], muted.name(), error.name(),
        "#111111" if brightness >= 150 else "#ffffff",
    )


def task_label_color():
    """Use the editor link color for task inspector headings and field labels."""
    app = QApplication.instance()
    light = app is not None and app.palette().color(QPalette.Base).lightness() >= 128
    return theme_color("markdown_editor.syntax.link", "#2563eb" if light else "#4fa3ff").name()


def task_checkbox_color(background):
    light = QColor(background).lightness() >= 128
    return theme_color("markdown_editor.syntax.checkbox", "#374151" if light else "#c8c8c8").name()
