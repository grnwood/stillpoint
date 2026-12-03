from __future__ import annotations

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QScrollArea

from sp.app.ui.plantuml_editor_window import ZoomablePreviewLabel


@pytest.fixture
def preview(qtbot):
    area = QScrollArea()
    label = ZoomablePreviewLabel()
    label.resize(1000, 1000)
    area.setWidget(label)
    area.setFocusProxy(label)
    area.resize(200, 200)
    qtbot.addWidget(area)
    area.show()
    area.horizontalScrollBar().setValue(200)
    area.verticalScrollBar().setValue(200)
    return area, label


@pytest.mark.parametrize('key,position', [
    (Qt.Key_Left, (160, 200)), (Qt.Key_H, (160, 200)),
    (Qt.Key_Right, (240, 200)), (Qt.Key_L, (240, 200)),
    (Qt.Key_Up, (200, 160)), (Qt.Key_K, (200, 160)),
    (Qt.Key_Down, (200, 240)), (Qt.Key_J, (200, 240)),
])
def test_preview_keyboard_pans(preview, qtbot, key, position):
    area, label = preview
    QTest.keyClick(label, key)
    assert (area.horizontalScrollBar().value(), area.verticalScrollBar().value()) == position


@pytest.mark.parametrize('key,direction', [
    (Qt.Key_Up, 1), (Qt.Key_J, 1),
    (Qt.Key_Down, -1), (Qt.Key_K, -1),
])
def test_shift_vertical_keys_zoom_without_panning(preview, qtbot, key, direction):
    area, label = preview
    zooms = []
    label.zoomRequested.connect(lambda step, anchor: zooms.append((step, anchor)))
    QTest.keyClick(label, key, Qt.ShiftModifier)
    assert zooms == [(direction, None)]
    assert area.horizontalScrollBar().value() == 200
    assert area.verticalScrollBar().value() == 200


def test_preview_click_takes_keyboard_focus(preview, qtbot, qapp):
    area, label = preview
    area.activateWindow()
    QTest.mouseClick(label, Qt.LeftButton)
    qapp.processEvents()
    assert label.hasFocus()


def test_modified_navigation_does_not_pan(preview, qtbot):
    area, label = preview
    QTest.keyClick(label, Qt.Key_J, Qt.ControlModifier)
    assert area.verticalScrollBar().value() == 200
