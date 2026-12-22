"""Task menu labels and commands shared by task lists and editor windows."""

from PySide6.QtWidgets import QMenu

from .theme import apply_menu_theme
from .keyboard_shortcuts import shortcut_hint


def build_task_context_menu(parent, targets, dispatch, *, undo_available=False, redo_available=False,
                            history_available=False, history_shortcut="H", theme_anchor=None):
    menu = QMenu(parent)
    apply_menu_theme(menu, theme_anchor if theme_anchor is not None else parent)

    def add(label, command):
        menu.addAction(label).triggered.connect(lambda checked=False: dispatch(command))

    if any((target.get("task") or {}).get("status") != "done" for target in targets):
        add("Mark Complete", "complete")
    if any((target.get("task") or {}).get("status") == "done" for target in targets):
        add("Reopen Task", "reopen")
    menu.addSeparator()
    for label, command in (
        ("New task", "new"), ("Edit Task… (E)", "edit"), ("Set Due Date… (D)", "due"),
        ("Set Start Date… (S)", "start"), ("Edit Tags… (T)", "tags"),
        ("Remove Task Indicators (R)", "remove_indicators"),
        ("Delete Task…", "delete"),
    ):
        add(label, command)
    if undo_available or redo_available or history_available:
        menu.addSeparator()
    if undo_available:
        add(shortcut_hint("Undo Last Change (Ctrl+Z)"), "undo")
    if redo_available:
        add(shortcut_hint("Redo Last Change (Ctrl+Y)"), "redo")
    if history_available:
        add(f"Task Edit History ({history_shortcut})", "history")
    return menu
