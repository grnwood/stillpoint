"""Trackpad month paging is deliberate, bounded to one month, and calendar-only."""
import pytest
from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtGui import QWheelEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from sp.app import config
from sp.app.ui.calendar_panel import CalendarPanel


@pytest.fixture
def panel(qtbot, tmp_path, monkeypatch):
    monkeypatch.setattr(config, "GLOBAL_CONFIG", tmp_path / "preferences.json")
    widget = CalendarPanel()
    qtbot.addWidget(widget)
    widget.calendar.setCurrentPage(2026, 12)
    return widget


def wheel(target, *, pixels=(0, 0), angles=(0, 0), phase=Qt.ScrollUpdate,
          modifiers=Qt.NoModifier, inverted=False):
    point = QPoint(20, 20)
    event = QWheelEvent(QPointF(point), QPointF(target.mapToGlobal(point)),
                        QPoint(*pixels), QPoint(*angles), Qt.NoButton, modifiers, phase, inverted)
    QApplication.sendEvent(target, event)
    return event


def month(panel):
    return panel.calendar.yearShown(), panel.calendar.monthShown()


@pytest.mark.parametrize("direction,expected", [(-1, (2027, 1)), (1, (2026, 11))])
@pytest.mark.parametrize("surface", ["calendar", "view", "viewport"])
def test_horizontal_swipe_changes_one_month_without_activating_a_page(panel, direction, expected, surface):
    target = {"calendar": panel.calendar, "view": panel.calendar_view,
              "viewport": panel.calendar_view.viewport()}[surface]
    activated = []
    panel.dateActivated.connect(lambda *args: activated.append(args))
    panel.pageActivated.connect(activated.append)
    selected = panel.calendar.selectedDate()
    wheel(target, phase=Qt.ScrollBegin)
    for _ in range(8):
        wheel(target, pixels=(direction * 25, 2))
    assert month(panel) == expected
    assert panel.calendar.selectedDate() == selected
    assert activated == []


def test_momentum_never_advances_months_and_next_gesture_still_works(panel):
    target = panel.calendar_view.viewport()
    wheel(target, phase=Qt.ScrollBegin)
    wheel(target, pixels=(-70, 0))
    for _ in range(5):
        wheel(target, pixels=(-200, 0), phase=Qt.ScrollMomentum)
    wheel(target, phase=Qt.ScrollEnd)
    wheel(target, pixels=(-300, 0), phase=Qt.ScrollMomentum)
    assert month(panel) == (2027, 1)
    wheel(target, phase=Qt.ScrollBegin)
    wheel(target, pixels=(70, 0))
    assert month(panel) == (2026, 12)


def test_small_motion_and_vertical_gestures_do_not_change_months(panel):
    target = panel.calendar_view.viewport()
    wheel(target, phase=Qt.ScrollBegin)
    wheel(target, pixels=(-15, 0))
    wheel(target, pixels=(15, 0))
    wheel(target, phase=Qt.ScrollEnd)
    assert month(panel) == (2026, 12)
    wheel(target, phase=Qt.ScrollBegin)
    wheel(target, pixels=(2, 40), angles=(0, 120))
    wheel(target, pixels=(100, 40), angles=(0, 120))
    wheel(target, phase=Qt.ScrollEnd)
    assert month(panel) == (2026, 12)


def test_angle_only_touchpad_events_work_without_pixels(panel):
    target = panel.calendar_view.viewport()
    wheel(target, phase=Qt.ScrollBegin)
    wheel(target, angles=(-50, 0))
    assert month(panel) == (2026, 12)
    wheel(target, angles=(-70, 0))
    assert month(panel) == (2027, 1)


def test_phaseless_trackpads_use_idle_gap_to_start_a_new_swipe(panel):
    target = panel.calendar_view.viewport()
    wheel(target, pixels=(-70, 0), phase=Qt.NoScrollPhase)
    wheel(target, pixels=(-70, 0), phase=Qt.NoScrollPhase)
    assert month(panel) == (2027, 1)
    QTest.qWait(280)
    wheel(target, pixels=(-70, 0), phase=Qt.NoScrollPhase)
    assert month(panel) == (2027, 2)


def test_mouse_wheel_keeps_native_month_navigation(panel):
    wheel(panel.calendar_view.viewport(), angles=(0, -120), phase=Qt.NoScrollPhase)
    assert month(panel) == (2027, 1)


def test_task_list_and_reference_calendars_cannot_swipe_the_main_month(panel):
    panel.resize(1400, 900)
    QTest.qWait(30)
    for target in (panel.tasks_due_list.viewport(), panel.prev_calendar, panel.next_calendar):
        wheel(target, phase=Qt.ScrollBegin)
        wheel(target, pixels=(-100, 0))
        wheel(target, phase=Qt.ScrollEnd)
    assert month(panel) == (2026, 12)


def test_primary_modifier_zoom_keeps_working(panel):
    old_size = panel._font_size
    wheel(panel.calendar, pixels=(0, 80), modifiers=Qt.ControlModifier)
    assert panel._font_size > old_size
    assert month(panel) == (2026, 12)
