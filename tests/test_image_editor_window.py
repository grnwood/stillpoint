from pathlib import Path
from types import SimpleNamespace

import pytest
from PySide6.QtCore import QPoint, QPointF, QSettings, Qt, QUrl
from PySide6.QtGui import QColor, QImage, QTextCursor, QTextDocument, QTextImageFormat, QMouseEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QListWidgetItem, QMessageBox

from sp.app.ui.save_changes_dialog import SaveChangesDialog
from sp.app.ui import image_editor_window as module
from sp.app.ui import screen_capture


@pytest.fixture(autouse=True)
def isolated_settings(monkeypatch, tmp_path):
    monkeypatch.setattr(screen_capture, "QSettings", lambda *args: QSettings(str(tmp_path / "capture.ini"), QSettings.IniFormat))


@pytest.fixture
def image_path(tmp_path):
    path = tmp_path / "test.png"
    image = QImage(300, 200, QImage.Format_ARGB32)
    image.fill(Qt.white)
    assert image.save(str(path))
    return path


def add_line(window):
    window.canvas.annotations.append(("Line", QPointF(30, 30), QPointF(90, 30), QColor("red"), ""))


def test_y_redoes_in_detached_image_editor(qtbot, image_path):
    window = module.ImageEditorWindow(image_path)
    qtbot.addWidget(window)
    add_line(window)
    original = list(window.canvas.annotations)
    QTest.keyClick(window.canvas, Qt.Key_U)
    assert window.canvas.annotations == []
    QTest.keyClick(window.canvas, Qt.Key_Y)
    assert window.canvas.annotations == original
    window.canvas._begin_text(QPointF(50, 80))
    QTest.keyClicks(window.canvas.text_editor, "y")
    assert window.canvas.text_editor.toPlainText() == "y"
    window.canvas._finish_text()
    window._saved_annotations = list(window.canvas.annotations)
    window.close()


def test_item_copy_paste_from_toolbar_and_canvas(qtbot, image_path):
    window = module.ImageEditorWindow(image_path)
    qtbot.addWidget(window)
    window.show()
    add_line(window)
    window.canvas._selected_annotation = 0
    QTest.keyClick(window.save_button, Qt.Key_C, Qt.ControlModifier)
    QTest.keyClick(window.canvas, Qt.Key_V, Qt.ControlModifier)
    assert len(window.canvas.annotations) == 2
    assert window.canvas.annotations[1][1] == QPointF(46, 46)
    window.canvas.undo()
    assert len(window.canvas.annotations) == 1
    window._saved_annotations = list(window.canvas.annotations)
    window.close()


def test_inline_text_copy_paste_in_image_window(qtbot, image_path):
    window = module.ImageEditorWindow(image_path)
    qtbot.addWidget(window)
    window.show()
    window.canvas._begin_text(QPointF(40, 70))
    editor = window.canvas.text_editor
    QTest.keyClicks(editor, "Hello")
    editor.selectAll()
    QTest.keyClick(editor, Qt.Key_C, Qt.ControlModifier)
    QTest.keyClick(editor, Qt.Key_Right)
    QTest.keyClick(editor, Qt.Key_V, Qt.ControlModifier)
    assert editor.toPlainText() == "HelloHello"
    window.canvas._finish_text()
    window._saved_annotations = list(window.canvas.annotations)
    window.close()


@pytest.mark.parametrize("tool, width_attr, expected", [
    ("Highlight", "_highlight_width", 20), ("Pixelate", "_pixelate_width", 40),
])
def test_brush_scroll_changes_width_without_zooming_image(qtbot, image_path, tool, width_attr, expected):
    from PySide6.QtGui import QWheelEvent
    window = module.ImageEditorWindow(image_path)
    qtbot.addWidget(window)
    window.canvas._set_tool(tool)
    event = QWheelEvent(QPointF(60, 90), QPointF(60, 90), QPoint(), QPoint(0, 120),
                        Qt.NoButton, Qt.ControlModifier, Qt.NoScrollPhase, False)
    window.scroll.wheelEvent(event)
    assert getattr(window.canvas, width_attr) == expected
    assert window.zoom == 1.0
    window.canvas._set_tool("Select")
    window.scroll.wheelEvent(event)
    assert window.zoom > 1.0
    window.close()


