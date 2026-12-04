from __future__ import annotations

import pytest

from PySide6.QtCore import QDate, QPoint, QPointF, Qt
from PySide6.QtGui import QColor, QWheelEvent, QContextMenuEvent
from PySide6.QtWidgets import QApplication, QMainWindow, QMenu, QToolButton
from PySide6.QtTest import QTest

import sp.app.ui.link_navigator_panel as link_nav
import sp.app.ui.ai_chat_panel as ai_chat_nav
import sp.app.ui.calendar_panel as calendar_nav
from sp.app.ui.ai_chat_panel import AIChatPanel
from sp.app.ui.calendar_panel import CalendarPanel
from sp.app.ui.link_navigator_panel import GalaxyGraphView, LinkNavigatorPanel, _NodeData
from sp.app.ui.tabbed_right_panel import TabbedRightPanel


def _wheel_event(*, pixel_x: int = 0, pixel_y: int = 0, angle_y: int = 0, modifiers=Qt.NoModifier) -> QWheelEvent:
    return QWheelEvent(
        QPointF(10, 10),
        QPointF(10, 10),
        QPoint(pixel_x, pixel_y),
        QPoint(0, angle_y),
        Qt.NoButton,
        modifiers,
        Qt.NoScrollPhase,
        False,
    )


def test_link_graph_keyboard_navigation_and_activation(qtbot, qapp) -> None:
    view = GalaxyGraphView()
    qtbot.addWidget(view)
    activated: list[tuple[str, bool]] = []
    view.nodeActivated.connect(lambda path, keep_focus: activated.append((path, keep_focus)))

    view.set_graph(
        "/Center/Center.md",
        [
            _NodeData("/Center/Center.md", "Center", 2),
            _NodeData("/Left/Left.md", "Left", 1),
            _NodeData("/Right/Right.md", "Right", 1),
            _NodeData("/Down/Down.md", "Down", 1),
        ],
        [
            ("/Center/Center.md", "/Right/Right.md"),
            ("/Center/Center.md", "/Down/Down.md"),
        ],
    )
    view._nodes["/Center/Center.md"].setPos(QPointF(0, 0))
    view._nodes["/Left/Left.md"].setPos(QPointF(-100, 0))
    view._nodes["/Right/Right.md"].setPos(QPointF(100, 0))
    view._nodes["/Down/Down.md"].setPos(QPointF(0, 100))
    view._base_positions = {path: QPointF(node.pos()) for path, node in view._nodes.items()}
    view._set_selected_path("/Center/Center.md")
    view.setFocus(Qt.OtherFocusReason)
    qapp.processEvents()

    QTest.keyClick(view, Qt.Key_L)
    assert view._selected_path == "/Right/Right.md"
    right_edge = next(edge for edge in view._edges if edge.target.data.path == "/Right/Right.md")
    assert right_edge.pen().color() == right_edge._active_pen.color()

    QTest.keyClick(view, Qt.Key_H)
    assert view._selected_path == "/Center/Center.md"

    QTest.keyClick(view, Qt.Key_J)
    assert view._selected_path == "/Down/Down.md"

    QTest.keyClick(view, Qt.Key_Return)
    assert activated == [("/Down/Down.md", False)]

    QTest.keyClick(view, Qt.Key_Return, Qt.ShiftModifier)
    assert activated[-1] == ("/Down/Down.md", True)


def test_link_graph_shift_click_preserves_focus_flag(qtbot, qapp) -> None:
    view = GalaxyGraphView()
    qtbot.addWidget(view)
    activated: list[tuple[str, bool]] = []
    view.nodeActivated.connect(lambda path, keep_focus: activated.append((path, keep_focus)))

    view.resize(420, 320)
    view.set_graph(
        "/Center/Center.md",
        [
            _NodeData("/Center/Center.md", "Center", 1),
            _NodeData("/Target/Target.md", "Target", 1),
        ],
        [("/Center/Center.md", "/Target/Target.md")],
    )
    view.show()
    qapp.processEvents()

    target = view._nodes["/Target/Target.md"]
    click_pos = view.mapFromScene(target.scenePos() + QPointF(target.radius * 0.7, 0))
    assert view.itemAt(click_pos) is target

    QTest.mouseClick(view.viewport(), Qt.LeftButton, pos=click_pos)
    QTest.mouseClick(view.viewport(), Qt.LeftButton, Qt.ShiftModifier, pos=click_pos)

    assert activated == [
        ("/Target/Target.md", False),
        ("/Target/Target.md", True),
    ]


