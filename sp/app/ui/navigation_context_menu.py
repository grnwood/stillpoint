"""Compact navigation controls shared by editor and reading menus."""

from PySide6.QtCore import QSize
from PySide6.QtWidgets import QHBoxLayout, QSizePolicy, QToolButton, QWidget, QWidgetAction


def build_navigation_context_row(menu, entries):
    """Build an icon row from (icon, label, callback) entries."""
    container = QWidget()
    layout = QHBoxLayout(container)
    layout.setContentsMargins(10, 6, 10, 6)
    layout.setSpacing(12)
    for icon, label, callback in entries:
        button = QToolButton(container)
        button.setIcon(icon)
        button.setToolTip(label)
        button.setAccessibleName(label)
        button.setAutoRaise(True)
        button.setIconSize(QSize(18, 18))
        button.setEnabled(callable(callback))
        if callable(callback):
            def navigate(checked=False, handler=callback):
                menu.close()
                handler()
            button.clicked.connect(navigate)
        button.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        layout.addWidget(button, 1)
    action = QWidgetAction(menu)
    action.setDefaultWidget(container)
    return action