def test_window_canvas_saves_original_and_copy_keeps_editor_open(qtbot, image_path):
    window = module.ImageEditorWindow(image_path)
    qtbot.addWidget(window)
    assert window.canvas.tool == "Select"
    assert window.canvas.selection == window.canvas.rect()
    assert window.canvas.toolbar.parent() is not window.canvas
    add_line(window)
    window.canvas.copy_image()
    assert window.isVisible()
    assert window.save_changes()
    image = QImage(str(image_path))
    assert image.pixelColor(60, 30).green() < 100
    assert image.pixelColor(0, 0) == QColor("white")
    assert window._saved_annotations == window.canvas.annotations
    assert window.close()


def test_close_cancel_preserves_edits_and_save_failure_retains_window(qtbot, monkeypatch, image_path):
    window = module.ImageEditorWindow(image_path)
    qtbot.addWidget(window)
    add_line(window)
    monkeypatch.setattr(module.SaveChangesDialog, "question", lambda *args: QMessageBox.Cancel)
    assert not window.close()
    assert window.isVisible()
    monkeypatch.setattr(module, "_write_image", lambda *args: (_ for _ in ()).throw(OSError("disk full")))
    warnings = []
    monkeypatch.setattr(module.QMessageBox, "warning", lambda *args: warnings.append(args[-1]))
    assert not window.save_changes()
    assert warnings == ["disk full"]
    assert window._saved_annotations == []
    assert QImage(str(image_path)).pixelColor(60, 30) == QColor("white")
    monkeypatch.setattr(module.SaveChangesDialog, "question", lambda *args: QMessageBox.Discard)
    window.close()


def test_save_as_png_preserves_original_and_read_only(qtbot, monkeypatch, image_path, tmp_path):
    window = module.ImageEditorWindow(image_path, read_only=True)
    qtbot.addWidget(window)
    add_line(window)
    copy = tmp_path / "edited.png"
    monkeypatch.setattr(module.QFileDialog, "getSaveFileName", lambda *args: (str(copy), "PNG"))
    assert window.save_changes()
    assert QImage(str(image_path)).pixelColor(60, 30) == QColor("white")
    assert QImage(str(copy)).pixelColor(60, 30).green() < 100
    assert window.path == copy
    assert not window.read_only
    window.close()


def test_attachment_double_click_uses_editor_and_native_viewer_is_explicit(qtbot, monkeypatch, image_path):
    from sp.app.ui.attachments_panel import AttachmentsPanel
    panel = AttachmentsPanel()
    qtbot.addWidget(panel)
    item = QListWidgetItem()
    item.setData(Qt.UserRole, str(image_path))
    edited, native = [], []
    monkeypatch.setattr(panel, "_open_image_attachment", lambda item: edited.append(item))
    monkeypatch.setattr("sp.app.ui.attachments_panel.open_path_in_system", native.append)
    panel._open_attachment(item)
    assert edited == [item]
    assert not native
    panel._open_in_default_viewer(item)
    assert native == [image_path]


def test_editor_double_click_opens_image_editor_and_refresh_keeps_text(qtbot, monkeypatch, image_path):
    from sp.app.ui.markdown_editor import MarkdownEditor
    editor = MarkdownEditor()
    qtbot.addWidget(editor)
    editor.set_context(image_path.parent, "page.md")
    fmt = QTextImageFormat()
    fmt.setName(str(image_path))
    cursor = QTextCursor(editor.document())
    cursor.insertImage(fmt)
    cursor.insertText("keep this")
    calls = []
    monkeypatch.setattr(editor, "_image_at_position", lambda point: (None, fmt))
    monkeypatch.setattr(module, "open_image_editor", lambda *args, **kwargs: calls.append((args, kwargs)))
    event = QMouseEvent(QMouseEvent.MouseButtonDblClick, QPointF(10, 10), QPointF(10, 10), Qt.LeftButton, Qt.LeftButton, Qt.NoModifier)
    editor.mouseDoubleClickEvent(event)
    assert calls[0][0][0] == image_path
    assert calls[0][1]["read_only"] is False
    before = editor.toPlainText()
    image = QImage(str(image_path))
    image.fill(Qt.red)
    image.save(str(image_path))
    module.refresh_open_image_resources(image_path)
    assert editor.toPlainText() == before
    resource = editor.document().resource(QTextDocument.ImageResource, QUrl(str(image_path)))
    assert resource.pixelColor(0, 0) == QColor("red")