def test_link_graph_hover_leave_is_debounced(qtbot, qapp) -> None:
    view = GalaxyGraphView()
    qtbot.addWidget(view)

    view.set_graph(
        "/Center/Center.md",
        [
            _NodeData("/Center/Center.md", "Center", 1),
            _NodeData("/Target/Target.md", "Target", 1),
        ],
        [("/Center/Center.md", "/Target/Target.md")],
    )

    view._on_hover_enter("/Target/Target.md")
    view._on_hover_leave("/Target/Target.md")
    assert view._hover_path == "/Target/Target.md"

    QTest.qWait(30)
    view._on_hover_enter("/Target/Target.md")
    QTest.qWait(120)

    assert view._hover_path == "/Target/Target.md"

    view._on_hover_leave("/Target/Target.md")
    QTest.qWait(120)

    assert view._hover_path is None


def test_focus_link_tab_refreshes_and_focuses_graph(qtbot, qapp, monkeypatch) -> None:
    panel = TabbedRightPanel(enable_tasks=False, enable_calendar=False, enable_map=False)
    qtbot.addWidget(panel)
    assert panel.link_panel is not None

    refreshed: list[str | None] = []
    monkeypatch.setattr(panel.link_panel, "set_page", lambda path: setattr(panel.link_panel, "current_page", path))
    monkeypatch.setattr(panel.link_panel, "refresh", lambda path=None, **_kwargs: refreshed.append(path))

    panel.focus_link_tab("/PageA/PageA.md")
    qapp.processEvents()

    assert refreshed[-1] == "/PageA/PageA.md"
    assert qapp.focusWidget() is panel.link_panel.graph_view


def test_link_panel_activation_focus_modes(main_window, monkeypatch, qtbot) -> None:
    opened: list[str] = []
    focused: list[str] = []
    refreshed: list[str] = []
    focused_link_tab: list[str] = []

    monkeypatch.setattr(main_window, "_open_file", lambda path, *args, **kwargs: opened.append(path))
    monkeypatch.setattr(main_window, "_apply_navigation_focus", lambda target: focused.append(target))
    monkeypatch.setattr(main_window.right_panel, "refresh_links", lambda path=None: refreshed.append(path))
    monkeypatch.setattr(main_window.right_panel, "focus_link_tab", lambda path=None: focused_link_tab.append(path))

    main_window._open_link_from_panel("/PageA/PageA.md", keep_focus=False)
    main_window._open_link_from_panel("/PageB/PageB.md", keep_focus=True)

    assert opened == ["/PageA/PageA.md", "/PageB/PageB.md"]
    assert refreshed == ["/PageA/PageA.md"]
    assert focused_link_tab == ["/PageB/PageB.md"]
    assert focused == ["editor", "navigator"]

    window = QMainWindow()
    panel = LinkNavigatorPanel(window)
    window.setCentralWidget(panel)
    qtbot.addWidget(window)
    detached_pages, graph_focus, raised = [], [], []
    monkeypatch.setattr(panel, "set_page", detached_pages.append)
    monkeypatch.setattr(panel.graph_view, "setFocus", lambda *args: graph_focus.append(True))
    monkeypatch.setattr(main_window, "raise_", lambda: raised.append("raised"))
    monkeypatch.setattr(main_window, "activateWindow", lambda: raised.append("activated"))
    panel.pageActivated.connect(main_window._open_link_from_panel)
    panel.pageActivated.emit("/PageC/PageC.md", False)
    assert opened[-1] == "/PageC/PageC.md"
    assert detached_pages == ["/PageC/PageC.md"]
    assert graph_focus == [True]
    assert focused == ["editor", "navigator"]
    assert raised == []


def test_link_navigator_context_menu_uses_readable_colors(qtbot) -> None:
    panel = LinkNavigatorPanel()
    qtbot.addWidget(panel)

    menu = QMenu(panel)
    panel._apply_link_menu_theme(menu)

    style = menu.styleSheet().lower()
    assert "qmenu::item:selected" in style
    assert "color:" in style
    assert "background:" in style


