from __future__ import annotations

import base64
import json
import time
from pathlib import Path

import pytest
from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
from PySide6.QtGui import QCloseEvent, QIcon, QWheelEvent
from PySide6.QtWidgets import QListWidgetItem, QInputDialog, QScrollArea, QWidget

from sp.app.mermaid_renderer import MermaidRenderer, RenderResult as MermaidRenderResult
from sp.app.plantuml_renderer import RenderResult as PlantumlRenderResult
from sp.app.ui.attachments_panel import AttachmentsPanel
from sp.app.ui import excalidraw_window
from sp.app.ui.excalidraw_window import ExcalidrawWindow
from sp.app.ui import mermaid_editor_window
from sp.app.ui import webengine_env
from sp.app.ui.mermaid_editor_window import MermaidEditorWindow
from sp.app.ui.plantuml_editor_window import PlantUMLEditorWindow, ZoomablePreviewLabel
from sp.server import api as server_api


@pytest.fixture(autouse=True)
def _isolated_header_settings(monkeypatch, tmp_path):
    from PySide6.QtCore import QSettings
    from sp.app.ui import diagram_editor_header

    monkeypatch.setattr(
        diagram_editor_header, "QSettings",
        lambda *args: QSettings(str(tmp_path / "diagram-header.ini"), QSettings.IniFormat),
    )