def test_remote_saver_replaces_bound_image_then_updates_cache(image_path):
    uploaded = []
    class Client:
        def post(self, endpoint, **kwargs):
            uploaded.append((endpoint, kwargs))
            return SimpleNamespace(status_code=200, raise_for_status=lambda: None)
    save = module.remote_image_saver(Client(), "/Projects/picture.png", "/Projects/page.md")
    image = QImage(str(image_path))
    image.fill(Qt.blue)
    save(image, image_path, "PNG")
    assert uploaded[0][0] == "/files/attach"
    assert uploaded[0][1]["data"] == {"page_path": "/Projects/page.md"}
    assert uploaded[0][1]["files"]["files"][0] == "picture.png"
    assert QImage(str(image_path)).pixelColor(0, 0) == QColor("blue")


def test_attachment_image_context_menu_exposes_native_viewer(qtbot, monkeypatch, image_path):
    from PySide6.QtWidgets import QMenu
    from sp.app.ui.attachments_panel import AttachmentsPanel, AttachmentTableItem
    panel = AttachmentsPanel()
    qtbot.addWidget(panel)
    item = AttachmentTableItem("test.png")
    item.setData(Qt.UserRole, str(image_path))
    panel.attachments_list.addItem(item)
    item.setSelected(True)
    opened = []
    monkeypatch.setattr(panel, "_open_in_default_viewer", opened.append)
    class Menu(QMenu):
        def exec(self, pos):
            actions = {action.text(): action for action in self.actions()}
            assert "Edit image" in actions
            actions["Open in default viewer"].trigger()
    monkeypatch.setattr("sp.app.ui.attachments_panel.QMenu", Menu)
    panel._on_attachments_context_menu(QPoint(-1, -1))
    assert opened == [item]


def test_canvas_save_shortcut_and_tool_buttons_work_in_window(qtbot, image_path):
    window = module.ImageEditorWindow(image_path)
    qtbot.addWidget(window)
    window.canvas.setFocus()
    QTest.keyClick(window.canvas, Qt.Key_L)
    assert window.canvas.tool == "Line"
    QTest.mousePress(window.canvas, Qt.LeftButton, pos=QPoint(30, 50))
    QTest.mouseRelease(window.canvas, Qt.LeftButton, pos=QPoint(90, 50))
    QTest.keyClick(window.canvas, Qt.Key_S, Qt.ControlModifier)
    assert window.isVisible()
    assert QImage(str(image_path)).pixelColor(60, 50).green() < 100
    assert window._saved_annotations == window.canvas.annotations
    window.close()


def test_toolbar_stays_in_header_and_selected_tool_stays_checked(qtbot, qapp, image_path):
    window = module.ImageEditorWindow(image_path)
    qtbot.addWidget(window)
    toolbar = window.canvas.toolbar
    for tool, button in window.canvas.tool_buttons.items():
        button.click()
        qapp.processEvents()
        assert window.canvas.tool == tool
        assert button.isChecked()
        assert all(other.isChecked() == (name == tool) for name, other in window.canvas.tool_buttons.items())
        assert toolbar.isVisible()
        assert toolbar.geometry().bottom() < window.scroll.geometry().top()
        assert all(other.isVisible() for other in window.canvas.tool_buttons.values())
    window.close()


@pytest.mark.parametrize("target_name", ["viewport", "canvas", "toolbar", "text"])
@pytest.mark.parametrize("modifier", [Qt.ControlModifier, Qt.MetaModifier])
def test_macos_image_editor_quit_closes_only_image_window(qtbot, qapp, monkeypatch, image_path, target_name, modifier):
    from PySide6.QtGui import QAction, QKeySequence
    from PySide6.QtWidgets import QMainWindow
    import shiboken6
    monkeypatch.setattr(screen_capture.sys, "platform", "darwin")
    monkeypatch.setattr(SaveChangesDialog, "question", lambda *args: QMessageBox.Discard)
    host = QMainWindow()
    qtbot.addWidget(host)
    quits = []
    quit_action = QAction("Quit StillPoint", host)
    quit_action.setShortcut(QKeySequence("Ctrl+Q"))
    quit_action.setShortcutContext(Qt.ApplicationShortcut)
    quit_action.triggered.connect(lambda: quits.append(True))
    host.addAction(quit_action)
    window = module.ImageEditorWindow(image_path, host)
    qtbot.addWidget(window)
    assert window.parentWidget() is None
    assert window.windowModality() == Qt.NonModal
    assert not window.testAttribute(Qt.WA_QuitOnClose)
    target = {"viewport": window.scroll.viewport(), "canvas": window.canvas,
              "toolbar": window.save_as_button, "text": window.canvas.text_editor}[target_name]
    if target_name == "text":
        window.canvas._begin_text(QPointF(40, 70))
        QTest.keyClicks(target, "A draft")
    window.activateWindow()
    target.setFocus()
    qapp.processEvents()
    QTest.keyClick(target, Qt.Key_Q, modifier)
    assert not shiboken6.isValid(window) or not window.isVisible()
    assert host.isVisible()
    assert not quits
    host.activateWindow()
    host.setFocus()
    qapp.processEvents()
    QTest.keyClick(host, Qt.Key_Q, Qt.ControlModifier)
    assert quits == [True]