def test_link_graph_blank_left_click_does_not_request_menu_and_middle_click_pans(qtbot, qapp) -> None:
    view = GalaxyGraphView()
    qtbot.addWidget(view)
    requested: list[QPoint] = []
    view.customContextMenuRequested.connect(requested.append)

    view.resize(320, 240)
    view.show()
    qapp.processEvents()

    QTest.mouseClick(view.viewport(), Qt.LeftButton, pos=QPoint(4, 4))
    assert requested == []

    QTest.mousePress(view.viewport(), Qt.RightButton, pos=QPoint(10, 10))
    assert view._is_panning is False
    QTest.mouseRelease(view.viewport(), Qt.RightButton, pos=QPoint(10, 10))
    assert view._is_panning is False
    QTest.mousePress(view.viewport(), Qt.MiddleButton, pos=QPoint(10, 10))
    assert view._is_panning is True
    QTest.mouseRelease(view.viewport(), Qt.MiddleButton, pos=QPoint(10, 10))
    assert view._is_panning is False


@pytest.mark.parametrize("detached", [False, True])
@pytest.mark.parametrize("raw", [False, True])
def test_link_menu_is_right_click_only_with_four_navigation_icons(qtbot, qapp, monkeypatch, detached, raw):
    if detached:
        window = QMainWindow()
        qtbot.addWidget(window)
        panel = LinkNavigatorPanel(window)
        window.setCentralWidget(panel)
    else:
        right = TabbedRightPanel(enable_tasks=False, enable_calendar=False, enable_map=False)
        qtbot.addWidget(right)
        panel = right.link_panel
        right.tabs.setCurrentWidget(panel)
    panel.resize(500, 400)
    view = panel.raw_view if raw else panel.graph_view
    panel.graph_view.setVisible(not raw)
    panel.raw_view.setVisible(raw)
    menus = []
    class CapturedMenu(QMenu):
        def exec(self, *args):
            menus.append(self)
    monkeypatch.setattr(link_nav, "QMenu", CapturedMenu)
    qapp.processEvents()
    point = QPoint(5, 5)
    QTest.mouseClick(view.viewport(), Qt.LeftButton, pos=point)
    assert menus == []
    event = QContextMenuEvent(QContextMenuEvent.Mouse, point, view.viewport().mapToGlobal(point))
    QApplication.sendEvent(view.viewport(), event)
    assert len(menus) == 1
    calls = []
    for name, signal in (("Back", panel.backRequested), ("Forward", panel.forwardRequested),
                         ("Up", panel.upRequested), ("Down", panel.downRequested)):
        signal.connect(lambda name=name: calls.append(name))
        button = menus[0].findChild(QToolButton, f"linkNavigate{name}")
        assert button is not None and not button.icon().isNull()
        button.click()
    assert calls == ["Back", "Forward", "Up", "Down"]


def test_right_panel_forwards_link_hierarchy_navigation(qtbot):
    panel = TabbedRightPanel(enable_tasks=False, enable_calendar=False, enable_map=False)
    qtbot.addWidget(panel)
    calls = []
    panel.linkUpRequested.connect(lambda: calls.append("up"))
    panel.linkDownRequested.connect(lambda: calls.append("down"))
    panel.link_panel.upRequested.emit()
    panel.link_panel.downRequested.emit()
    assert calls == ["up", "down"]


def test_detached_link_navigator_wires_all_navigation_commands(qtbot, monkeypatch):
    from types import SimpleNamespace
    from sp.app.ui.main_window import MainWindow
    from sp.app import link_navigator_companion
    from PySide6.QtCore import QObject, Signal
    calls = []
    class Companion(QObject):
        finished = Signal()
        def __init__(self, owner):
            super().__init__()
            self._finished = False
        def present(self): calls.append("present")
        def set_page(self, path): calls.append(path)
    monkeypatch.setattr(link_navigator_companion, "LinkNavigatorCompanion", Companion)
    monkeypatch.setattr(link_nav.config, "has_active_vault", lambda: True)
    dummy = SimpleNamespace(
        _feature_link_navigator_enabled=True, current_path="/Page.md",
        _detached_link_panels=[],
        _remove_detached_link_panel=lambda panel: None,
    )
    MainWindow._open_link_panel_window(dummy)
    MainWindow._open_link_panel_window(dummy)
    assert calls == ["present", "/Page.md", "present"]
    assert len(dummy._detached_link_panels) == 1