def _wait_for(qapp, predicate, timeout: float = 2.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        qapp.processEvents()
        if predicate():
            return
        time.sleep(0.01)
    qapp.processEvents()
    assert predicate()


def _wheel_event(
    *, pixel_y: int = 0, angle_y: int = 0, modifiers=Qt.NoModifier,
    phase=Qt.NoScrollPhase,
) -> QWheelEvent:
    return QWheelEvent(
        QPointF(10, 10),
        QPointF(10, 10),
        QPoint(0, pixel_y),
        QPoint(0, angle_y),
        Qt.NoButton,
        modifiers,
        phase,
        False,
    )


def test_preview_touchpad_scroll_pans_but_mouse_wheel_zooms(qtbot) -> None:
    area = QScrollArea()
    label = ZoomablePreviewLabel()
    label.resize(1000, 1000)
    area.setWidget(label)
    area.resize(200, 200)
    qtbot.addWidget(area)
    area.show()
    area.verticalScrollBar().setValue(200)
    zooms: list[int] = []
    label.zoomRequested.connect(lambda direction, _anchor: zooms.append(direction))

    label.wheelEvent(_wheel_event(pixel_y=-30))

    assert area.verticalScrollBar().value() == 230
    assert zooms == []

    label.wheelEvent(_wheel_event(angle_y=120))

    assert zooms == [1]


def test_preview_ctrl_touchpad_scroll_zooms_without_panning(qtbot) -> None:
    area = QScrollArea()
    label = ZoomablePreviewLabel()
    label.resize(1000, 1000)
    area.setWidget(label)
    area.resize(200, 200)
    qtbot.addWidget(area)
    area.show()
    area.verticalScrollBar().setValue(200)
    zooms: list[int] = []
    label.zoomRequested.connect(lambda direction, _anchor: zooms.append(direction))

    label.wheelEvent(_wheel_event(pixel_y=45, modifiers=Qt.ControlModifier))

    assert area.verticalScrollBar().value() == 200
    assert zooms == [1]


def test_preview_angle_only_precision_scroll_pans_like_windows_touchpad(qtbot) -> None:
    area = QScrollArea()
    label = ZoomablePreviewLabel()
    label.resize(1000, 1000)
    area.setWidget(label)
    area.resize(200, 200)
    qtbot.addWidget(area)
    area.show()
    area.verticalScrollBar().setValue(200)
    zooms: list[int] = []
    label.zoomRequested.connect(lambda direction, _anchor: zooms.append(direction))

    label.wheelEvent(_wheel_event(angle_y=-120, phase=Qt.ScrollUpdate))

    assert area.verticalScrollBar().value() == 240
    assert zooms == []


def test_preview_windows_angle_scroll_requires_primary_modifier(qtbot, monkeypatch) -> None:
    from sp.app.ui import canvas_navigation

    monkeypatch.setattr(canvas_navigation.sys, "platform", "win32")
    area = QScrollArea()
    label = ZoomablePreviewLabel()
    label.resize(1000, 1000)
    area.setWidget(label)
    area.resize(200, 200)
    qtbot.addWidget(area)
    area.show()
    area.verticalScrollBar().setValue(200)
    zooms: list[int] = []
    label.zoomRequested.connect(lambda direction, _anchor: zooms.append(direction))

    label.wheelEvent(_wheel_event(angle_y=-120))
    assert area.verticalScrollBar().value() == 240
    assert zooms == []

    label.wheelEvent(_wheel_event(angle_y=120, modifiers=Qt.ControlModifier))
    assert zooms == [1]


def test_source_editor_primary_modifier_wheel_requests_text_zoom(qtbot) -> None:
    from sp.app.ui.plantuml_editor_window import ViPlainTextEdit

    editor = ViPlainTextEdit()
    qtbot.addWidget(editor)
    zooms: list[int] = []
    editor.zoomRequested.connect(zooms.append)

    editor.wheelEvent(_wheel_event(angle_y=120, modifiers=Qt.MetaModifier))

    assert zooms == [1]


def test_plantuml_scaled_preview_expands_scrollable_canvas(
        qapp, qtbot, monkeypatch, tmp_path: Path) -> None:
    from PySide6.QtGui import QPixmap

    _patch_common_editor_deps(monkeypatch)
    monkeypatch.setattr(PlantUMLEditorWindow, "_render", lambda self: None)
    drawing = tmp_path / "scrollable.puml"
    drawing.write_text("@startuml\nA -> B\n@enduml\n", encoding="utf-8")
    window = PlantUMLEditorWindow(str(drawing))
    qtbot.addWidget(window)
    window.preview_pixmap = QPixmap(800, 600)
    window.preview_zoom_level = 1
    window.resize(700, 500)
    window.show()
    qapp.processEvents()

    window._update_preview_display()
    qapp.processEvents()

    assert window.preview_label.minimumSize().width() == 880
    assert window.preview_label.minimumSize().height() == 660
    window.preview_scroll.horizontalScrollBar().setValue(200)
    window.preview_scroll.verticalScrollBar().setValue(150)
    old_horizontal = window.preview_scroll.horizontalScrollBar().value()
    old_vertical = window.preview_scroll.verticalScrollBar().value()

    window._on_preview_wheel_zoom(1, QPointF(300, 250))

    assert window.preview_scroll.horizontalScrollBar().value() > old_horizontal
    assert window.preview_scroll.verticalScrollBar().value() > old_vertical
    window.preview_fit_btn.click()
    qapp.processEvents()
    fitted = window.preview_label.display_size
    viewport = window.preview_scroll.viewport().size()
    assert fitted.width() <= viewport.width()
    assert fitted.height() <= viewport.height()
    window.close()


def _patch_common_editor_deps(monkeypatch) -> None:
    monkeypatch.setattr(
        "sp.app.ui.diagram_editor_icons.get_diagram_editor_icon", lambda _editor: QIcon()
    )
    monkeypatch.setattr("sp.app.ui.plantuml_editor_window.config.load_enable_ai_chats", lambda: False)
    monkeypatch.setattr("sp.app.ui.plantuml_editor_window.config.load_vi_mode_enabled", lambda: False)
    monkeypatch.setattr("sp.app.ui.plantuml_editor_window.config.load_vi_cursor_style", lambda: "line")
    monkeypatch.setattr("sp.app.ui.plantuml_editor_window.config.load_puml_auto_render", lambda default=False: False)
    monkeypatch.setattr("sp.app.ui.plantuml_editor_window.config.load_puml_editor_zoom", lambda _=0: 0)
    monkeypatch.setattr("sp.app.ui.plantuml_editor_window.config.load_puml_preview_zoom", lambda _=0: 0)
    monkeypatch.setattr("sp.app.ui.plantuml_editor_window.config.load_puml_window_geometry", lambda: None)
    monkeypatch.setattr("sp.app.ui.plantuml_editor_window.config.load_puml_hsplit_state", lambda: None)
    monkeypatch.setattr("sp.app.ui.plantuml_editor_window.config.load_puml_vsplit_state", lambda: None)
    monkeypatch.setattr("sp.app.ui.mermaid_editor_window.config.load_enable_ai_chats", lambda: False)
    monkeypatch.setattr("sp.app.ui.mermaid_editor_window.config.load_vi_mode_enabled", lambda: False)
    monkeypatch.setattr("sp.app.ui.mermaid_editor_window.config.load_vi_cursor_style", lambda: "line")
    monkeypatch.setattr("sp.app.ui.mermaid_editor_window.config.load_mermaid_auto_render", lambda default=False: False)
    monkeypatch.setattr("sp.app.ui.mermaid_editor_window.config.load_mermaid_render_theme", lambda default="neutral": "neutral")
    monkeypatch.setattr("sp.app.ui.mermaid_editor_window.config.load_mermaid_editor_zoom", lambda _=0: 0)
    monkeypatch.setattr("sp.app.ui.mermaid_editor_window.config.load_mermaid_preview_zoom", lambda _=0: 0)
    monkeypatch.setattr("sp.app.ui.mermaid_editor_window.config.load_mermaid_window_geometry", lambda: None)
    monkeypatch.setattr("sp.app.ui.mermaid_editor_window.config.load_mermaid_hsplit_state", lambda: None)
    monkeypatch.setattr("sp.app.ui.mermaid_editor_window.config.load_mermaid_vsplit_state", lambda: None)


def test_diagram_editors_initialize_with_compact_ai_chat_pane(qapp, qtbot, monkeypatch, tmp_path: Path) -> None:
    _patch_common_editor_deps(monkeypatch)
    monkeypatch.setattr("sp.app.ui.plantuml_editor_window.config.load_enable_ai_chats", lambda: True)
    monkeypatch.setattr("sp.app.ui.mermaid_editor_window.config.load_enable_ai_chats", lambda: True)
    monkeypatch.setattr(PlantUMLEditorWindow, "_load_ai_servers_models", lambda self: None)
    monkeypatch.setattr(MermaidEditorWindow, "_load_ai_servers_models", lambda self: None)
    monkeypatch.setattr(PlantUMLEditorWindow, "_render", lambda self: None)
    monkeypatch.setattr(MermaidEditorWindow, "_render", lambda self: None)
    monkeypatch.setattr(mermaid_editor_window, "_inline_preview_preference_enabled", lambda: True)
    monkeypatch.setattr(mermaid_editor_window, "_should_use_web_preview", lambda: False)

    plant_path = tmp_path / "layout.puml"
    plant_path.write_text("@startuml\nAlice -> Bob\n@enduml\n", encoding="utf-8")
    mermaid_path = tmp_path / "layout.mmd"
    mermaid_path.write_text("flowchart TD\nA --> B\n", encoding="utf-8")

    windows = [PlantUMLEditorWindow(str(plant_path)), MermaidEditorWindow(str(mermaid_path))]
    for window in windows:
        qtbot.addWidget(window)
        window.show()
        _wait_for(qapp, lambda window=window: window._splitter_layout_initialized)

        horizontal_sizes = window.editor_preview_splitter.sizes()
        vertical_sizes = window._vertical_splitter.sizes()

        assert len(horizontal_sizes) == 2
        assert horizontal_sizes[0] > 0
        assert horizontal_sizes[1] > horizontal_sizes[0]
        assert len(vertical_sizes) == 2
        assert vertical_sizes[0] > vertical_sizes[1] >= 40
        assert vertical_sizes[1] <= max(1, sum(vertical_sizes) // 3)

        window.close()


def test_plantuml_editor_defers_initial_render_until_window_is_shown(qapp, monkeypatch, tmp_path: Path):
    _patch_common_editor_deps(monkeypatch)
    calls: list[str] = []

    def fake_render(self, text: str):
        calls.append(text)
        return PlantumlRenderResult(success=False, error_message="stub")

    monkeypatch.setattr("sp.app.plantuml_renderer.PlantUMLRenderer.render_svg", fake_render)

    file_path = tmp_path / "sample.puml"
    file_path.write_text("@startuml\nAlice -> Bob\n@enduml\n", encoding="utf-8")

    window = PlantUMLEditorWindow(str(file_path))
    assert calls == []

    window.show()
    _wait_for(qapp, lambda: len(calls) == 1)
    window.close()


def test_plantuml_and_mermaid_save_source_and_emit_refresh_signal(
        qapp, qtbot, monkeypatch, tmp_path: Path):
    from PySide6.QtTest import QSignalSpy

    _patch_common_editor_deps(monkeypatch)
    monkeypatch.setattr(PlantUMLEditorWindow, "_render", lambda self: None)
    monkeypatch.setattr(MermaidEditorWindow, "_render", lambda self: None)
    monkeypatch.setattr(
        "sp.app.ui.mermaid_editor_window._inline_preview_preference_enabled",
        lambda: True,
    )
    monkeypatch.setattr(
        "sp.app.ui.mermaid_editor_window._should_use_web_preview",
        lambda: False,
    )
    cases = [
        (PlantUMLEditorWindow, tmp_path / "saved.puml", "@startuml\nA -> C\n@enduml\n"),
        (MermaidEditorWindow, tmp_path / "saved.mmd", "flowchart TD\nA --> C\n"),
    ]
    for editor_class, path, updated in cases:
        path.write_text("initial\n", encoding="utf-8")
        window = editor_class(str(path))
        qtbot.addWidget(window)
        window.show()
        if isinstance(window, PlantUMLEditorWindow):
            _wait_for(qapp, lambda: window._startup_initialized)
        spy = QSignalSpy(window.fileSaved)
        window.editor.setPlainText(updated)

        window._save_file()

        assert path.read_text(encoding="utf-8") == updated
        assert spy.count() == 1
        assert spy.at(0)[0] == str(path)
        assert not window.editor.document().isModified()
        window.close()


@pytest.mark.parametrize("editor_class,suffix", [(PlantUMLEditorWindow, ".puml"), (MermaidEditorWindow, ".mmd")])
@pytest.mark.parametrize("choice,external", [("cancel", "changed"), ("local", "changed"),
    ("remote", "changed"), ("merged", "changed"), ("again", "changed"),
    ("cancel", "deleted"), ("cancel", "same_timestamp")])
def test_diagram_save_reviews_external_changes_and_preserves_versions(
        qapp, qtbot, monkeypatch, tmp_path, editor_class, suffix, choice, external):
    import os
    from sp.app.ui import diagram_file_save
    from sp.app.ui.diagram_recovery import load_recovery

    _patch_common_editor_deps(monkeypatch)
    monkeypatch.setenv("STILLPOINT_DIAGRAM_RECOVERY_DIR", str(tmp_path / "recovery"))
    monkeypatch.setattr(editor_class, "_render", lambda self: None)
    monkeypatch.setattr(mermaid_editor_window, "_inline_preview_preference_enabled", lambda: True)
    monkeypatch.setattr(mermaid_editor_window, "_should_use_web_preview", lambda: False)
    path = tmp_path / ("drawing" + suffix)
    path.write_text("initial\n")
    window = editor_class(str(path))
    qtbot.addWidget(window)
    if isinstance(window, PlantUMLEditorWindow):
        _wait_for(qapp, lambda: window._startup_initialized)
    window.editor.setPlainText("my edits\n")
    baseline = window._disk_revision
    old_stat = path.stat()
    if external == "deleted":
        path.unlink()
        latest = ""
    else:
        path.write_text("changed\n")
        latest = "changed\n"
        if external == "same_timestamp":
            os.utime(path, ns=(old_stat.st_atime_ns, old_stat.st_mtime_ns))
    callbacks, dialogs, warnings = [], [], []
    window._on_save = lambda content: (callbacks.append(content) is None, None)
    monkeypatch.setattr(diagram_file_save.QMessageBox, "warning", lambda *args: warnings.append(args[1]))
    class Review:
        def __init__(self, disk, edits, *_args, **kwargs):
            assert disk == latest
            assert edits == "my edits\n"
            assert kwargs["window_title"] == "Diagram Changed on Disk"
            dialogs.append(True)
            self.selected_source = "remote" if choice == "again" else choice
        def exec(self):
            if choice == "again":
                path.write_text("another edit during review\n")
            return 0 if choice == "cancel" else 1
        def merged_text(self):
            return "changed\nmy edits\n" if choice == "merged" else "my edits\n"
    monkeypatch.setattr(diagram_file_save, "MergeConflictDialog", Review)
    result = window._save_file()
    assert dialogs == [True]
    if choice in ("cancel", "again"):
        assert not result
        assert callbacks == []
        assert window._disk_revision == baseline
        assert window.editor.toPlainText() == "my edits\n"
        assert window._is_dirty()
        assert load_recovery(path).content == "my edits\n"
        if external == "deleted":
            assert not path.exists()
        else:
            assert path.read_text() == ("another edit during review\n" if choice == "again" else latest)
        assert warnings == (["Diagram Changed Again"] if choice == "again" else [])
        if choice == "cancel":
            monkeypatch.setattr(window, "_confirm_close_changes", lambda: "save")
            close_event = QCloseEvent()
            window.closeEvent(close_event)
            assert not close_event.isAccepted()
            assert window.editor.toPlainText() == "my edits\n"
            assert load_recovery(path).content == "my edits\n"
            assert callbacks == []
    else:
        assert result
        expected = latest if choice == "local" else "changed\nmy edits\n" if choice == "merged" else "my edits\n"
        assert path.read_text() == expected
        assert window.editor.toPlainText() == expected
        assert not window._is_dirty()
        assert callbacks == ([] if choice == "local" else [expected])
        assert load_recovery(path) is None
    monkeypatch.setattr(window, "_confirm_close_changes", lambda: "discard")
    window.close()


def test_diagram_recovery_snapshot_is_atomic_and_tracks_baseline(
        monkeypatch, tmp_path: Path) -> None:
    from sp.app.ui.diagram_recovery import (
        load_recovery,
        recovery_path,
        remove_recovery,
        write_recovery,
    )

    monkeypatch.setenv("STILLPOINT_DIAGRAM_RECOVERY_DIR", str(tmp_path / "recovery"))
    drawing = tmp_path / "diagram.mmd"
    drawing.write_text("saved\n", encoding="utf-8")

    write_recovery(drawing, "unsaved\n", "saved\n")
    snapshot = load_recovery(drawing)

    assert snapshot is not None
    assert snapshot.content == "unsaved\n"
    assert snapshot.base_matches("saved\n")
    assert not snapshot.base_matches("changed elsewhere\n")
    assert drawing.read_text(encoding="utf-8") == "saved\n"
    assert recovery_path(drawing).is_file()

    remove_recovery(drawing)
    assert load_recovery(drawing) is None


@pytest.mark.parametrize(
    ("editor_class", "suffix", "initial", "updated"),
    [
        (PlantUMLEditorWindow, ".puml", "@startuml\nA -> B\n@enduml\n",
         "@startuml\nA -> C\n@enduml\n"),
        (MermaidEditorWindow, ".mmd", "flowchart TD\nA --> B\n",
         "flowchart TD\nA --> C\n"),
    ],
)
def test_dirty_diagram_close_can_cancel_and_keeps_recovery(
        qapp, qtbot, monkeypatch, tmp_path: Path,
        editor_class, suffix: str, initial: str, updated: str) -> None:
    from sp.app.ui.diagram_recovery import load_recovery

    _patch_common_editor_deps(monkeypatch)
    monkeypatch.setenv("STILLPOINT_DIAGRAM_RECOVERY_DIR", str(tmp_path / "recovery"))
    monkeypatch.setattr(editor_class, "_render", lambda self: None)
    monkeypatch.setattr(
        "sp.app.ui.mermaid_editor_window._inline_preview_preference_enabled", lambda: True
    )
    monkeypatch.setattr(
        "sp.app.ui.mermaid_editor_window._should_use_web_preview", lambda: False
    )
    drawing = tmp_path / f"drawing{suffix}"
    drawing.write_text(initial, encoding="utf-8")
    window = editor_class(str(drawing))
    qtbot.addWidget(window)
    window.show()
    if isinstance(window, PlantUMLEditorWindow):
        _wait_for(qapp, lambda: window._startup_initialized)
    window.editor.setPlainText(updated)
    monkeypatch.setattr(window, "_confirm_close_changes", lambda: "cancel")

    event = QCloseEvent()
    window.closeEvent(event)

    assert not event.isAccepted()
    assert drawing.read_text(encoding="utf-8") == initial
    snapshot = load_recovery(drawing)
    assert snapshot is not None
    assert snapshot.content == updated

    monkeypatch.setattr(window, "_confirm_close_changes", lambda: "discard")
    window.close()
    assert load_recovery(drawing) is None


@pytest.mark.parametrize(
    ("editor_class", "module_name", "suffix", "initial", "recovered"),
    [
        (PlantUMLEditorWindow, "sp.app.ui.plantuml_editor_window", ".puml",
         "@startuml\nA -> B\n@enduml\n", "@startuml\nA -> C\n@enduml\n"),
        (MermaidEditorWindow, "sp.app.ui.mermaid_editor_window", ".mmd",
         "flowchart TD\nA --> B\n", "flowchart TD\nA --> C\n"),
    ],
)
def test_diagram_recovery_is_reviewed_without_overwriting_current_file(
        qapp, qtbot, monkeypatch, tmp_path: Path,
        editor_class, module_name: str, suffix: str, initial: str, recovered: str) -> None:
    from sp.app.ui.diagram_recovery import load_recovery, write_recovery

    _patch_common_editor_deps(monkeypatch)
    monkeypatch.setenv("STILLPOINT_DIAGRAM_RECOVERY_DIR", str(tmp_path / "recovery"))
    monkeypatch.setattr(editor_class, "_render", lambda self: None)
    monkeypatch.setattr(
        "sp.app.ui.mermaid_editor_window._inline_preview_preference_enabled", lambda: True
    )
    monkeypatch.setattr(
        "sp.app.ui.mermaid_editor_window._should_use_web_preview", lambda: False
    )
    drawing = tmp_path / f"drawing{suffix}"
    drawing.write_text(initial, encoding="utf-8")
    write_recovery(drawing, recovered, initial)

    class UseRecoveryDialog:
        Accepted = 1

        def __init__(self, local_text, remote_text, *_args, **_kwargs):
            assert local_text == initial
            assert remote_text == recovered
            self.selected_source = "remote"

        def exec(self):
            return 1

        def merged_text(self):
            return recovered

    monkeypatch.setattr(f"{module_name}.MergeConflictDialog", UseRecoveryDialog)
    window = editor_class(str(drawing))
    qtbot.addWidget(window)
    window.show()
    if isinstance(window, PlantUMLEditorWindow):
        _wait_for(qapp, lambda: window._startup_initialized)

    assert window.editor.toPlainText() == recovered
    assert drawing.read_text(encoding="utf-8") == initial
    assert window._is_dirty()

    assert window._save_file()
    assert drawing.read_text(encoding="utf-8") == recovered
    assert load_recovery(drawing) is None
    window.close()


def test_plantuml_editor_without_ai_has_single_preview_pane(qapp, monkeypatch, tmp_path: Path):
    _patch_common_editor_deps(monkeypatch)
    monkeypatch.setattr(
        "sp.app.plantuml_renderer.PlantUMLRenderer.render_svg",
        lambda self, text: PlantumlRenderResult(success=False, error_message="stub"),
    )

    file_path = tmp_path / "sample.puml"
    file_path.write_text("@startuml\nAlice -> Bob\n@enduml\n", encoding="utf-8")

    window = PlantUMLEditorWindow(str(file_path))

    assert window._vertical_splitter.count() == 1

    window.close()


def test_mermaid_editor_defers_initial_render_until_window_is_shown(qapp, monkeypatch, tmp_path: Path):
    _patch_common_editor_deps(monkeypatch)
    monkeypatch.setattr("sp.app.ui.mermaid_editor_window._inline_preview_preference_enabled", lambda: True)
    monkeypatch.setattr("sp.app.ui.mermaid_editor_window._should_use_web_preview", lambda: False)
    calls: list[str] = []

    def fake_render_png(self, text, **kwargs):
        calls.append(text)
        return MermaidRenderResult(success=False, error_message="PNG unavailable")

    monkeypatch.setattr("sp.app.mermaid_renderer.MermaidRenderer.render_png", fake_render_png)
    monkeypatch.setattr("sp.app.mermaid_renderer.MermaidRenderer.render_svg",
                        lambda *a, **kw: MermaidRenderResult(success=False, error_message="stub"))

    file_path = tmp_path / "sample.mmd"
    file_path.write_text("flowchart TD\n  A --> B\n", encoding="utf-8")

    window = MermaidEditorWindow(str(file_path))
    assert calls == []

    window.show()
    _wait_for(qapp, lambda: len(calls) == 1)
    window.close()


def test_mermaid_qwebengine_load_applies_linux_env_first(monkeypatch):
    calls: list[str] = []

    monkeypatch.setattr(mermaid_editor_window, "_QWEBENGINE_VIEW_CLASS", None)
    monkeypatch.setattr(mermaid_editor_window, "_QWEBENGINE_IMPORT_ATTEMPTED", False)

    def fake_configure() -> None:
        calls.append("configure")

    def fake_import(name, globals=None, locals=None, fromlist=(), level=0):
        if name == "PySide6.QtWebEngineWidgets":
            calls.append("import")

            class FakeWebEngineView:
                pass

            class FakeModule:
                QWebEngineView = FakeWebEngineView

            return FakeModule()
        return original_import(name, globals, locals, fromlist, level)

    monkeypatch.setattr(mermaid_editor_window, "_configure_linux_webengine_env", fake_configure)
    original_import = __import__
    monkeypatch.setattr("builtins.__import__", fake_import)

    result = mermaid_editor_window._load_qwebengine_view_class()

    assert result is not None
    assert calls == ["configure", "import"]


def test_mermaid_linux_inline_uses_split_preview_without_webengine_import(monkeypatch):
    imports: list[str] = []
    monkeypatch.setattr(mermaid_editor_window.sys, "platform", "linux")
    monkeypatch.setenv("SP_ENABLE_MERMAID_WEB_PREVIEW", "1")
    monkeypatch.delenv("SP_MERMAID_ALLOW_INPROCESS_WEBENGINE", raising=False)
    monkeypatch.setattr(mermaid_editor_window, "_QWEBENGINE_VIEW_CLASS", None)
    monkeypatch.setattr(mermaid_editor_window, "_QWEBENGINE_IMPORT_ATTEMPTED", False)

    def fake_import(name, globals=None, locals=None, fromlist=(), level=0):
        if name == "PySide6.QtWebEngineWidgets":
            imports.append(name)
            raise AssertionError("Mermaid should not import in-process WebEngine on Linux by default")
        return original_import(name, globals, locals, fromlist, level)

    original_import = __import__
    monkeypatch.setattr("builtins.__import__", fake_import)

    assert mermaid_editor_window._should_use_web_preview() is False
    assert imports == []


def test_mermaid_macos_inline_uses_split_preview_without_webengine_import(monkeypatch):
    imports: list[str] = []
    monkeypatch.setattr(mermaid_editor_window.sys, "platform", "darwin")
    monkeypatch.setenv("SP_ENABLE_MERMAID_WEB_PREVIEW", "1")
    monkeypatch.delenv("SP_MERMAID_ALLOW_INPROCESS_WEBENGINE", raising=False)
    monkeypatch.setattr(mermaid_editor_window, "_QWEBENGINE_VIEW_CLASS", None)
    monkeypatch.setattr(mermaid_editor_window, "_QWEBENGINE_IMPORT_ATTEMPTED", False)

    def fake_import(name, globals=None, locals=None, fromlist=(), level=0):
        if name == "PySide6.QtWebEngineWidgets":
            imports.append(name)
            raise AssertionError("Mermaid should not import in-process WebEngine on macOS by default")
        return original_import(name, globals, locals, fromlist, level)

    original_import = __import__
    monkeypatch.setattr("builtins.__import__", fake_import)

    assert mermaid_editor_window._should_use_web_preview() is False
    assert imports == []


def test_mermaid_macos_allows_explicit_inprocess_webengine_opt_in(monkeypatch):
    sentinel = object()
    monkeypatch.setattr(mermaid_editor_window.sys, "platform", "darwin")
    monkeypatch.setattr(mermaid_editor_window, "_inline_preview_preference_enabled", lambda: True)
    monkeypatch.delenv("SP_MERMAID_DISABLE_INPROCESS_WEBENGINE", raising=False)
    monkeypatch.setenv("SP_MERMAID_ALLOW_INPROCESS_WEBENGINE", "1")
    monkeypatch.setattr(mermaid_editor_window, "_load_qwebengine_view_class", lambda: sentinel)

    assert mermaid_editor_window._should_use_web_preview() is True


def test_mermaid_windows_uses_inline_webengine_when_available(monkeypatch):
    sentinel = object()
    monkeypatch.setattr(mermaid_editor_window.sys, "platform", "win32")
    monkeypatch.setattr(mermaid_editor_window, "_inline_preview_preference_enabled", lambda: True)
    monkeypatch.delenv("SP_MERMAID_DISABLE_INPROCESS_WEBENGINE", raising=False)
    monkeypatch.setattr(mermaid_editor_window, "_load_qwebengine_view_class", lambda: sentinel)

    assert mermaid_editor_window._should_use_web_preview() is True


def test_folder_navigator_webengine_guard_keeps_native_inline_preview(monkeypatch):
    monkeypatch.setattr(
        mermaid_editor_window.config,
        "load_mermaid_inline_web_preview",
        lambda: True,
    )
    monkeypatch.setenv("SP_MERMAID_DISABLE_INPROCESS_WEBENGINE", "1")
    monkeypatch.delenv("SP_DISABLE_MERMAID_WEB_PREVIEW", raising=False)
    monkeypatch.delenv("SP_ENABLE_MERMAID_WEB_PREVIEW", raising=False)
    monkeypatch.setattr(
        mermaid_editor_window,
        "_load_qwebengine_view_class",
        lambda: (_ for _ in ()).throw(AssertionError("WebEngine must not load")),
    )

    assert mermaid_editor_window._inline_preview_preference_enabled() is True
    assert mermaid_editor_window._should_use_web_preview() is False


def test_mermaid_inline_default_is_enabled(monkeypatch):
    monkeypatch.setattr("sp.app.config._read_global_config", lambda: {})

    assert mermaid_editor_window.config.load_mermaid_inline_web_preview() is True


def test_mermaid_linux_constructor_uses_inline_preview_column(monkeypatch, tmp_path: Path):
    _patch_common_editor_deps(monkeypatch)
    monkeypatch.setattr(mermaid_editor_window.sys, "platform", "linux")
    monkeypatch.setenv("SP_ENABLE_MERMAID_WEB_PREVIEW", "1")
    monkeypatch.delenv("SP_MERMAID_ALLOW_INPROCESS_WEBENGINE", raising=False)
    monkeypatch.setattr("sp.app.ui.mermaid_editor_window.config.load_mermaid_inline_web_preview", lambda: True)
    monkeypatch.setattr("sp.app.ui.mermaid_editor_window._should_use_web_preview", lambda: False)
    file_path = tmp_path / "sample.mmd"
    file_path.write_text("flowchart TD\n  A --> B\n", encoding="utf-8")

    window = MermaidEditorWindow(str(file_path))

    assert window._external_browser_preview is False
    assert window._use_web_preview is False
    assert window.preview_web is None
    assert window._vertical_splitter is not None
    window.close()


def test_excalidraw_attachment_double_click_emits_editor_request(qtbot, tmp_path: Path):
    panel = AttachmentsPanel()
    qtbot.addWidget(panel)
    drawing = tmp_path / "sample.excalidraw"
    drawing.write_text('{"type":"excalidraw","elements":[]}', encoding="utf-8")
    item = QListWidgetItem("sample.excalidraw")
    item.setData(Qt.UserRole, str(drawing))
    requested: list[str] = []
    panel.excalidrawEditorRequested.connect(requested.append)

    panel._open_attachment(item)

    assert requested == [str(drawing)]


def test_create_new_excalidraw_attachment_creates_file_and_opens(qtbot, monkeypatch, tmp_path: Path):
    page = tmp_path / "Page.md"
    page.write_text("# Page\n", encoding="utf-8")
    panel = AttachmentsPanel()
    qtbot.addWidget(panel)
    panel.current_page_path = page
    requested: list[str] = []
    panel.excalidrawEditorRequested.connect(requested.append)
    monkeypatch.setattr(QInputDialog, "getText", lambda *args, **kwargs: ("sketch", True))

    panel._create_new_excalidraw()

    drawing = tmp_path / "sketch.excalidraw"
    assert drawing.exists()
    assert '"type": "excalidraw"' in drawing.read_text(encoding="utf-8")
    assert requested == [str(drawing)]


def test_excalidraw_poc_window_loads_local_url(qapp, monkeypatch, tmp_path: Path):
    loaded: list[str] = []

    class FakeWebView(QWidget):
        def __init__(self, parent=None):
            super().__init__(parent)

        def load(self, url):
            loaded.append(url.toString())

    monkeypatch.setattr(excalidraw_window, "_load_qwebengine_view_class", lambda: FakeWebView)
    drawing = tmp_path / "sample.excalidraw"
    drawing.write_text('{"type":"excalidraw","elements":[]}', encoding="utf-8")

    window = ExcalidrawWindow(str(drawing), base_url="http://127.0.0.1:4777")

    assert loaded == ["http://127.0.0.1:4777/excalidraw/poc"]
    window.close()


def test_excalidraw_disable_flag_skips_webengine_import(monkeypatch):
    imports: list[str] = []
    monkeypatch.setenv("SP_DISABLE_EXCALIDRAW_WEBENGINE", "1")
    monkeypatch.setattr(excalidraw_window, "_QWEBENGINE_VIEW_CLASS", None)
    monkeypatch.setattr(excalidraw_window, "_QWEBENGINE_IMPORT_ATTEMPTED", False)

    def fake_import(name, globals=None, locals=None, fromlist=(), level=0):
        if name == "PySide6.QtWebEngineWidgets":
            imports.append(name)
            raise AssertionError("QtWebEngine should not be imported when disabled")
        return original_import(name, globals, locals, fromlist, level)

    original_import = __import__
    monkeypatch.setattr("builtins.__import__", fake_import)

    assert excalidraw_window._load_qwebengine_view_class() is None
    assert imports == []


def test_webengine_safe_profile_sets_software_rendering(monkeypatch):
    monkeypatch.setattr(webengine_env.sys, "platform", "linux")
    for name in (
        "SP_WEBENGINE_PROFILE",
        "QT_OPENGL",
        "QTWEBENGINE_DISABLE_SANDBOX",
        "QTWEBENGINE_CHROMIUM_FLAGS",
        "SP_WEBENGINE_EXTRA_FLAGS",
    ):
        monkeypatch.delenv(name, raising=False)

    webengine_env.configure_linux_webengine_env()

    assert os_environ("QT_OPENGL") == "software"
    assert os_environ("QTWEBENGINE_DISABLE_SANDBOX") == "1"
    flags = os_environ("QTWEBENGINE_CHROMIUM_FLAGS")
    assert "--use-gl=swiftshader" not in flags
    assert "--disable-vulkan" in flags
    assert "--disable-gpu" in flags


def test_webengine_xcb_profile_sets_platform(monkeypatch):
    monkeypatch.setattr(webengine_env.sys, "platform", "linux")
    monkeypatch.setenv("SP_WEBENGINE_PROFILE", "xcb")
    monkeypatch.delenv("QT_QPA_PLATFORM", raising=False)
    monkeypatch.delenv("QTWEBENGINE_CHROMIUM_FLAGS", raising=False)

    webengine_env.configure_linux_webengine_env()

    assert os_environ("QT_QPA_PLATFORM") == "xcb"
    assert "--no-sandbox" in os_environ("QTWEBENGINE_CHROMIUM_FLAGS")


def test_webengine_swiftshader_profile_does_not_disable_gpu(monkeypatch):
    monkeypatch.setattr(webengine_env.sys, "platform", "linux")
    monkeypatch.setenv("SP_WEBENGINE_PROFILE", "swiftshader")
    monkeypatch.delenv("QTWEBENGINE_CHROMIUM_FLAGS", raising=False)

    webengine_env.configure_linux_webengine_env()

    flags = os_environ("QTWEBENGINE_CHROMIUM_FLAGS")
    assert "--use-gl=swiftshader" in flags
    assert "--disable-gpu" not in flags


def os_environ(name: str) -> str:
    import os

    return os.getenv(name, "")


def test_excalidraw_poc_route_serves_minimal_local_page():
    from sp.server.api import excalidraw_poc

    response = excalidraw_poc()
    content = response.body.decode("utf-8")
    assert response.status_code == 200
    assert "StillPoint Excalidraw POC" in content
    assert "foxnews" not in content.lower()


def test_excalidraw_api_loads_and_saves_scene(monkeypatch, tmp_path: Path):
    monkeypatch.setattr(server_api.vault_state, "get_root", lambda: tmp_path)
    drawing = tmp_path / "Design" / "drawing.excalidraw"
    drawing.parent.mkdir()
    drawing.write_text(
        json.dumps({"type": "excalidraw", "version": 2, "elements": [], "appState": {}, "files": {}}),
        encoding="utf-8",
    )

    loaded = server_api.excalidraw_load("/Design/drawing.excalidraw")

    assert loaded["path"] == "/Design/drawing.excalidraw"
    assert loaded["title"] == "drawing.excalidraw"
    assert loaded["scene"]["type"] == "excalidraw"

    payload = server_api.ExcalidrawSavePayload(
        path="/Design/drawing.excalidraw",
        scene={"elements": [{"id": "one", "type": "rectangle"}]},
    )
    saved = server_api.excalidraw_save(payload)

    assert saved["ok"] is True
    persisted = json.loads(drawing.read_text(encoding="utf-8"))
    assert persisted["type"] == "excalidraw"
    assert persisted["elements"][0]["id"] == "one"


def test_excalidraw_api_loads_empty_file_as_blank_canvas(monkeypatch, tmp_path: Path):
    monkeypatch.setattr(server_api.vault_state, "get_root", lambda: tmp_path)
    drawing = tmp_path / "blank.excalidraw"
    drawing.touch()

    loaded = server_api.excalidraw_load("/blank.excalidraw")

    assert loaded["title"] == "blank.excalidraw"
    assert loaded["scene"] == {
        "type": "excalidraw",
        "version": 2,
        "source": "stillpoint",
        "elements": [],
        "appState": {},
        "files": {},
    }
    # Loading is non-destructive; the editor persists the initialized scene
    # on its first save.
    assert drawing.read_bytes() == b""


def test_excalidraw_api_load_repairs_incomplete_saved_scene(monkeypatch, tmp_path: Path):
    monkeypatch.setattr(server_api.vault_state, "get_root", lambda: tmp_path)
    drawing = tmp_path / "broken.excalidraw"
    drawing.write_text(
        json.dumps(
            {
                "type": "excalidraw",
                "version": 2,
                "elements": [{"id": "arrow", "type": "arrow", "x": 0, "y": 0}],
                "appState": {},
                "files": {},
            }
        ),
        encoding="utf-8",
    )

    loaded = server_api.excalidraw_load("/broken.excalidraw")

    arrow = loaded["scene"]["elements"][0]
    assert arrow["groupIds"] == []
    assert len(arrow["points"]) == 2
    assert arrow["boundElements"] is None


def test_excalidraw_api_rejects_paths_outside_vault(monkeypatch, tmp_path: Path):
    monkeypatch.setattr(server_api.vault_state, "get_root", lambda: tmp_path)

    try:
        server_api.excalidraw_load("/../outside.excalidraw")
    except server_api.HTTPException as exc:
        assert exc.status_code == 400
    else:
        raise AssertionError("Expected path traversal to be rejected")


def test_excalidraw_external_grant_scopes_load_save_and_preview_to_one_file(
        monkeypatch, tmp_path: Path):
    vault = tmp_path / "vault"
    vault.mkdir()
    external = tmp_path / "outside" / "board.excalidraw"
    external.parent.mkdir()
    external.write_text(
        json.dumps({"type": "excalidraw", "elements": [], "appState": {}, "files": {}}),
        encoding="utf-8",
    )
    monkeypatch.setattr(server_api.vault_state, "get_root", lambda: vault)
    grant_id, expires_in = server_api._register_external_excalidraw_path(str(external))
    granted_path = f"external:{grant_id}"
    try:
        assert expires_in == server_api._EXCALIDRAW_EXTERNAL_GRANT_TTL_SECONDS
        loaded = server_api.excalidraw_load(granted_path)
        assert loaded["path"] == granted_path
        assert loaded["title"] == external.name

        server_api.excalidraw_save(server_api.ExcalidrawSavePayload(
            path=granted_path,
            scene={"elements": [{"id": "external-box", "type": "rectangle"}]},
        ))
        assert json.loads(external.read_text(encoding="utf-8"))["elements"][0]["id"] == "external-box"

        png = b"\x89PNG\r\n\x1a\n" + b"external-preview"
        preview = server_api.excalidraw_save_preview(
            server_api.ExcalidrawPreviewPayload(
                path=granted_path,
                png_base64=base64.b64encode(png).decode("ascii"),
            )
        )
        assert preview["preview_path"] == "board.excalidraw.png"
        assert external.with_name("board.excalidraw.png").read_bytes() == png
    finally:
        with server_api._EXCALIDRAW_EXTERNAL_GRANT_LOCK:
            server_api._EXCALIDRAW_EXTERNAL_GRANTS.pop(grant_id, None)

    try:
        server_api.excalidraw_load(granted_path)
    except server_api.HTTPException as exc:
        assert exc.status_code == 404
    else:
        raise AssertionError("Expected revoked external grant to be rejected")


def test_excalidraw_external_grant_endpoint_requires_local_ui_token(
        monkeypatch, tmp_path: Path):
    from starlette.requests import Request

    drawing = tmp_path / "outside.excalidraw"
    drawing.write_text('{"type":"excalidraw","elements":[]}', encoding="utf-8")
    monkeypatch.setattr(server_api, "_LOCAL_UI_TOKEN", "local-secret")
    user = server_api.AuthModels.UserInfo(
        username="admin", is_admin=True, can_write=True,
        role="admin", perm="read_write",
    )

    def request(token=None):
        headers = [] if token is None else [(b"x-local-ui-token", token.encode())]
        return Request({
            "type": "http",
            "method": "POST",
            "path": "/api/excalidraw/external-grant",
            "headers": headers,
            "client": ("127.0.0.1", 12345),
            "server": ("127.0.0.1", 8765),
            "scheme": "http",
        })

    payload = server_api.ExcalidrawExternalGrantPayload(path=str(drawing))
    try:
        server_api.excalidraw_external_grant_create(request(), payload, user)
    except server_api.HTTPException as exc:
        assert exc.status_code == 403
    else:
        raise AssertionError("Expected missing local UI token to be rejected")

    created = server_api.excalidraw_external_grant_create(
        request("local-secret"), payload, user
    )
    grant_id = created["grant_id"]
    assert created["path"] == f"external:{grant_id}"
    revoked = server_api.excalidraw_external_grant_revoke(
        grant_id, request("local-secret"), user
    )
    assert revoked == {"ok": True, "revoked": True}


def test_excalidraw_preview_writes_png_sidecar(monkeypatch, tmp_path: Path):
    monkeypatch.setattr(server_api.vault_state, "get_root", lambda: tmp_path)
    png = b"\x89PNG\r\n\x1a\n" + b"stillpoint"
    payload = server_api.ExcalidrawPreviewPayload(
        path="/drawing.excalidraw",
        png_base64=base64.b64encode(png).decode("ascii"),
    )

    result = server_api.excalidraw_save_preview(payload)

    assert result == {"ok": True, "preview_path": "/drawing.excalidraw.png"}
    assert (tmp_path / "drawing.excalidraw.png").read_bytes() == png


def test_excalidraw_ai_parses_fenced_full_scene_response():
    response = """```json
{"type":"excalidraw","version":2,"elements":[{"id":"box"}],"appState":{},"files":{}}
```"""

    scene = server_api._parse_excalidraw_ai_scene(response)

    assert scene["type"] == "excalidraw"
    assert scene["elements"][0]["id"] == "box"
    assert scene["elements"][0]["type"] == "rectangle"
    assert scene["elements"][0]["groupIds"] == []
    assert scene["files"] == {}


def test_excalidraw_ai_neutralizes_generated_fractional_indices():
    response = json.dumps(
        {
            "type": "excalidraw",
            "version": 2,
            "elements": [{"id": "box", "index": "p9"}],
            "appState": {},
            "files": {},
        }
    )

    scene = server_api._parse_excalidraw_ai_scene(response)

    assert scene["elements"][0]["index"] is None


def test_excalidraw_ai_fills_required_element_arrays():
    response = json.dumps(
        {
            "type": "excalidraw",
            "version": 2,
            "elements": [
                {"id": "box", "type": "rectangle", "x": 10, "y": 20},
                {"id": "arrow", "type": "arrow", "x": 0, "y": 0},
                {"id": "label", "type": "text", "x": 5, "y": 5, "text": "Hello"},
            ],
            "appState": {},
            "files": {},
        }
    )

    scene = server_api._parse_excalidraw_ai_scene(response)

    box, arrow, label = scene["elements"]
    assert box["groupIds"] == []
    assert box["boundElements"] is None
    assert box["width"] == 100.0
    assert len(arrow["points"]) == 2
    assert arrow["startBinding"] is None
    assert arrow["endBinding"] is None
    assert label["originalText"] == "Hello"
    assert label["lineHeight"] == 1.25


def test_excalidraw_ai_scene_size_counts_bytes_and_elements():
    scene = {
        "type": "excalidraw",
        "version": 2,
        "elements": [{"id": str(index)} for index in range(3)],
        "appState": {},
        "files": {},
    }

    size_bytes, element_count = server_api._excalidraw_ai_scene_size(scene)

    assert size_bytes > 0
    assert element_count == 3


def test_excalidraw_summary_path_uses_filename_sidecar(tmp_path: Path):
    target = tmp_path / "folder" / "diagram.excalidraw"

    summary_path = server_api._excalidraw_summary_path(target)

    assert summary_path == tmp_path / "folder" / "diagram-summary.json"


def test_excalidraw_summary_parser_accepts_fenced_json():
    response = """```json
{"title":"Order Flow","diagram_type":"Integration Architecture","summary":"Orders move through the platform."}
```"""

    summary = server_api._parse_excalidraw_summary(response)

    assert summary["title"] == "Order Flow"
    assert summary["diagram_type"] == "Integration Architecture"


def test_excalidraw_summary_load_reports_missing_and_existing(monkeypatch, tmp_path: Path):
    monkeypatch.setattr(server_api.vault_state, "get_root", lambda: tmp_path)
    drawing = tmp_path / "diagram.excalidraw"
    drawing.write_text(json.dumps({"type": "excalidraw", "version": 2, "elements": [], "appState": {}, "files": {}}), encoding="utf-8")

    missing = server_api.excalidraw_summary_load("/diagram.excalidraw")

    assert missing["exists"] is False
    assert missing["summary_path"] == "/diagram-summary.json"

    (tmp_path / "diagram-summary.json").write_text(json.dumps({"title": "Diagram"}), encoding="utf-8")

    existing = server_api.excalidraw_summary_load("/diagram.excalidraw")

    assert existing["exists"] is True
    assert existing["summary"] == {"title": "Diagram"}


def test_excalidraw_summary_generate_writes_sidecar(monkeypatch, tmp_path: Path):
    monkeypatch.setattr(server_api.vault_state, "get_root", lambda: tmp_path)
    monkeypatch.setattr(server_api.config, "load_enable_ai_chats", lambda: True)
    monkeypatch.setattr(server_api, "_get_ai_server", lambda name: {"name": "Test AI", "default_model": "test-model"})
    monkeypatch.setattr(server_api, "_available_ai_models", lambda server: ["test-model"])
    drawing = tmp_path / "diagram.excalidraw"
    drawing.write_text(json.dumps({"type": "excalidraw", "version": 2, "elements": [], "appState": {}, "files": {}}), encoding="utf-8")

    def fake_request(server, messages, model):
        assert "enterprise architecture analyst" in messages[0]["content"]
        assert "Current Excalidraw scene JSON" in messages[1]["content"]
        return json.dumps({"title": "Diagram", "diagram_type": "Whiteboard", "summary": "A small diagram."})

    monkeypatch.setattr(server_api, "_request_excalidraw_ai_content", fake_request)
    payload = server_api.ExcalidrawSummaryPayload(
        path="/diagram.excalidraw",
        scene={"type": "excalidraw", "version": 2, "elements": [], "appState": {}, "files": {}},
        server="Test AI",
        model="test-model",
    )

    result = server_api.excalidraw_summary_generate(payload)

    assert result["ok"] is True
    assert result["summary_path"] == "/diagram-summary.json"
    assert json.loads((tmp_path / "diagram-summary.json").read_text(encoding="utf-8"))["title"] == "Diagram"


def test_excalidraw_chat_uses_summary_context_without_scene(monkeypatch, tmp_path: Path):
    monkeypatch.setattr(server_api.vault_state, "get_root", lambda: tmp_path)
    monkeypatch.setattr(server_api.config, "load_enable_ai_chats", lambda: True)
    monkeypatch.setattr(server_api, "_get_ai_server", lambda name: {"name": "Test AI", "default_model": "test-model"})
    monkeypatch.setattr(server_api, "_available_ai_models", lambda server: ["test-model"])
    drawing = tmp_path / "diagram.excalidraw"
    drawing.write_text(json.dumps({"type": "excalidraw", "version": 2, "elements": [], "appState": {}, "files": {}}), encoding="utf-8")
    (tmp_path / "diagram-summary.json").write_text(json.dumps({"title": "Orders", "summary": "OMS owns order flow."}), encoding="utf-8")

    def fake_request(server, messages, model):
        content = messages[1]["content"]
        assert "Excalidraw architecture summary JSON" in content
        assert "OMS owns order flow" in content
        assert "Current Excalidraw scene JSON" not in content
        assert messages[2] == {"role": "user", "content": "Earlier question"}
        assert messages[3] == {"role": "assistant", "content": "Earlier answer"}
        assert messages[-1] == {"role": "user", "content": "What owns order flow?"}
        return "The diagram says OMS owns order flow."

    monkeypatch.setattr(server_api, "_request_excalidraw_ai_content", fake_request)
    payload = server_api.ExcalidrawChatPayload(
        path="/diagram.excalidraw",
        prompt="What owns order flow?",
        history=[
            {"role": "system", "content": "ignore me"},
            {"role": "user", "content": "Earlier question"},
            {"role": "assistant", "content": "Earlier answer"},
        ],
    )

    result = server_api.excalidraw_chat(payload)

    assert result["reply"] == "The diagram says OMS owns order flow."


def test_excalidraw_draw_rewrite_endpoint_returns_sanitized_scene(monkeypatch, tmp_path: Path):
    monkeypatch.setattr(server_api.vault_state, "get_root", lambda: tmp_path)
    monkeypatch.setattr(server_api.config, "load_enable_ai_chats", lambda: True)
    monkeypatch.setattr(server_api, "_get_ai_server", lambda name: {"name": "Test AI", "default_model": "test-model"})
    monkeypatch.setattr(server_api, "_available_ai_models", lambda server: ["test-model"])

    def fake_request(server, messages, model):
        assert "You are editing an Excalidraw scene" in messages[0]["content"]
        assert "User request: rewrite it" in messages[1]["content"]
        return json.dumps(
            {
                "type": "excalidraw",
                "version": 2,
                "elements": [{"id": "box", "index": "p9"}],
                "appState": {},
                "files": {},
            }
        )

    monkeypatch.setattr(server_api, "_request_excalidraw_ai_content", fake_request)
    payload = server_api.ExcalidrawAiRewritePayload(
        path="/diagram.excalidraw",
        prompt="rewrite it",
        scene={"type": "excalidraw", "version": 2, "elements": [], "appState": {}, "files": {}},
    )

    result = server_api.excalidraw_ai_rewrite(payload)

    assert result["ok"] is True
    assert result["scene"]["elements"][0]["id"] == "box"
    assert result["scene"]["elements"][0]["index"] is None


def test_mermaid_external_browser_html_includes_export_controls(monkeypatch, tmp_path: Path):
    _patch_common_editor_deps(monkeypatch)
    monkeypatch.setattr("sp.app.ui.mermaid_editor_window._inline_preview_preference_enabled", lambda: False)
    monkeypatch.setattr("sp.app.ui.mermaid_editor_window._should_use_web_preview", lambda: False)

    file_path = tmp_path / "sample.mmd"
    file_path.write_text("flowchart TD\n  A --> B\n", encoding="utf-8")

    window = MermaidEditorWindow(str(file_path))
    html = window._build_mermaid_html("flowchart TD\n  A --> B\n", include_browser_controls=True)

    assert 'id="browser-controls"' in html
    assert 'id="zoom-out-btn"' in html
    assert 'id="zoom-in-btn"' in html
    assert 'id="fit-btn"' in html
    assert 'id="save-svg-btn"' in html
    assert 'id="export-png-btn"' in html
    assert 'id="copy-svg-btn"' in html
    assert 'id="copy-png-btn"' in html
    assert "const includeBrowserControls = true;" in html
    assert "flowchart: { htmlLabels: true }" in html
    assert "sequence: { wrap: true, wrapPadding: 12 }" in html
    assert "fontFamily: 'Arial, Helvetica" in html
    assert "const windowsPlatform = /Win/.test(navigator.platform || '');" in html
    assert "const primaryModifier = event.ctrlKey || event.metaKey;" in html
    assert "Local Mermaid runtime:" in html
    assert "CDN fallback:" in html
    assert "const payloadJsUrl = \"\";" in html
    assert "const serializer = new XMLSerializer();" in html
    assert "svg.style.width = `${viewBox.width}px`;" in html
    assert "position: absolute; left: 0; top: 0;" in html
    assert "scheduleFitDiagram(1.12);" in html

    window.close()


def test_mermaid_browser_preview_uses_system_browser_when_inline_disabled(monkeypatch, tmp_path: Path):
    _patch_common_editor_deps(monkeypatch)
    monkeypatch.setattr("sp.app.ui.mermaid_editor_window.sys.platform", "linux")
    monkeypatch.setattr("sp.app.ui.mermaid_editor_window._inline_preview_preference_enabled", lambda: False)
    monkeypatch.setattr("sp.app.ui.mermaid_editor_window._should_use_web_preview", lambda: False)
    opened: list[str] = []

    monkeypatch.setattr(
        "sp.app.ui.mermaid_editor_window.QDesktopServices.openUrl",
        lambda url: opened.append(url.toString()),
    )
    file_path = tmp_path / "sample.mmd"
    file_path.write_text("flowchart TD\n  A --> B\n", encoding="utf-8")

    window = MermaidEditorWindow(str(file_path))
    window._open_browser_preview_url("file:///tmp/preview.html")

    assert opened == ["file:///tmp/preview.html"]
    assert window._external_browser_preview is True
    window.close()


def test_mermaid_inline_html_omits_browser_controls_by_default(monkeypatch, tmp_path: Path):
    _patch_common_editor_deps(monkeypatch)
    monkeypatch.setattr("sp.app.ui.mermaid_editor_window._inline_preview_preference_enabled", lambda: True)
    monkeypatch.setattr("sp.app.ui.mermaid_editor_window._should_use_web_preview", lambda: False)

    file_path = tmp_path / "sample.mmd"
    file_path.write_text("flowchart TD\n  A --> B\n", encoding="utf-8")

    window = MermaidEditorWindow(str(file_path))
    html = window._build_mermaid_html("flowchart TD\n  A --> B\n")

    assert "const includeBrowserControls = false;" in html

    window.close()


def test_mermaid_inline_html_prefers_pre_rendered_cli_svg(monkeypatch, tmp_path: Path):
    _patch_common_editor_deps(monkeypatch)
    monkeypatch.setattr("sp.app.ui.mermaid_editor_window._inline_preview_preference_enabled", lambda: True)
    monkeypatch.setattr("sp.app.ui.mermaid_editor_window._should_use_web_preview", lambda: False)
    file_path = tmp_path / "sample.mmd"
    file_path.write_text("flowchart TD\n  A --> B\n", encoding="utf-8")
    window = MermaidEditorWindow(str(file_path))
    svg = '<svg xmlns="http://www.w3.org/2000/svg"><rect fill="#dbeafe"/></svg>'

    html = window._build_mermaid_html("", pre_rendered_svg=svg)

    assert "const initialPreRenderedSvg =" in html
    assert "Rendered by Mermaid CLI" in html
    assert "#dbeafe" in html
    assert "host.innerHTML = initialPreRenderedSvg" in html
    window.close()


def test_mermaid_inline_html_displays_cli_png_and_keeps_svg_for_export(monkeypatch, tmp_path: Path):
    _patch_common_editor_deps(monkeypatch)
    monkeypatch.setattr("sp.app.ui.mermaid_editor_window._inline_preview_preference_enabled", lambda: True)
    monkeypatch.setattr("sp.app.ui.mermaid_editor_window._should_use_web_preview", lambda: False)
    file_path = tmp_path / "sample.mmd"
    file_path.write_text("sequenceDiagram\n  A->>B: Hello\n", encoding="utf-8")
    window = MermaidEditorWindow(str(file_path))
    svg = '<svg xmlns="http://www.w3.org/2000/svg"><text>Export me</text></svg>'
    png_data_url = "data:image/png;base64,iVBORw0KGgo="

    html = window._build_mermaid_html(
        "",
        pre_rendered_svg=svg,
        pre_rendered_png_data_url=png_data_url,
    )

    assert "const initialPreRenderedPngDataUrl" in html
    assert png_data_url in html
    assert "await showPreRenderedPng(initialPreRenderedPngDataUrl)" in html
    assert "let preRenderedSvgText = initialPreRenderedSvg" in html
    assert "Export me" in html
    window.close()


def test_mermaid_fit_scales_cli_raster_to_visible_viewport(monkeypatch, tmp_path: Path, qapp):
    from PySide6.QtGui import QPixmap

    _patch_common_editor_deps(monkeypatch)
    monkeypatch.setattr("sp.app.ui.mermaid_editor_window._inline_preview_preference_enabled", lambda: True)
    monkeypatch.setattr("sp.app.ui.mermaid_editor_window._should_use_web_preview", lambda: False)
    file_path = tmp_path / "wide.mmd"
    file_path.write_text("flowchart LR\n  A --> B\n", encoding="utf-8")
    window = MermaidEditorWindow(str(file_path))
    window.resize(1000, 600)
    window.show()
    qapp.processEvents()
    window.preview_pixmap = QPixmap(2000, 1000)
    window.preview_pixmap.fill()

    window._reset_preview_view()
    qapp.processEvents()

    displayed = window.preview_label.display_size
    viewport = window.preview_scroll_area.viewport().size()
    assert window._preview_fit_mode is True
    assert displayed.width() <= viewport.width()
    assert displayed.height() <= viewport.height()
    assert displayed.width() >= viewport.width() - 8 or displayed.height() >= viewport.height() - 8

    window._zoom_in_preview()
    assert window._preview_fit_mode is False
    window.close()


def test_mermaid_external_browser_html_can_embed_pre_rendered_png(monkeypatch, tmp_path: Path):
    _patch_common_editor_deps(monkeypatch)
    monkeypatch.setattr("sp.app.ui.mermaid_editor_window._inline_preview_preference_enabled", lambda: False)
    monkeypatch.setattr("sp.app.ui.mermaid_editor_window._should_use_web_preview", lambda: False)

    file_path = tmp_path / "sample.mmd"
    file_path.write_text("flowchart TD\n  A --> B\n", encoding="utf-8")

    window = MermaidEditorWindow(str(file_path))
    html = window._build_mermaid_html(
        "flowchart TD\n  A --> B\n",
        include_browser_controls=True,
        payload_js_url="file:///tmp/preview_payload.js",
    )

    assert "const payloadJsUrl = \"file:///tmp/preview_payload.js\";" in html

    window.close()


def test_prepare_svg_for_export_replaces_foreignobject_labels_with_svg_text():
    renderer = MermaidRenderer()
    source = (
        '<svg xmlns="http://www.w3.org/2000/svg">'
        '<g class="label" transform="translate(10, 20)">'
        '<foreignObject width="120" height="40">'
        '<div xmlns="http://www.w3.org/1999/xhtml"><span><p>Hello<br />World</p></span></div>'
        '</foreignObject>'
        '</g>'
        '</svg>'
    )

    exported = renderer.prepare_svg_for_export(source)

    assert "<foreignObject" not in exported
    assert "<text" in exported
    assert "Hello" in exported
    assert "World" in exported


def test_prepare_mermaid_text_preserves_styling_and_fixes_duplicate_line_breaks():
    renderer = MermaidRenderer()
    source = (
        "flowchart TD\n"
        "    A[Line 1<br/>\\nLine 2] --> B[End]\n"
        "    classDef accent fill:#f00,stroke:#000\n"
        "    class A accent\n"
        "    style A fill:#fff,stroke:#333\n"
        "    linkStyle 0 stroke:#999\n"
    )

    prepared = renderer._prepare_mermaid_text(source)

    assert "classDef accent" in prepared
    assert "class A accent" in prepared
    assert "style A" in prepared
    assert "linkStyle" in prepared
    assert "Line 1<br/>Line 2" in prepared


def test_qtsvg_normalization_converts_mindmap_foreignobject_labels():
    renderer = MermaidRenderer()
    source = (
        '<svg xmlns="http://www.w3.org/2000/svg" xmlns:html="http://www.w3.org/1999/xhtml" id="my-svg">'
        '<style>#my-svg .section-root text{fill:#333;}#my-svg .mindmap-node-label{dy:1em;}</style>'
        '<g class="node mindmap-node section-root" transform="translate(100, 80)">'
        '<circle r="43.5" cx="0" cy="0" />'
        '<g class="label" transform="translate(-33.5, -12)">'
        '<rect />'
        '<foreignObject width="67" height="24">'
        '<html:div><html:span class="nodeLabel"><html:p>StillPoint</html:p></html:span></html:div>'
        '</foreignObject>'
        '</g>'
        '</g>'
        '</svg>'
    )

    normalized = renderer._normalize_svg_for_qtsvg(source)

    assert "<foreignObject" not in normalized
    assert "<text" in normalized
    assert "StillPoint" in normalized
    assert "fill=\"#24292F\"" in normalized


def test_qtsvg_css_inliner_preserves_specific_sequence_line_strokes():
    renderer = MermaidRenderer()
    source = (
        '<svg xmlns="http://www.w3.org/2000/svg" id="my-svg">'
        '<style>'
        '#my-svg .messageLine0{stroke-width:1.5;stroke:#333;}'
        '#my-svg line{stroke:hsl(0, 0%, 83%);stroke-width:2px;}'
        '</style>'
        '<line x1="1" y1="2" x2="20" y2="2" class="messageLine0" />'
        '</svg>'
    )

    normalized = renderer._normalize_svg_for_qtsvg(source)

    assert 'class="messageLine0"' in normalized
    assert 'stroke="#333"' in normalized


def test_qtsvg_normalization_converts_css_color_functions():
    renderer = MermaidRenderer()
    source = (
        '<svg xmlns="http://www.w3.org/2000/svg" id="my-svg">'
        '<path class="row-rect-even" fill="hsl(240, 100%, 97.2745098039%)" '
        'stroke="rgb(0,0,0,0.5)" style="fill: hsl(240, 100%, 100%); stroke: hsl(0, 0%, 83%);" />'
        '</svg>'
    )

    normalized = renderer._normalize_svg_for_qtsvg(source)

    assert "hsl(" not in normalized
    assert "rgb(" not in normalized
    assert 'fill="#F1F1FF"' in normalized
    assert "stroke: #D4D4D4" in normalized


def test_render_failure_details_includes_stderr_and_traceback():
    result = MermaidRenderResult(
        success=False,
        error_message="Mermaid render error (exit 1)",
        stderr="stderr line 1\nstderr line 2",
    )

    details = mermaid_editor_window._render_failure_details(result, None)
    assert "Mermaid render error (exit 1)" in details
    assert "stderr line 1" in details
    assert "stderr line 2" in details


def test_mermaid_error_svg_uses_qtsvg_compatible_text():
    from PySide6.QtCore import QByteArray
    from PySide6.QtSvg import QSvgRenderer

    svg = mermaid_editor_window._generate_error_svg(
        "Mermaid render error\nExecutable: C:/Users/Test/AppData/Roaming/npm/mmdc.cmd"
    )

    assert "<foreignObject" not in svg
    assert "Mermaid render error" in svg
    assert "mmdc.cmd" in svg
    assert QSvgRenderer(QByteArray(svg.encode("utf-8"))).isValid()

    try:
        raise RuntimeError("boom")
    except RuntimeError as exc:
        traceback_details = mermaid_editor_window._render_failure_details(None, exc)

    assert "RuntimeError" in traceback_details
    assert "boom" in traceback_details


@pytest.mark.parametrize("window_class,suffix,content", [
    (PlantUMLEditorWindow, ".puml", "@startuml\nAlice -> Bob\n@enduml\n"),
    (MermaidEditorWindow, ".mmd", "flowchart TD\nA --> B\n"),
])
def test_diagram_header_and_code_rail_persist_independently(
    qapp, qtbot, monkeypatch, tmp_path, window_class, suffix, content,
):
    from PySide6.QtCore import QSettings
    from PySide6.QtTest import QTest
    from sp.app.ui import diagram_editor_header

    _patch_common_editor_deps(monkeypatch)
    monkeypatch.setattr(diagram_editor_header, "QSettings", lambda *args:
                        QSettings(str(tmp_path / "header.ini"), QSettings.IniFormat))
    monkeypatch.setattr("sp.app.ui.plantuml_editor_window.config.load_enable_ai_chats", lambda: True)
    for cls in (PlantUMLEditorWindow, MermaidEditorWindow):
        monkeypatch.setattr(cls, "_load_ai_servers_models", lambda self: None)
        monkeypatch.setattr(cls, "_render", lambda self: None)
        monkeypatch.setattr(cls, "_save_geometry_prefs", lambda self: None)
    monkeypatch.setattr(mermaid_editor_window, "_inline_preview_preference_enabled", lambda: True)
    monkeypatch.setattr(mermaid_editor_window, "_should_use_web_preview", lambda: False)
    source = tmp_path / f"diagram{suffix}"
    source.write_text(content)

    def open_editor(scope="main"):
        window = window_class(str(source), settings_scope=scope)
        qtbot.addWidget(window)
        _wait_for(qapp, lambda: window._splitter_layout_initialized)
        return window

    first = open_editor()
    controls = first.header_controls
    assert controls.content.isVisible()
    assert first.ai_panel.isVisible()
    assert first.editor_preview_splitter.widget(0).isVisible()
    assert not controls.header_toggle.icon().isNull()
    assert not controls.code_toggle.icon().isNull()
    assert not first.save_btn.icon().isNull()
    assert not controls.content.isAncestorOf(first.save_btn)
    code_panel = first.editor_preview_splitter.widget(0)
    for widget in (first.editor_zoom_out_btn, first.editor_zoom_in_btn, first.auto_render_checkbox):
        assert code_panel.isAncestorOf(widget)
    assert not controls.isAncestorOf(controls.code_toggle)
    assert controls.code_toggle.parentWidget() is first.editor_preview_splitter.parentWidget()
    assert controls.code_toggle.y() == first.editor_preview_splitter.y()
    QTest.mouseClick(controls.code_toggle, Qt.LeftButton)
    assert first.editor_preview_splitter.widget(0).isHidden()
    assert controls.content.isVisible()
    assert first.save_btn.isVisible()
    QTest.mouseClick(controls.header_toggle, Qt.LeftButton)
    assert controls.content.isHidden()
    assert first.ai_panel.isHidden()
    assert controls.header_toggle.isVisible()
    assert controls.code_toggle.isVisible()
    for widget in (first.save_btn, first.preview_zoom_out_btn, first.preview_zoom_in_btn, first.preview_fit_btn):
        assert widget.isVisible()
    first.editor.setPlainText(content + "\n")
    QTest.mouseClick(first.save_btn, Qt.LeftButton)
    assert source.read_text() == content + "\n"
    assert controls.code_toggle.y() == first.editor_preview_splitter.y()
    _wait_for(qapp, lambda: controls.height() <= max(controls.header_toggle.height(), controls.code_toggle.height()))
    assert controls.header_toggle.x() == 0
    assert first.export_btn.parentWidget() is controls
    assert first.export_btn.geometry().right() == controls.width() - 6
    assert first.preview_fit_btn.geometry().top() < first.save_btn.geometry().bottom()
    first.close()

    second = open_editor()
    assert second.header_controls.content.isHidden()
    assert second.header_controls.header_toggle.x() == 0
    assert second.ai_panel.isHidden()
    assert second.editor_preview_splitter.widget(0).isHidden()
    # The same type launched from Folder Navigator has independent controls.
    navigator = open_editor("folder-navigator:/vault")
    assert navigator.header_controls.content.isVisible()
    assert navigator.ai_panel.isVisible()
    assert navigator.editor_preview_splitter.widget(0).isVisible()
    navigator.close()
    second.header_controls.header_toggle.click()
    assert second.ai_panel.isVisible()
    assert second.editor_preview_splitter.widget(0).isHidden()
    second.header_controls.code_toggle.click()
    qapp.processEvents()
    assert second.editor_preview_splitter.widget(0).isVisible()
    for widget in (second.editor_zoom_out_btn, second.editor_zoom_in_btn, second.auto_render_checkbox):
        assert widget.isVisible()
    assert all(size > 0 for size in second.editor_preview_splitter.sizes())
    second.close()
    third = open_editor()
    assert third.header_controls.content.isVisible()
    assert third.ai_panel.isVisible()
    assert third.editor_preview_splitter.widget(0).isVisible()
    third.close()


@pytest.mark.parametrize("window_class,suffix,content", [
    (PlantUMLEditorWindow, ".puml", "@startuml\nAlice -> Bob\n@enduml\n"),
    (MermaidEditorWindow, ".mmd", "flowchart TD\nA --> B\n"),
])
@pytest.mark.parametrize("scope", ["main", "folder-navigator:/vault"])
@pytest.mark.parametrize("maximized", [False, True])
def test_diagram_fullscreen_shortcut(qapp, qtbot, monkeypatch, tmp_path, window_class, suffix, content, scope, maximized):
    from PySide6.QtGui import QKeyEvent
    from PySide6.QtTest import QTest
    from sp.app import config

    _patch_common_editor_deps(monkeypatch)
    monkeypatch.setattr(config, "load_vi_mode_enabled", lambda: True)
    monkeypatch.setattr(window_class, "_render", lambda self: None)
    monkeypatch.setattr(window_class, "_save_geometry_prefs", lambda self: None)
    monkeypatch.setattr(mermaid_editor_window, "_inline_preview_preference_enabled", lambda: True)
    monkeypatch.setattr(mermaid_editor_window, "_should_use_web_preview", lambda: False)
    source = tmp_path / f"fullscreen{suffix}"
    source.write_text(content)
    window = window_class(str(source), settings_scope=scope)
    qtbot.addWidget(window)
    _wait_for(qapp, lambda: window._splitter_layout_initialized)
    window.activateWindow()
    if maximized:
        window.showMaximized()
    window.header_controls.header_toggle.click()
    window.header_controls.code_toggle.click()
    window.preview_label.setFocus()
    qapp.processEvents()
    QTest.keyClick(window.preview_label, Qt.Key_F, Qt.ShiftModifier)
    assert window.isFullScreen()
    qapp.sendEvent(window.preview_label, QKeyEvent(QEvent.KeyPress, Qt.Key_F, Qt.ShiftModifier, "F", True))
    assert window.isFullScreen()
    QTest.keyClick(window.preview_label, Qt.Key_F, Qt.ShiftModifier)
    assert not window.isFullScreen()
    assert window.isMaximized() == maximized
    assert window.header_controls.content.isHidden()
    assert window.editor_preview_splitter.widget(0).isHidden()

    window.header_controls.code_toggle.click()
    window.editor.setFocus()
    qapp.processEvents()
    assert window.editor._vi_mode_active
    QTest.keyClick(window.editor, Qt.Key_F, Qt.ShiftModifier)
    assert window.isFullScreen()
    QTest.keyClick(window.editor, Qt.Key_F, Qt.ShiftModifier)
    assert not window.isFullScreen()
    assert window.editor.toPlainText() == content

    window._find_replace.show()
    qapp.sendEvent(window.find_bar.query_edit, QKeyEvent(QEvent.KeyPress, Qt.Key_F, Qt.ShiftModifier, "F"))
    assert window.find_bar.query_edit.text() == "F"
    assert not window.isFullScreen()
    QTest.keyClick(window.find_bar.query_edit, Qt.Key_Escape)
    for vi_enabled in (True, False):
        window.editor.set_vi_mode_enabled(vi_enabled)
        if vi_enabled:
            window.editor._enter_vi_insert_mode()
        original = window.editor.toPlainText()
        qapp.sendEvent(window.editor, QKeyEvent(QEvent.KeyPress, Qt.Key_F, Qt.ShiftModifier, "F"))
        assert not window.isFullScreen()
        assert window.editor.toPlainText() != original
        assert "F" in window.editor.toPlainText()
        window.editor.undo()
    window.close()


@pytest.mark.parametrize("window_class,suffix,content", [
    (PlantUMLEditorWindow, ".puml", "@startuml\nAlice -> Bob\n@enduml\n"),
    (MermaidEditorWindow, ".mmd", "flowchart TD\nA --> B\n"),
])
@pytest.mark.parametrize("scope", ["main", "folder-navigator:/vault"])
def test_diagram_code_rail_shortcut(qapp, qtbot, monkeypatch, tmp_path, window_class, suffix, content, scope):
    from PySide6.QtTest import QTest

    _patch_common_editor_deps(monkeypatch)
    monkeypatch.setattr(window_class, "_render", lambda self: None)
    monkeypatch.setattr(window_class, "_save_geometry_prefs", lambda self: None)
    monkeypatch.setattr(mermaid_editor_window, "_inline_preview_preference_enabled", lambda: True)
    monkeypatch.setattr(mermaid_editor_window, "_should_use_web_preview", lambda: False)
    source = tmp_path / f"diagram{suffix}"
    source.write_text(content)
    window = window_class(str(source), settings_scope=scope)
    qtbot.addWidget(window)
    _wait_for(qapp, lambda: window._splitter_layout_initialized)
    window.activateWindow()
    window.editor.setFocus()
    qapp.processEvents()
    panel = window.editor_preview_splitter.widget(0)
    assert panel.isVisible()
    QTest.keyClick(window.editor, Qt.Key_B, Qt.ControlModifier | Qt.ShiftModifier)
    assert panel.isHidden()
    # The same shortcut restores the code rail while the preview has focus,
    # including when the header is rolled up.
    window.header_controls.header_toggle.click()
    window.preview_label.setFocus()
    qapp.processEvents()
    QTest.keyClick(window.preview_label, Qt.Key_B, Qt.ControlModifier | Qt.ShiftModifier)
    assert panel.isVisible()
    assert window.header_controls.content.isHidden()
    window.close()


@pytest.mark.parametrize("window_class,suffix,content", [
    (PlantUMLEditorWindow, ".puml", "@startuml\nAlice -> Bob\n@enduml\n"),
    (MermaidEditorWindow, ".mmd", "flowchart TD\nA --> B\n"),
])
@pytest.mark.parametrize("scope", ["main", "folder-navigator:/vault"])
@pytest.mark.parametrize("code_hidden", [False, True])
def test_diagram_opens_with_preview_focus(
    qapp, qtbot, monkeypatch, tmp_path, window_class, suffix, content, scope, code_hidden,
):
    _patch_common_editor_deps(monkeypatch)
    monkeypatch.setattr(window_class, "_render", lambda self: None)
    monkeypatch.setattr(window_class, "_save_geometry_prefs", lambda self: None)
    monkeypatch.setattr(mermaid_editor_window, "_inline_preview_preference_enabled", lambda: True)
    monkeypatch.setattr(mermaid_editor_window, "_should_use_web_preview", lambda: False)
    source = tmp_path / f"diagram{suffix}"
    source.write_text(content)
    first = window_class(str(source), settings_scope=scope)
    qtbot.addWidget(first)
    _wait_for(qapp, lambda: first._splitter_layout_initialized)
    first.header_controls.code_toggle.setChecked(code_hidden)
    first.close()

    window = window_class(str(source), settings_scope=scope)
    qtbot.addWidget(window)
    window.activateWindow()
    _wait_for(qapp, lambda: window.preview_label.hasFocus())
    assert window.editor_preview_splitter.widget(0).isHidden() == code_hidden
    # Rendering later must not steal focus back after the user starts editing.
    if not code_hidden:
        window.editor.setFocus()
        qapp.processEvents()
        assert window.editor.hasFocus()
    window.close()


def test_diagram_header_state_is_separate_for_each_editor_kind(qtbot, monkeypatch, tmp_path):
    from PySide6.QtCore import QSettings
    from sp.app.ui import diagram_editor_header
    monkeypatch.setattr(diagram_editor_header, "QSettings", lambda *args:
                        QSettings(str(tmp_path / "header.ini"), QSettings.IniFormat))
    plant = diagram_editor_header.DiagramEditorHeader("plantuml", "main")
    qtbot.addWidget(plant)
    plant.header_toggle.click()
    mermaid = diagram_editor_header.DiagramEditorHeader("mermaid", "main")
    qtbot.addWidget(mermaid)
    assert not mermaid.header_toggle.isChecked()
    reopened_plant = diagram_editor_header.DiagramEditorHeader("plantuml", "main")
    qtbot.addWidget(reopened_plant)
    assert reopened_plant.header_toggle.isChecked()


@pytest.mark.parametrize("kind", ["plantuml", "mermaid"])
def test_diagram_windows_share_editor_find_and_vi_preferences(qtbot, monkeypatch, tmp_path, kind):
    from PySide6.QtGui import QPalette, QTextCursor
    from PySide6.QtTest import QTest
    from sp.app import config

    _patch_common_editor_deps(monkeypatch)
    monkeypatch.setattr(config, "load_vi_mode_enabled", lambda: True)
    monkeypatch.setattr(config, "load_vi_cursor_style", lambda: "block")
    monkeypatch.setattr(PlantUMLEditorWindow, "_render", lambda self: None)
    monkeypatch.setattr(MermaidEditorWindow, "_render", lambda self: None)
    monkeypatch.setattr(mermaid_editor_window, "_should_use_web_preview", lambda: False)
    monkeypatch.setattr(mermaid_editor_window, "_inline_preview_preference_enabled", lambda: False)
    source = tmp_path / ("search.puml" if kind == "plantuml" else "search.mmd")
    text = "@startuml\nAlice -> Bob\nBob -> Alice\n@enduml\n" if kind == "plantuml" else "flowchart TD\nAlice --> Bob\nBob --> Alice\n"
    source.write_text(text)
    window = PlantUMLEditorWindow(str(source)) if kind == "plantuml" else MermaidEditorWindow(str(source))
    qtbot.addWidget(window)
    window.activateWindow()
    window.editor.moveCursor(QTextCursor.Start)
    window.editor.setFocus()
    QTest.qWait(20)
    assert window.editor._vi_cursor_style == "block"
    assert window.editor._vi_mode_active
    QTest.keyClick(window.editor, Qt.Key_Slash)
    assert window.find_bar.isVisible()
    assert window.find_bar.query_edit.hasFocus()
    window.find_bar.query_edit.setText("Alice")
    QTest.keyClick(window.find_bar.query_edit, Qt.Key_Return)
    assert window.editor.textCursor().selectedText() == "Alice"
    QTest.keyClick(window.find_bar.query_edit, Qt.Key_Escape)
    assert window.editor.hasFocus()
    assert window.editor._vi_mode_active
    QTest.keyClick(window.editor, Qt.Key_F, Qt.ControlModifier)
    assert window.find_bar.isVisible()
    QTest.keyClick(window.find_bar.query_edit, Qt.Key_Escape)
    assert window.editor.toPlainText() == text
    assert window.find_bar.palette().color(QPalette.Base).name() == window.editor.palette().color(QPalette.Base).name()
    window.close()


@pytest.mark.parametrize("surface", ["popup", "folder"])
@pytest.mark.parametrize("retire", [False, True])
def test_mermaid_png_preview_precedes_vector_actions_and_uses_displayed_source(
        qtbot, qapp, tmp_path, monkeypatch, surface, retire):
    import threading
    from PySide6.QtGui import QColor, QImage
    from sp.app.folder_navigator.window import ImageView, Window

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    _patch_common_editor_deps(monkeypatch)
    monkeypatch.setattr(mermaid_editor_window, "_inline_preview_preference_enabled", lambda: True)
    diagram = tmp_path / "flow.mmd"
    original = "flowchart TD\nA --> B\n"
    diagram.write_text(original)
    png = tmp_path / "preview.png"
    image = QImage(22, 11, QImage.Format_RGB32)
    image.fill(QColor("blue"))
    assert image.save(str(png))
    calls = []
    started, release, finished = threading.Event(), threading.Event(), threading.Event()
    vector = "<svg>displayed revision</svg>"

    def render_png(self, source, **options):
        calls.append(("png", source, options))
        return MermaidRenderResult(success=True, png_bytes=png.read_bytes())

    def render_svg(self, source, **options):
        calls.append(("svg", source, options))
        started.set()
        release.wait(3)
        finished.set()
        return MermaidRenderResult(success=True, svg_content=vector)

    monkeypatch.setattr(MermaidRenderer, "render_png", render_png)
    monkeypatch.setattr(MermaidRenderer, "render_svg", render_svg)
    if surface == "folder":
        window = Window(tmp_path)
        qtbot.addWidget(window)
        window.open_file(diagram)
        _wait_for(qapp, lambda: isinstance(getattr(window.active_tab(), "viewer", None), ImageView))
        viewer = window.active_tab().viewer
        assert viewer.original.size() == image.size()
        copy_svg = viewer.copy_svg
        diagram.write_text("flowchart TD\nX --> Y\n")
    else:
        window = MermaidEditorWindow(str(diagram))
        qtbot.addWidget(window)
        window.show()
        _wait_for(qapp, lambda: window.preview_pixmap is not None and window.render_btn.text() == "Render OK")
        assert window.preview_pixmap.size() == image.size()
        copy_svg = window._copy_svg
        window.editor.setPlainText("flowchart TD\nX --> Y\n")
    assert [kind for kind, *_ in calls] == ["png"]
    try:
        copy_svg()
        copy_svg()
        assert started.wait(1)
        assert qapp.clipboard().text() != vector
        if retire:
            if surface == "folder":
                other = tmp_path / "other.txt"
                other.write_text("Other")
                window.open_file(other)
            else:
                window.editor.setPlainText(original)
                window.close()
    finally:
        release.set()
    if retire:
        assert finished.wait(1)
        from PySide6.QtTest import QTest
        QTest.qWait(30)
        assert qapp.clipboard().text() != vector
    else:
        _wait_for(qapp, lambda: qapp.clipboard().text() == vector)
    assert [kind for kind, *_ in calls] == ["png", "svg"]
    assert all(source == original for _, source, _ in calls)
    assert calls[0][2]["theme"] == calls[1][2]["theme"]
    if surface == "popup":
        window.editor.setPlainText(original)
    window.close()


def test_diagram_canvas_paints_only_visible_region_at_the_current_zoom(qapp):
    from PySide6.QtCore import QRect, QSize
    from PySide6.QtGui import QColor, QPainter, QPixmap
    label = ZoomablePreviewLabel()
    pixmap = QPixmap(100, 60)
    pixmap.fill(QColor("red"))
    painter = QPainter(pixmap)
    painter.fillRect(50, 0, 50, 60, QColor("blue"))
    painter.end()
    label.set_diagram(pixmap, QSize(2000, 1200))
    # Grab an interior damage rectangle crossing the color boundary.
    strip = label.grab(QRect(950, 400, 100, 10)).toImage()
    assert strip.pixelColor(0, 5) == QColor("red")
    assert strip.pixelColor(99, 5) == QColor("blue")
    label.set_preview_message("Loading")
    assert label.text() == "Loading" and label.display_size.isEmpty()