def test_image_shortcut_filter_during_window_destruction(qtbot, qapp, monkeypatch, image_path):
    from PySide6.QtCore import QEvent, QObject
    from PySide6.QtGui import QKeyEvent
    import shiboken6

    monkeypatch.setattr(screen_capture.sys, "platform", "darwin")
    window = module.ImageEditorWindow(image_path)
    qtbot.addWidget(window)
    receiver = QObject()
    errors = []
    delivered = []

    def send_events_during_destruction():
        # Qt emits destroyed before deleting the child application filter.
        # Other shutdown work can dispatch events in that interval.
        assert not shiboken6.isValid(window)
        for event in (QEvent(QEvent.Quit),
                      QKeyEvent(QEvent.ShortcutOverride, Qt.Key_S, Qt.ControlModifier),
                      QKeyEvent(QEvent.KeyPress, Qt.Key_S, Qt.ControlModifier)):
            try:
                qapp.sendEvent(receiver, event)
                delivered.append(event.type())
            except RuntimeError as error:
                errors.append(str(error))

    window.destroyed.connect(send_events_during_destruction)
    shiboken6.delete(window)
    assert not errors
    assert delivered == [QEvent.Quit, QEvent.ShortcutOverride, QEvent.KeyPress]


def test_macos_image_close_honors_cancel_and_native_quit(qtbot, qapp, monkeypatch, image_path):
    from PySide6.QtCore import QEvent
    from PySide6.QtWidgets import QMainWindow
    monkeypatch.setattr(screen_capture.sys, "platform", "darwin")
    host = QMainWindow()
    qtbot.addWidget(host)
    window = module.ImageEditorWindow(image_path, host)
    qtbot.addWidget(window)
    add_line(window)
    window.activateWindow()
    window.canvas.setFocus()
    qapp.processEvents()
    monkeypatch.setattr(SaveChangesDialog, "question", lambda *args: QMessageBox.Cancel)
    QTest.keyClick(window.canvas, Qt.Key_Q, Qt.ControlModifier)
    assert window.isVisible()
    assert host.isVisible()
    monkeypatch.setattr(SaveChangesDialog, "question", lambda *args: QMessageBox.Discard)
    assert window._save_keys.eventFilter(qapp, QEvent(QEvent.Quit))
    assert not window.isVisible()
    assert host.isVisible()


def test_zoomed_view_maps_drawing_to_original_pixels_and_ctrl_s_saves(qtbot, image_path):
    window = module.ImageEditorWindow(image_path)
    qtbot.addWidget(window)
    window.zoom_in_button.click()
    assert window.zoom == pytest.approx(1.2)
    assert window.zoom_label.text() == "120%"
    window.set_zoom(2)
    window.canvas._set_tool("Line")
    view = window.scroll
    first = view.mapFromScene(QPointF(30, 60))
    last = view.mapFromScene(QPointF(90, 60))
    QTest.mousePress(view.viewport(), Qt.LeftButton, pos=first)
    QTest.mouseRelease(view.viewport(), Qt.LeftButton, pos=last)
    assert len(window.canvas.annotations) == 1
    annotation = window.canvas.annotations[0]
    assert abs(annotation[1].x()-30) < 1
    assert abs(annotation[2].x()-90) < 1
    QTest.keyClick(view.viewport(), Qt.Key_S, Qt.ControlModifier)
    image = QImage(str(image_path))
    assert image.size().width() == 300
    assert image.size().height() == 200
    assert image.pixelColor(60, 60).green() < 100
    assert window._saved_annotations == window.canvas.annotations
    window.close()