@pytest.mark.parametrize("precision", [False, True])
def test_link_graph_plain_scroll_zooms(qtbot, qapp, precision) -> None:
    view = GalaxyGraphView()
    qtbot.addWidget(view)
    view.resize(240, 180)
    view.setSceneRect(0, 0, 2000, 2000)
    view.show()
    view.centerOn(1000, 1000)
    qapp.processEvents()
    pointer_scene_before = view.mapToScene(QPoint(10, 10))
    view.wheelEvent(_wheel_event(pixel_y=40 if precision else 0,
                                 angle_y=0 if precision else 120))
    pointer_scene_after = view.mapToScene(QPoint(10, 10))

    assert view._zoom == 1.1
    assert abs(pointer_scene_after.x() - pointer_scene_before.x()) <= 1.0
    assert abs(pointer_scene_after.y() - pointer_scene_before.y()) <= 1.0
    view.wheelEvent(_wheel_event(pixel_y=-40 if precision else 0,
                                 angle_y=0 if precision else -120))
    assert abs(view._zoom - 1.0) < 0.0001
    x, y = view.horizontalScrollBar().value(), view.verticalScrollBar().value()
    view.wheelEvent(_wheel_event(pixel_x=40))
    assert view.horizontalScrollBar().value() == x
    assert view.verticalScrollBar().value() == y


@pytest.mark.parametrize("modifiers,horizontal", [(Qt.ShiftModifier, True), (Qt.ControlModifier, False), (Qt.MetaModifier, False)])
@pytest.mark.parametrize("precision", [False, True])
def test_link_graph_modified_scroll_pans_one_axis(qtbot, qapp, modifiers, horizontal, precision):
    view = GalaxyGraphView()
    qtbot.addWidget(view)
    view.resize(240, 180)
    view.setSceneRect(0, 0, 2000, 2000)
    view.centerOn(1000, 1000)
    qapp.processEvents()
    x, y = view.horizontalScrollBar().value(), view.verticalScrollBar().value()
    view.wheelEvent(_wheel_event(pixel_y=40 if precision else 0,
                                 angle_y=0 if precision else 120, modifiers=modifiers))
    assert view._zoom == 1.0
    assert view.horizontalScrollBar().value() == x - (40 if horizontal else 0)
    assert view.verticalScrollBar().value() == y - (0 if horizontal else 40)


def test_shift_right_drag_pans_horizontally_without_menu(qtbot, qapp):
    view = GalaxyGraphView()
    qtbot.addWidget(view)
    view.resize(320, 240)
    view.setSceneRect(0, 0, 2000, 2000)
    view.centerOn(1000, 1000)
    qapp.processEvents()
    menus = []
    view.customContextMenuRequested.connect(menus.append)
    x, y = view.horizontalScrollBar().value(), view.verticalScrollBar().value()
    QTest.mousePress(view.viewport(), Qt.RightButton, Qt.ShiftModifier, QPoint(100, 80))
    QTest.mouseMove(view.viewport(), QPoint(125, 95))
    QTest.mouseRelease(view.viewport(), Qt.RightButton, Qt.ShiftModifier, QPoint(125, 95))
    event = QContextMenuEvent(QContextMenuEvent.Mouse, QPoint(125, 95),
                             view.viewport().mapToGlobal(QPoint(125, 95)), Qt.ShiftModifier)
    QApplication.sendEvent(view.viewport(), event)
    assert not menus
    assert view.horizontalScrollBar().value() == x - 25
    assert view.verticalScrollBar().value() == y
    assert not view._is_panning
    QTest.mouseClick(view.viewport(), Qt.RightButton, pos=QPoint(100, 80))
    QApplication.sendEvent(view.viewport(), QContextMenuEvent(QContextMenuEvent.Mouse, QPoint(100, 80),
                                                             view.viewport().mapToGlobal(QPoint(100, 80))))
    assert menus


