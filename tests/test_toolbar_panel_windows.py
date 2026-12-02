from types import SimpleNamespace

from PySide6.QtCore import QObject, QPoint, Qt, Signal
from PySide6.QtGui import QContextMenuEvent, QImage
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMainWindow, QMenu

from sp.app.ui import main_window as main_ui
from sp.app.ui.main_window import MainWindow
from sp.app.ui.attachments_panel import AttachmentsPanel


def test_toolbar_panel_icons_offer_open_window_instead_of_main_checkbox(qtbot, monkeypatch):
    window = QMainWindow()
    window.toolbar = window.addToolBar("Main")
    opened = []
    window._open_toolbar_panel_window = opened.append
    window.toolbar.setContextMenuPolicy(Qt.CustomContextMenu)
    window.toolbar.customContextMenuRequested.connect(lambda pos: MainWindow._show_toolbar_panel_menu(window, pos))
    keys = ("tasks", "calendar", "links", "map", "ai", "attachments")
    actions = []
    for key in keys:
        action = window.toolbar.addAction(key)
        action.setProperty("panelWindow", key)
        actions.append(action)
    qtbot.addWidget(window)
    menus = []
    class CapturedMenu(QMenu):
        def exec(self, *args): menus.append(self)
    monkeypatch.setattr(main_ui, "QMenu", CapturedMenu)
    for action in actions:
        button = window.toolbar.widgetForAction(action)
        point = QPoint(3, 3)
        event = QContextMenuEvent(QContextMenuEvent.Mouse, point, button.mapToGlobal(point))
        QApplication.sendEvent(button, event)
        assert menus[-1].actions()[0].text() == "Open in New Window"
        assert len(menus[-1].actions()) == 1
        menus[-1].actions()[0].trigger()
    assert opened == list(keys)
    assert MainWindow.createPopupMenu(window) is None


def test_toolbar_window_actions_dispatch_to_correct_panel():
    calls = []
    dummy = SimpleNamespace(
        _open_task_panel_window=lambda: calls.append("tasks"),
        _open_calendar_panel_window=lambda: calls.append("calendar"),
        _open_link_panel_window=lambda: calls.append("links"),
        _open_map_panel_window=lambda: calls.append("map"),
        _open_ai_chat_window=lambda *, detached_only: calls.append(("ai", detached_only)),
        _open_attachments_panel_window=lambda: calls.append("attachments"),
    )
    for key in ("tasks", "calendar", "links", "map", "ai", "attachments"):
        MainWindow._open_toolbar_panel_window(dummy, key)
    assert calls == ["tasks", "calendar", "links", "map", ("ai", True), "attachments"]


def test_attachment_window_follows_page_and_reuses_window(qtbot, tmp_path):
    class RightPanel(QObject):
        attachmentContextChanged = Signal(object)
    owner = QMainWindow()
    qtbot.addWidget(owner)
    source = AttachmentsPanel()
    qtbot.addWidget(source)
    source.set_vault_root(tmp_path)
    owner.right_panel = RightPanel(owner)
    owner.right_panel.attachments_panel = source
    owner.vault_root = str(tmp_path)
    owner.current_path = "/First/First.md"
    for name in ("First", "Second"):
        folder = tmp_path / name
        folder.mkdir()
        (folder / f"{name}.md").write_text(f"# {name}")
    calls = []
    for name in ("_open_plantuml_editor", "_open_mermaid_editor", "_open_excalidraw_editor",
                 "_on_local_attachment_changed", "_prepare_top_level_window", "_apply_geometry_persistence",
                 "_register_detached_panel", "_install_detached_panel_refresh_hook"):
        setattr(owner, name, lambda *args: calls.append(args))
    owner._ensure_writable = lambda *args, **kwargs: True
    MainWindow._open_attachments_panel_window(owner)
    window = owner._attachments_window
    qtbot.addWidget(window)
    assert window.panel.current_page_path == tmp_path / "First" / "First.md"
    owner.current_path = "/Second/Second.md"
    owner.right_panel.attachmentContextChanged.emit(owner.current_path)
    assert window.panel.current_page_path == tmp_path / "Second" / "Second.md"
    image = QImage(4, 4, QImage.Format_ARGB32)
    image.fill(Qt.red)
    QApplication.clipboard().setImage(image)
    QTest.keyClick(window.panel.attachments_list, Qt.Key_V, Qt.ControlModifier)
    assert (tmp_path / "Second" / "paste_image_001.png").is_file()
    assert not (tmp_path / "First" / "paste_image_001.png").exists()
    owner._ensure_writable = lambda *args, **kwargs: False
    window.panel._paste_attachments()
    assert not (tmp_path / "Second" / "paste_image_002.png").exists()
    window.close()
    MainWindow._open_attachments_panel_window(owner)
    assert owner._attachments_window is window
    assert window.isVisible()