@pytest.mark.parametrize("target_name", ["canvas", "viewport"])
@pytest.mark.parametrize("modifier", [Qt.ControlModifier, Qt.MetaModifier])
def test_image_keyboard_zoom(qtbot, image_path, target_name, modifier):
    window = module.ImageEditorWindow(image_path)
    qtbot.addWidget(window)
    window.show()
    target = window.canvas if target_name == "canvas" else window.scroll.viewport()
    target.setFocus()
    QTest.keyClick(target, Qt.Key_K, modifier | Qt.ShiftModifier)
    assert window.zoom == pytest.approx(1.2)
    QTest.keyClick(target, Qt.Key_J, modifier | Qt.ShiftModifier)
    assert window.zoom == pytest.approx(1)
    assert window.canvas.annotations == []


def test_open_image_editor_focuses_image_for_immediate_navigation(qtbot, qapp, image_path, monkeypatch):
    # Exercise the in-process widget here; native macOS process activation has
    # its own integration test and cannot expose a QWidget in this process.
    monkeypatch.setattr(module.sys, "platform", "linux")
    window = module.open_image_editor(image_path)
    qtbot.addWidget(window)
    qapp.setActiveWindow(window)
    qapp.processEvents()
    assert qapp.focusWidget() in (window.scroll, window.scroll.viewport(), window.canvas)
    QTest.keyClick(qapp.focusWidget(), Qt.Key_K, Qt.ControlModifier | Qt.ShiftModifier)
    assert window.zoom == pytest.approx(1.2)


@pytest.mark.parametrize("tool", ["Line", "Arrow", "Highlight", "Pixelate"])
@pytest.mark.parametrize("end", [QPoint(140, 70), QPoint(70, 140)])
@pytest.mark.parametrize("straight", [False, True])
def test_shift_drag_constrains_annotations_and_keeps_freehand_optional(qtbot, qapp, image_path, tool, end, straight):
    from PySide6.QtCore import QEvent

    window = module.ImageEditorWindow(image_path)
    qtbot.addWidget(window)
    canvas = window.canvas
    canvas._set_tool(tool)
    modifiers = Qt.ShiftModifier if straight else Qt.NoModifier
    QTest.mousePress(canvas, Qt.LeftButton, modifiers, pos=QPoint(50, 50))
    middle = QPointF(85, 95)
    qapp.sendEvent(canvas, QMouseEvent(QEvent.MouseMove, middle, middle,
                                      Qt.NoButton, Qt.LeftButton, modifiers))
    QTest.mouseRelease(canvas, Qt.LeftButton, modifiers, pos=end)
    annotation = canvas.annotations[-1]
    expected = QPointF(end)
    if straight:
        expected = QPointF(end.x(), 50) if end.x() > end.y() else QPointF(50, end.y())
    assert annotation[1] == QPointF(50, 50)
    assert annotation[2] == expected
    if tool in ("Highlight", "Pixelate"):
        points = annotation[4].points
        assert points == ((QPointF(50, 50), expected) if straight
                          else (QPointF(50, 50), middle, QPointF(end)))
    canvas.undo()
    assert canvas.annotations == []


def test_pressing_and_releasing_shift_during_highlight_restores_freehand(qtbot, qapp, image_path):
    from PySide6.QtCore import QEvent

    window = module.ImageEditorWindow(image_path)
    qtbot.addWidget(window)
    canvas = window.canvas
    canvas._set_tool("Highlight")
    QTest.mousePress(canvas, Qt.LeftButton, pos=QPoint(50, 50))
    for point in (QPointF(85, 95), QPointF(140, 70)):
        qapp.sendEvent(canvas, QMouseEvent(QEvent.MouseMove, point, point,
                                          Qt.NoButton, Qt.LeftButton, Qt.NoModifier))
    QTest.keyPress(canvas, Qt.Key_Shift)
    assert canvas._stroke_payload().points == (QPointF(50, 50), QPointF(140, 50))
    QTest.keyRelease(canvas, Qt.Key_Shift)
    assert canvas._stroke_payload().points == (QPointF(50, 50), QPointF(85, 95), QPointF(140, 70))
    QTest.mouseRelease(canvas, Qt.LeftButton, pos=QPoint(140, 70))
    assert canvas.annotations[-1][2] == QPointF(140, 70)
    canvas.undo()