def test_link_graph_uses_vault_accent_and_readable_active_label(qtbot) -> None:
    view = GalaxyGraphView()
    qtbot.addWidget(view)
    view.set_vault_accent_color("#f2d45c")
    view.set_graph(
        "/Center/Center.md",
        [_NodeData("/Center/Center.md", "Center", 1)],
        [],
    )

    node = view._nodes["/Center/Center.md"]
    assert node.brush().color().name().lower() == QColor("#f2d45c").name().lower()
    assert node.label_item.brush().color().name().lower() == "#111111"
    assert node.label_item.opacity() == 1.0


def test_link_graph_honors_light_theme(qtbot, monkeypatch) -> None:
    def fake_theme_value(path: str, default=None):
        values = {
            "markdown_editor.base.bg": "#ffffff",
            "markdown_editor.base.text": "#111111",
            "markdown_editor.base.selection_bg": "#2f6fed",
            "markdown_editor.base.selection_text": "#ffffff",
        }
        return values.get(path, default)

    monkeypatch.setattr(link_nav, "theme_value", fake_theme_value)
    view = GalaxyGraphView()
    qtbot.addWidget(view)
    view.set_graph(
        "/Center/Center.md",
        [
            _NodeData("/Center/Center.md", "Center", 1),
            _NodeData("/Other/Other.md", "Other", 1),
        ],
        [],
    )

    assert view._theme_colors["canvas"].name().lower() == "#ffffff"
    assert "background: #ffffff" in view.styleSheet().lower()
    other = view._nodes["/Other/Other.md"]
    assert other.label_item.brush().color().name().lower() == "#111111"


def test_link_graph_keeps_dark_theme_labels_readable(qtbot, monkeypatch) -> None:
    def fake_theme_value(path: str, default=None):
        values = {
            "markdown_editor.base.bg": "#101216",
            "markdown_editor.base.text": "#111111",
            "markdown_editor.base.selection_bg": "#2f6fed",
            "markdown_editor.base.selection_text": "#ffffff",
        }
        return values.get(path, default)

    monkeypatch.setattr(link_nav, "theme_value", fake_theme_value)
    view = GalaxyGraphView()
    qtbot.addWidget(view)
    view.set_graph(
        "/Center/Center.md",
        [
            _NodeData("/Center/Center.md", "Center", 1),
            _NodeData("/Other/Other.md", "Other", 1),
        ],
        [],
    )

    assert view._theme_colors["canvas"].name().lower() == "#101216"
    assert view._theme_colors["label"].name().lower() == "#ffffff"
    other = view._nodes["/Other/Other.md"]
    assert other.label_item.brush().color().name().lower() == "#ffffff"


def test_right_panel_forwards_vault_accent_to_link_navigator(qtbot) -> None:
    panel = TabbedRightPanel(enable_tasks=False, enable_calendar=False, enable_map=False)
    qtbot.addWidget(panel)
    assert panel.link_panel is not None

    panel.set_vault_accent_color("#37b24d")

    assert panel.link_panel._vault_accent_color == "#37b24d"
    assert panel.link_panel.graph_view._vault_accent_color == "#37b24d"


def test_right_panel_theme_refresh_updates_link_navigator_override(qtbot, monkeypatch) -> None:
    theme_colors = {
        "markdown_editor.base.bg": "#ffffff",
        "markdown_editor.base.text": "#111111",
        "markdown_editor.base.selection_bg": "#2f6fed",
        "markdown_editor.base.selection_text": "#ffffff",
    }

    def fake_theme_value(path: str, default=None):
        return theme_colors.get(path, default)

    monkeypatch.setattr(link_nav, "theme_value", fake_theme_value)
    panel = TabbedRightPanel(enable_tasks=False, enable_calendar=False, enable_map=False)
    qtbot.addWidget(panel)
    assert panel.link_panel is not None
    assert panel.link_panel.graph_view._theme_colors["canvas"].name().lower() == "#ffffff"

    theme_colors.update(
        {
            "markdown_editor.base.bg": "#101216",
            "markdown_editor.base.text": "#eeeeee",
            "markdown_editor.base.selection_bg": "#4f7cff",
            "markdown_editor.base.selection_text": "#ffffff",
        }
    )

    panel.apply_theme()

    assert panel.link_panel.graph_view._theme_colors["canvas"].name().lower() == "#101216"
    assert "background: #101216" in panel.link_panel.styleSheet().lower()