def test_image_focus_is_only_set_on_first_show(qtbot, qapp, image_path):
    window = module.ImageEditorWindow(image_path)
    qtbot.addWidget(window)
    window.show()
    qapp.setActiveWindow(window)
    qapp.processEvents()
    window.save_as_button.setFocus()
    qapp.processEvents()
    assert qapp.focusWidget() is window.save_as_button
    window.hide()
    window.show()
    qapp.setActiveWindow(window)
    qapp.processEvents()
    assert qapp.focusWidget() is window.save_as_button
    QTest.keyClick(window.save_as_button, Qt.Key_V)
    assert window.canvas.tool == "Select"
    assert qapp.focusWidget() is window.save_as_button


@pytest.mark.parametrize("key,axis,direction", [
    (Qt.Key_Left, "horizontal", -1), (Qt.Key_Right, "horizontal", 1),
    (Qt.Key_Up, "vertical", -1), (Qt.Key_Down, "vertical", 1),
    (Qt.Key_H, "horizontal", -1), (Qt.Key_L, "horizontal", 1),
    (Qt.Key_K, "vertical", -1), (Qt.Key_J, "vertical", 1),
])
@pytest.mark.parametrize("target_name", ["canvas", "viewport"])
def test_image_keyboard_pan_keeps_annotations_and_tool(qtbot, qapp, image_path,
                                                       key, axis, direction, target_name):
    window = module.ImageEditorWindow(image_path)
    qtbot.addWidget(window)
    window.show()
    window.set_zoom(8)
    qapp.processEvents()
    view = window.scroll
    target = window.canvas if target_name == "canvas" else view.viewport()
    target.setFocus()
    bar = view.horizontalScrollBar() if axis == "horizontal" else view.verticalScrollBar()
    assert bar.maximum() > bar.minimum()
    before = (bar.minimum() + bar.maximum()) // 2
    bar.setValue(before)
    modifier = Qt.ShiftModifier if key in (Qt.Key_H, Qt.Key_J, Qt.Key_K, Qt.Key_L) else Qt.NoModifier
    QTest.keyClick(target, key, modifier)
    assert (bar.value() - before) * direction > 0
    assert window.zoom == 8
    assert window.canvas.tool == "Select"
    assert window.canvas.annotations == []


def test_image_navigation_keys_remain_text_while_annotating(qtbot, image_path):
    window = module.ImageEditorWindow(image_path)
    qtbot.addWidget(window)
    window.show()
    window.canvas._set_tool("Text overlay")
    window.canvas._begin_text(QPointF(50, 80))
    text = window.canvas.text_editor
    try:
        QTest.keyClicks(text, "hjklJK")
        QTest.keyClick(text, Qt.Key_Left)
        assert text.toPlainText() == "hjklJK"
        assert text.textCursor().position() == 5
        assert window.zoom == 1
    finally:
        text.clear()
        window.canvas._finish_text()


@pytest.mark.parametrize("modifier", [Qt.ControlModifier, Qt.MetaModifier])
def test_modified_wheel_zooms_view_and_edits_text_size_when_typing(qtbot, image_path, modifier):
    from PySide6.QtGui import QWheelEvent
    window = module.ImageEditorWindow(image_path)
    qtbot.addWidget(window)
    view = window.scroll
    def scroll(amount):
        pos = view.viewport().rect().center()
        event = QWheelEvent(QPointF(pos), QPointF(view.viewport().mapToGlobal(pos)), QPoint(), QPoint(0, amount),
                            Qt.NoButton, modifier, Qt.NoScrollPhase, False)
        module.QApplication.sendEvent(view.viewport(), event)
    scroll(120)
    assert window.zoom == pytest.approx(1.2)
    scroll(-120)
    assert window.zoom == pytest.approx(1)
    window.canvas._set_tool("Text overlay")
    QTest.mouseClick(view.viewport(), Qt.LeftButton, pos=view.mapFromScene(QPointF(50, 80)))
    QTest.keyClicks(window.canvas.text_editor, "Inline save")
    scroll(120)
    assert window.zoom == pytest.approx(1)
    assert window.canvas._text_size == 20
    QTest.keyClick(window.canvas.text_editor, Qt.Key_S, Qt.ControlModifier)
    assert window.canvas.annotations[0][4].text == "Inline save"
    assert window._saved_annotations == window.canvas.annotations
    assert window.isVisible()
    window.close()


def test_ctrl_s_works_with_popup_toolbar_focus(qtbot, image_path):
    window = module.ImageEditorWindow(image_path)
    qtbot.addWidget(window)
    add_line(window)
    window.save_as_button.setFocus()
    QTest.keyClick(window.save_as_button, Qt.Key_S, Qt.ControlModifier)
    assert QImage(str(image_path)).pixelColor(60, 30).green() < 100
    assert window._saved_annotations == window.canvas.annotations
    window.close()


@pytest.mark.parametrize("mode", ["capture", "popup", "popup_toolbar", "popup_text"])
@pytest.mark.parametrize("modifier", [Qt.ControlModifier, Qt.MetaModifier])
def test_image_save_chord_takes_priority_over_main_application_shortcut(qtbot, image_path, mode, modifier):
    from PySide6.QtGui import QAction, QKeySequence, QPixmap
    from PySide6.QtWidgets import QApplication, QMainWindow
    host = QMainWindow()
    qtbot.addWidget(host)
    main_saves = []
    action = QAction("Save page", host)
    action.setShortcut(QKeySequence.Save)
    action.setShortcutContext(Qt.ApplicationShortcut)
    action.triggered.connect(lambda: main_saves.append(True))
    host.addAction(action)
    saved = []
    if mode == "capture":
        window = screen_capture.ScreenCaptureOverlay(QPixmap.fromImage(QImage(str(image_path))),
                                                     module.QRect(0, 0, 300, 200),
                                                     lambda image: saved.append(True) or "capture.png")
        qtbot.addWidget(window)
        window.selection = window.rect()
        window._selected = True
        target = window
    else:
        window = module.ImageEditorWindow(image_path, host)
        qtbot.addWidget(window)
        add_line(window)
        window.saved.connect(lambda path: saved.append(True))
        target = window.scroll.viewport()
        if mode == "popup_toolbar":
            target = window.save_as_button
        elif mode == "popup_text":
            window.canvas._set_tool("Text overlay")
            window.canvas._begin_text(QPointF(50, 90))
            QTest.keyClicks(window.canvas.text_editor, "Save this text")
            target = window.canvas.text_editor
    window.activateWindow()
    target.setFocus()
    QApplication.processEvents()
    QTest.keyClick(target, Qt.Key_S, modifier)
    assert saved == [True]
    assert main_saves == []
    if mode != "capture":
        host.activateWindow()
        host.setFocus()
        QApplication.processEvents()
        QTest.keyClick(host, Qt.Key_S, Qt.ControlModifier)
        assert main_saves == [True]
        assert saved == [True]
        window.close()


def test_rotated_image_updates_canvas_and_saves_new_dimensions(qtbot, image_path, monkeypatch):
    monkeypatch.setattr(module.SaveChangesDialog, "question", lambda *args: module.QMessageBox.Discard)
    from PySide6.QtWidgets import QPushButton

    window = module.ImageEditorWindow(image_path)
    qtbot.addWidget(window)
    original = QImage(str(image_path)).size()
    buttons = window.canvas.toolbar.findChildren(QPushButton)
    assert sum(button.accessibleName().startswith("Save As") for button in buttons) == 1
    next(button for button in buttons if button.accessibleName() == "Rotate 90° clockwise").click()
    assert window.canvas.size() == original.transposed()
    assert window.scroll.sceneRect().size().toSize() == original.transposed()
    assert window.save_changes()
    assert QImage(str(image_path)).size() == original.transposed()
    assert window.close()


def test_r_rotates_image_editor_and_still_types_in_text_annotation(qtbot, image_path, monkeypatch):
    monkeypatch.setattr(module.SaveChangesDialog, "question", lambda *args: module.QMessageBox.Discard)
    window = module.ImageEditorWindow(image_path)
    qtbot.addWidget(window)
    window.show()
    window.activateWindow()
    window.canvas.setFocus()
    QTest.qWait(10)
    original = window.canvas.size()
    QTest.keyClick(window.canvas, Qt.Key_R)
    assert window.canvas.size() == original.transposed()
    window.canvas._begin_text(QPointF(50, 80))
    QTest.keyClicks(window.canvas.text_editor, "r")
    assert window.canvas.text_editor.toPlainText() == "r"
    assert window.canvas.size() == original.transposed()
    window.close()