def test_ai_chat_and_calendar_apply_theme_refreshes_vault_overrides(qtbot, monkeypatch) -> None:
    ai_theme_values = {
        "ai_chat_panel.panel.bg": "#101216",
        "ai_chat_panel.panel.text": "#eeeeee",
        "ai_chat_panel.panel.surface_bg": "#181b20",
        "ai_chat_panel.panel.alt_bg": "#1f232b",
        "ai_chat_panel.panel.border": "#556070",
        "ai_chat_panel.panel.input_bg": "#1b2028",
        "ai_chat_panel.panel.input_text": "#eeeeee",
        "ai_chat_panel.panel.selected_bg": "#4f7cff",
        "ai_chat_panel.panel.selected_text": "#ffffff",
        "ai_chat_panel.panel.muted_text": "#aaaaaa",
    }
    calendar_theme_values = {
        "calendar_panel.calendar.selected_bg": "#4f7cff",
        "calendar_panel.calendar.selected_text": "#ffffff",
        "calendar_panel.calendar.grid_light": "#c8d0de",
        "calendar_panel.calendar.grid_dark": "#434b59",
        "calendar_panel.calendar.header_dark": "#222833",
        "calendar_panel.calendar.header_light": "#f2f5fb",
        "calendar_panel.calendar.nav_text_dark": "#e6e6e6",
        "calendar_panel.calendar.nav_text_light": "#1f1f1f",
        "calendar_panel.calendar.dim_text": "#a0a0a0",
        "calendar_panel.today.border": "#2b6cb0",
        "calendar_panel.today.bg": "#2b6cb0",
    }

    def fake_ai_theme_value(path: str, default=None):
        return ai_theme_values.get(path, default)

    def fake_calendar_theme_value(path: str, default=None):
        return calendar_theme_values.get(path, default)

    monkeypatch.setattr(ai_chat_nav, "theme_value", fake_ai_theme_value)
    monkeypatch.setattr(calendar_nav, "theme_value", fake_calendar_theme_value)

    ai_panel = AIChatPanel(font_size=13, api_client=None)
    qtbot.addWidget(ai_panel)
    calendar_panel = CalendarPanel()
    qtbot.addWidget(calendar_panel)

    ai_theme_values["ai_chat_panel.panel.bg"] = "#1a1f27"
    ai_theme_values["ai_chat_panel.panel.border"] = "#667085"
    calendar_theme_values["calendar_panel.calendar.selected_bg"] = "#2563eb"
    calendar_theme_values["calendar_panel.calendar.selected_text"] = "#ffffff"

    ai_panel.apply_theme()
    calendar_panel.apply_theme()

    assert "background: #1a1f27" in ai_panel.styleSheet().lower()
    assert calendar_panel._calendar_selected_bg.name().lower() == "#2563eb"


def test_right_panel_apply_theme_dispatches_to_calendar_and_ai_chat(qtbot, monkeypatch) -> None:
    panel = TabbedRightPanel(enable_tasks=False, enable_calendar=True, enable_map=False, enable_ai_chats=True)
    qtbot.addWidget(panel)
    assert panel.calendar_panel is not None
    assert panel.ai_chat_panel is not None

    calls: list[str] = []
    monkeypatch.setattr(panel.ai_chat_panel, "apply_theme", lambda: calls.append("ai"))
    monkeypatch.setattr(panel.calendar_panel, "apply_theme", lambda: calls.append("calendar"))

    panel.apply_theme()

    assert calls == ["ai", "calendar"]


def test_utility_headers_identify_right_panels_and_follow_calendar_date(qtbot) -> None:
    panel = TabbedRightPanel(
        enable_tasks=True,
        enable_calendar=True,
        enable_link_navigator=True,
        enable_map=True,
        enable_ai_chats=True,
    )
    qtbot.addWidget(panel)

    expected = {"Calendar": "CALENDAR", "Link Navigator": "LINK NAVIGATOR"}
    for index in range(panel.tabs.count()):
        widget = panel.tabs.widget(index)
        tab_name = panel.tabs.tabText(index).split(" (")[0]
        if tab_name not in expected:
            assert widget not in panel._utility_headers
            continue
        header = panel._utility_headers[widget]
        assert widget.layout().indexOf(header) == 0
        assert header.title_label.text() == expected[tab_name]

    selected = QDate(2026, 10, 3)
    panel.calendar_panel.calendar.setSelectedDate(selected)
    assert panel._utility_headers[panel.calendar_panel].detail_label.text() == "Oct 3, 2026"
    panel.link_panel._set_title("Link Navigator: Current Page")
    assert panel.link_panel.title_label.isHidden()
    assert panel._utility_headers[panel.link_panel].detail_label.text() == "Current Page"


def test_main_window_utility_identity_uses_existing_toolbar_and_rail(main_window) -> None:
    main_window._update_main_utility_identity()

    assert main_window.createPopupMenu() is None
    assert main_window.toolbar.contextMenuPolicy() == Qt.CustomContextMenu
    for key, action in main_window._right_header_actions.items():
        assert action.property("panelWindow") == key
    assert main_window._attachment_indicator.property("panelWindow") == "attachments"

    assert main_window.toolbar.isAncestorOf(main_window.main_toolbar_identity)
    assert main_window.main_toolbar_identity.isHidden()
    assert main_window.main_toolbar_identity.title_label.text() == "STILLPOINT"
    assert main_window.main_toolbar_identity.detail_label.text().endswith("test_vault")
    assert main_window.tree_header_widget.title_label.text() == "VAULT"
    assert main_window.tree_header_widget.detail_label.text() == "test_vault"
    assert main_window.search_tab._utility_panel_header.title_label.text() == "SEARCH"


def test_main_window_status_path_tracks_page(main_window) -> None:
    main_window.current_path = "/PageA/Child1/Child1.md"
    main_window._update_main_utility_identity()

    assert main_window._document_path_label.text() == "test_vault:PageA:Child1"
    assert main_window._document_path_label.toolTip() == "test_vault:PageA:Child1"
    main_window._set_save_status("Saved")
    assert main_window._editor_status.isAncestorOf(main_window._save_status_label)
    assert not main_window.statusBar().isAncestorOf(main_window._save_status_label)


def test_main_window_status_bar_keeps_location_below_toolbar(main_window) -> None:
    main_window._open_file("/PageA/PageA.md")

    assert main_window.statusBar().currentMessage() == ""
    assert " words · Ln 1, Col 1" in main_window._cursor_status_label.text()
    assert main_window._cursor_status_label.isVisibleTo(main_window._editor_status)
    assert main_window._editor_status.isAncestorOf(main_window._reading_mode_button)
    assert not main_window.statusBar().isAncestorOf(main_window._cursor_status_label)
    main_window.statusBar().showMessage("Syncing", 1000)
    assert main_window._reading_mode_button.isVisibleTo(main_window._editor_status)
    assert main_window._cursor_status_label.isVisibleTo(main_window._editor_status)


def test_main_window_hides_empty_history_row(main_window) -> None:
    main_window.page_history = []
    main_window._refresh_history_buttons()
    assert main_window.history_bar.isHidden()
    main_window.page_history = ["/PageA/PageA.md"]
    main_window._refresh_history_buttons()
    assert not main_window.history_bar.isHidden()


def test_editor_footer_refreshes_effective_application_and_vault_theme(
    main_window, monkeypatch, tmp_path
) -> None:
    import json
    from sp.app.ui import theme

    themes = {
        "application": {"markdown_editor": {"base": {"bg": "#202530", "text": "#edf1fa"}}, "ui": {"status_bar": {
            "bg": "#202530", "text": "#edf1fa", "border": "#455060",
        }}},
        "vault": {"markdown_editor": {"base": {"bg": "#20122f", "text": "#efd9ff"}}, "ui": {"status_bar": {
            "bg": "#20122f", "text": "#efd9ff", "border": "#663399",
        }}},
    }
    for name, values in themes.items():
        (tmp_path / f"{name}.json").write_text(json.dumps(values), encoding="utf-8")
    main_window.right_panel._add_ai_chat_tab()
    ai_panel = main_window.right_panel.ai_chat_panel
    ai_panel.messages = [("assistant", "**Themed response**")]
    selected = ["application"]
    monkeypatch.delenv("SP_FOLDER_NAVIGATOR_THEME_OVERRIDE", raising=False)
    monkeypatch.setattr(theme.config, "load_effective_theme_preference", lambda: selected[0])
    monkeypatch.setattr(theme, "_resolve_theme_path", lambda name=None: tmp_path / f"{name}.json")
    monkeypatch.setattr(theme, "_bundled_theme_path", lambda name: tmp_path / f"{name}.json")
    try:
        for name, values in themes.items():
            selected[0] = name
            theme.reload_theme()
            main_window._apply_effective_theme_visuals()
            style = main_window._editor_status.styleSheet()
            for color in values["ui"]["status_bar"].values():
                assert color in style
            assert "palette(alternate-base)" not in style
            assert "QFrame#mainEditorStatus QLabel" in style
            from PySide6.QtGui import QPalette
            background = values["markdown_editor"]["base"]["bg"]
            foreground = values["markdown_editor"]["base"]["text"]
            assert f"background: {background}" in ai_panel.styleSheet()
            assert ai_panel.chat_view.palette().color(QPalette.Base).name() == background
            assert ai_panel.input_edit.palette().color(QPalette.Base).name() == background
            assert ai_panel.chat_view.palette().color(QPalette.Text).name() == foreground
            assert background in ai_panel.chat_view.document().defaultStyleSheet()
            assert "Themed response" in ai_panel.chat_view.toPlainText()
    finally:
        theme.reload_theme()


@pytest.mark.parametrize("legacy", [False, True])
def test_graph_refresh_queries_the_neighborhood_and_keeps_full_degrees(
        qtbot, monkeypatch, tmp_path, legacy):
    import sqlite3
    from sp.app import config

    path = tmp_path / "vault.db"
    conn = sqlite3.connect(path)
    deleted_column = "" if legacy else ", deleted INTEGER DEFAULT 0"
    conn.execute(f"CREATE TABLE pages(path TEXT PRIMARY KEY, title TEXT{deleted_column})")
    conn.executescript("""
        CREATE TABLE links(from_path TEXT, to_path TEXT);
        CREATE TABLE attachments(page_path TEXT, attachment_path TEXT, stored_path TEXT, updated REAL);
    """)
    center = "/a[?]*/center"
    neighbor = "/b/neighbor"
    orphan = "/a[?]*/sub/orphan"
    outside = "/other"
    conn.executemany("INSERT INTO pages(path,title) VALUES (?,?)",
                     [(p, p) for p in (center, neighbor, orphan, outside, "/A[?]*/case")])
    if not legacy:
        conn.execute("INSERT INTO pages VALUES ('/a[?]*/deleted','Deleted',1)")
    edges = [(center, neighbor), (neighbor, center), (center, center), (center, neighbor)]
    conn.executemany("INSERT INTO links VALUES (?,?)", edges + [(neighbor, outside), (None, center), (center, "")])
    conn.execute("INSERT INTO attachments VALUES (?, '/b/asset.png', 'asset.png', 0)", (neighbor,))
    conn.commit()
    conn.close()
    monkeypatch.setattr(config, "_vault_db_path", lambda: path)
    monkeypatch.setattr(config, "has_active_vault", lambda: True)
    panel = LinkNavigatorPanel()
    qtbot.addWidget(panel)
    captured = {}
    monkeypatch.setattr(panel.graph_view, "set_graph", lambda center, nodes, edges, **kw:
                        captured.update(nodes=nodes, edges=edges))
    lookups = []
    batch = config.list_attachments_for_pages

    def attachments(paths):
        lookups.append(set(paths))
        return batch(paths)

    monkeypatch.setattr(config, "list_attachments_for_pages", attachments)
    panel._show_orphans = False
    panel.refresh(center)
    assert [(n.path, n.degree) for n in captured["nodes"]] == [(center, 5), (neighbor, 4)]
    assert captured["edges"] == edges
    assert lookups == []
    panel._toggle_orphans(True)
    assert [n.path for n in captured["nodes"]] == [center, neighbor, orphan]
    panel._toggle_attachments(True)
    assert lookups == [{center, neighbor, orphan}]
    assert captured["edges"][-1] == (neighbor, neighbor + "::attach::asset.png")
