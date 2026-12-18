from PySide6.QtCore import QPoint, QPointF, QRect, QSettings, Qt
from PySide6.QtGui import QColor, QImage, QPixmap
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
import pytest

from sp.app.ui import screen_capture


@pytest.fixture(autouse=True)
def isolated_settings(monkeypatch, tmp_path):
    settings = QSettings(str(tmp_path / "capture.ini"), QSettings.IniFormat)
    monkeypatch.setattr(screen_capture, "QSettings", lambda *a: settings)
    monkeypatch.setattr(screen_capture, "capture_focus_restore", lambda: None)
    return settings


def overlay(qtbot, save=None, scale=1):
    desktop = QPixmap(400 * scale, 300 * scale)
    desktop.setDevicePixelRatio(scale)
    desktop.fill(Qt.white)
    widget = screen_capture.ScreenCaptureOverlay(desktop, QRect(0, 0, 400, 300), save)
    qtbot.addWidget(widget)
    QTest.mousePress(widget, Qt.LeftButton, pos=QPoint(20, 30))
    QTest.mouseMove(widget, QPoint(200, 180))
    QTest.mouseRelease(widget, Qt.LeftButton, pos=QPoint(200, 180))
    return widget


def test_y_redoes_and_new_annotation_discards_redo(qtbot):
    widget = overlay(qtbot)
    widget._set_tool("Line")
    QTest.mousePress(widget, Qt.LeftButton, pos=QPoint(40, 60))
    QTest.mouseRelease(widget, Qt.LeftButton, pos=QPoint(120, 100))
    original = list(widget.annotations)
    assert len(original) == 1
    QTest.keyClick(widget, Qt.Key_U)
    assert widget.annotations == []
    QTest.keyClick(widget, Qt.Key_Y)
    assert widget.annotations == original
    QTest.keyClick(widget, Qt.Key_U)
    QTest.mousePress(widget, Qt.LeftButton, pos=QPoint(50, 70))
    QTest.mouseRelease(widget, Qt.LeftButton, pos=QPoint(130, 110))
    changed = list(widget.annotations)
    QTest.keyClick(widget, Qt.Key_Y)
    assert widget.annotations == changed
    assert changed != original


def test_capture_desktop_isolates_selected_display_with_native_scale(qapp, monkeypatch):
    from types import SimpleNamespace
    geometry = QRect(-300, -100, 300, 200)
    captured = QPixmap(600, 400)
    captured.fill(Qt.red)
    captured.setDevicePixelRatio(2)
    selected = SimpleNamespace(geometry=lambda: geometry, devicePixelRatio=lambda: 2,
                               grabWindow=lambda _: captured)
    desktop, bounds = screen_capture.capture_desktop(selected)
    assert bounds == geometry
    assert desktop.size() == captured.size()
    assert desktop.devicePixelRatio() == 2
    assert desktop.toImage().pixelColor(200, 100) == QColor("red")


@pytest.mark.parametrize("allowed", [False, True])
def test_macos_capture_permission_check_does_not_prompt(qapp, monkeypatch, allowed):
    import ctypes
    from types import SimpleNamespace
    calls = []
    class Preflight:
        def __call__(self):
            calls.append("preflight")
            return allowed
    monkeypatch.setattr(screen_capture.sys, "platform", "darwin")
    monkeypatch.setattr(screen_capture.QGuiApplication, "platformName", lambda: "cocoa")
    monkeypatch.setattr(ctypes, "CDLL", lambda path: SimpleNamespace(CGPreflightScreenCaptureAccess=Preflight()))
    assert screen_capture._mac_screen_capture_access() is allowed
    assert calls == ["preflight"]


@pytest.mark.parametrize("x", [0, -400])
def test_capture_rejects_permission_filtered_desktop_on_either_monitor(qapp, monkeypatch, x):
    from types import SimpleNamespace
    grabs = []
    selected = SimpleNamespace(geometry=lambda: QRect(x, 0, 400, 300), devicePixelRatio=lambda: 1,
                               grabWindow=lambda _: grabs.append(True) or QPixmap(400, 300))
    monkeypatch.setattr(screen_capture, "_mac_screen_capture_access", lambda: False)
    with pytest.raises(RuntimeError, match="macOS has not granted screen recording access"):
        screen_capture.capture_desktop(selected)
    assert not grabs


def test_macos_permission_failure_does_not_open_capture_or_activate_owner(qtbot, qapp, monkeypatch):
    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QMainWindow
    owner = QMainWindow()
    qtbot.addWidget(owner)
    activations, overlays = [], []
    monkeypatch.setattr(owner, "raise_", lambda: activations.append("raise"))
    monkeypatch.setattr(owner, "activateWindow", lambda: activations.append("activate"))
    monkeypatch.setattr(screen_capture.sys, "platform", "darwin")
    monkeypatch.setattr(screen_capture.QGuiApplication, "platformName", lambda: "cocoa")
    monkeypatch.setattr(screen_capture, "_mac_screen_capture_access", lambda: False)
    monkeypatch.setattr(QTimer, "singleShot", lambda delay, callback: callback())
    monkeypatch.setattr(screen_capture, "ScreenCaptureCompanion", lambda *args: overlays.append(True))
    screen_capture.start_capture(owner, None, overlays.append)
    notice = owner._screenshot_error
    assert notice.isVisible()
    assert notice.parent() is None
    assert not notice.isModal()
    assert notice.testAttribute(Qt.WA_ShowWithoutActivating)
    assert notice.windowFlags() & Qt.WindowDoesNotAcceptFocus
    assert "Screen & System Audio Recording" in notice.text()
    assert not overlays
    assert not activations
    notice.close()
    qapp.processEvents()


def test_macos_permission_notice_requests_access_only_on_settings_click(qtbot, monkeypatch):
    from PySide6.QtGui import QDesktopServices
    from PySide6.QtWidgets import QWidget
    owner = QWidget()
    qtbot.addWidget(owner)
    calls = []
    monkeypatch.setattr(screen_capture.sys, "platform", "darwin")
    monkeypatch.setattr(screen_capture.QGuiApplication, "platformName", lambda: "cocoa")
    monkeypatch.setattr(screen_capture, "_mac_screen_capture_access",
                        lambda **kwargs: calls.append(kwargs) or False)
    monkeypatch.setattr(QDesktopServices, "openUrl", lambda url: calls.append(url.toString()))
    screen_capture._show_capture_error(owner, "Permission needed")
    notice = owner._screenshot_error
    assert calls == []
    next(button for button in notice.buttons() if "Settings" in button.text()).click()
    assert calls == [{}, {"request": True},
                     "x-apple.systempreferences:com.apple.preference.security?Privacy_ScreenCapture"]


def test_capture_uses_pointer_display_at_invocation(qtbot, monkeypatch):
    from types import SimpleNamespace
    from PySide6.QtCore import QTimer
    primary = SimpleNamespace(geometry=lambda: QRect(0, 0, 400, 300))
    other = SimpleNamespace(geometry=lambda: QRect(-400, 0, 400, 300))
    pointer = [QPoint(-100, 100)]
    monkeypatch.setattr(screen_capture.QCursor, "pos", lambda: pointer[0])
    monkeypatch.setattr(screen_capture.QGuiApplication, "screens", lambda: [primary, other])
    monkeypatch.setattr(screen_capture.QGuiApplication, "primaryScreen", lambda: primary)
    monkeypatch.setattr(screen_capture.QGuiApplication, "screenAt", lambda pos: other if pos.x() < 0 else primary)
    monkeypatch.setattr(screen_capture.QGuiApplication, "platformName", lambda: "cocoa")
    pending, captured, shown = [], [], []
    monkeypatch.setattr(QTimer, "singleShot", lambda delay, callback: pending.append(callback))
    def capture(screen):
        captured.append(screen)
        return QPixmap(400, 300), screen.geometry()
    monkeypatch.setattr(screen_capture, "capture_desktop", capture)
    class Overlay:
        def __init__(self, parent, desktop, geometry, save, restore):
            self.geometry = geometry
            self.restore = restore
        def present(self): pass
    monkeypatch.setattr(screen_capture, "ScreenCaptureCompanion", Overlay)
    snapshots = []
    restore = lambda: None
    monkeypatch.setattr(screen_capture, "capture_focus_restore", lambda: snapshots.append(True) or restore)
    parent = SimpleNamespace()
    screen_capture.start_capture(parent, None, shown.append)
    assert snapshots == [True]
    assert shown == []
    pointer[0] = QPoint(100, 100)
    pending.pop()()
    assert captured == [other]
    assert shown[0].geometry == QRect(-400, 0, 400, 300)
    assert shown[0].restore is restore


@pytest.mark.parametrize("tool", ["Line", "Arrow", "Circle", "Box", "Highlight", "Pixelate", "Numbering", "Text overlay", "Draw"])
@pytest.mark.parametrize("modifier", [Qt.ControlModifier, Qt.MetaModifier])
def test_selected_item_clipboard_duplicate_and_undo(qtbot, tool, modifier):
    widget = overlay(qtbot)
    widget.show()
    payload = {"Text overlay": screen_capture.TextAnnotation("Hello", 22),
               "Highlight": screen_capture.HighlightStroke((QPointF(60, 75), QPointF(80, 95)), 12),
               "Pixelate": screen_capture.HighlightStroke((QPointF(60, 75), QPointF(80, 95)), 12),
               "Draw": (QPointF(60, 75), QPointF(80, 95))}.get(tool, "1" if tool == "Numbering" else "")
    original = (tool, QPointF(60, 75), QPointF(80, 95), QColor("#80ff0000"), payload)
    widget.annotations = [original]
    widget._set_tool("Select")
    widget._selected_annotation = 0
    QTest.keyClick(widget, Qt.Key_C, modifier)
    QTest.keyClick(widget, Qt.Key_V, modifier)
    assert widget.isVisible()
    assert len(widget.annotations) == 2
    duplicate = widget.annotations[1]
    assert duplicate[0] == tool
    assert duplicate[1] == original[1] + QPointF(16, 16)
    assert duplicate[3] == original[3]
    expected_payload = tuple(p + QPointF(16, 16) for p in payload) if tool == "Draw" else payload
    if tool in ("Highlight", "Pixelate"):
        expected_payload = screen_capture.HighlightStroke(tuple(p + QPointF(16, 16) for p in payload.points), payload.width)
    assert duplicate[4] == expected_payload
    assert widget._selected_annotation == 1
    QTest.keyClick(widget, Qt.Key_V, modifier)
    assert widget.annotations[2][1] == original[1] + QPointF(32, 32)
    widget.undo()
    assert len(widget.annotations) == 2
    widget.undo()
    assert widget.annotations == [original]
    widget.close()


def test_inline_text_retains_text_copy_paste(qtbot):
    widget = overlay(qtbot)
    widget.show()
    widget._begin_text(QPointF(60, 90))
    QTest.keyClicks(widget.text_editor, "Hello")
    widget.text_editor.selectAll()
    QTest.keyClick(widget.text_editor, Qt.Key_C, Qt.ControlModifier)
    assert QApplication.clipboard().text() == "Hello"
    QTest.keyClick(widget.text_editor, Qt.Key_Right)
    QTest.keyClick(widget.text_editor, Qt.Key_V, Qt.ControlModifier)
    assert widget.text_editor.toPlainText() == "HelloHello"
    widget.close()


def test_highlight_swipe_resizes_renders_translucently_and_undoes(qtbot):
    from PySide6.QtGui import QWheelEvent
    widget = overlay(qtbot)
    widget.show()
    QTest.keyClick(widget, Qt.Key_H)
    assert widget.tool == "Highlight"
    event = QWheelEvent(QPointF(60, 90), QPointF(60, 90), QPoint(), QPoint(0, 120),
                        Qt.NoButton, Qt.ControlModifier, Qt.NoScrollPhase, False)
    widget.wheelEvent(event)
    assert widget._highlight_width == 20
    QTest.mousePress(widget, Qt.LeftButton, pos=QPoint(60, 90))
    QTest.mouseMove(widget, QPoint(100, 90))
    QTest.mouseRelease(widget, Qt.LeftButton, pos=QPoint(140, 90))
    assert widget.annotations[0][4].width == 20
    image = widget.rendered_image()
    tinted = image.pixelColor(80, 60)  # Canvas (100,90), relative to region (20,30).
    assert tinted.red() == 255
    assert tinted.green() == 255
    assert 150 < tinted.blue() < 220
    assert image.pixelColor(80, 40) == QColor("white")
    assert widget._hit_annotation(QPointF(100, 90)) == 0
    widget.undo()
    assert widget.annotations == []
    widget.close()


def test_highlight_color_is_independent_and_persisted(qtbot, monkeypatch):
    widget = overlay(qtbot)
    widget.show()
    assert widget.highlight_color == QColor("yellow")
    widget._set_tool("Highlight")
    initial = []
    def choose(current, owner, title):
        initial.append((QColor(current), title))
        return QColor("lime")
    monkeypatch.setattr(screen_capture.QColorDialog, "getColor", choose)
    widget.choose_color()
    assert initial == [(QColor("yellow"), "Highlight color")]
    assert widget.color == QColor("red")
    assert widget.highlight_color == QColor("lime")
    QTest.mousePress(widget, Qt.LeftButton, pos=QPoint(60, 90))
    QTest.mouseRelease(widget, Qt.LeftButton, pos=QPoint(100, 90))
    assert widget.annotations[-1][3] == QColor("lime")
    widget._set_tool("Line")
    monkeypatch.setattr(screen_capture.QColorDialog, "getColor", lambda *args: QColor("blue"))
    widget.choose_color()
    assert widget.color == QColor("blue")
    assert widget.highlight_color == QColor("lime")
    second = overlay(qtbot)
    assert second.color == QColor("blue")
    assert second.highlight_color == QColor("lime")
    widget.close()
    second.close()


def test_palette_icon_is_white(qtbot):
    widget = overlay(qtbot)
    button = next(button for button in widget.toolbar.findChildren(screen_capture.QPushButton)
                  if button.accessibleName() == "Color")
    image = button.icon().pixmap(24, 24).toImage()
    colors = [image.pixelColor(x, y) for x in range(image.width()) for y in range(image.height())
              if image.pixelColor(x, y).alpha() > 200]
    assert colors
    assert all(c.red() == c.green() == c.blue() == 255 for c in colors)
    widget.close()


@pytest.mark.parametrize("tool, initial, resized", [("Highlight", 18, 20), ("Pixelate", 36, 40)])
def test_brush_size_indicator_tracks_pointer_and_scroll_without_exporting(qtbot, tool, initial, resized):
    from PySide6.QtGui import QMouseEvent, QWheelEvent
    from PySide6.QtCore import QEvent
    widget = overlay(qtbot)
    widget.show()
    widget._set_tool(tool)
    QApplication.sendEvent(widget, QMouseEvent(QEvent.MouseMove, QPointF(100, 90), QPointF(100, 90),
        Qt.NoButton, Qt.NoButton, Qt.NoModifier))
    assert widget._brush_bounds().center() == QPointF(100, 90)
    assert widget._brush_bounds().width() == initial
    assert widget.brush_size_label.isVisible()
    assert widget.brush_size_label.text() == f"{initial} px"
    before = widget.rendered_image()
    event = QWheelEvent(QPointF(100, 90), QPointF(100, 90), QPoint(), QPoint(0, 120),
                        Qt.NoButton, Qt.ControlModifier, Qt.NoScrollPhase, False)
    widget.wheelEvent(event)
    assert widget._brush_bounds().width() == resized
    assert widget.brush_size_label.text() == f"{resized} px"
    assert widget.rendered_image() == before
    widget.leaveEvent(QEvent(QEvent.Leave))
    assert widget._brush_bounds().isEmpty()
    widget._set_tool("Select")
    assert widget.brush_size_label.isHidden()
    widget.close()


@pytest.mark.parametrize("scale", [1, 2])
def test_pixelate_swipe_removes_fine_detail_and_preserves_outside(qtbot, scale):
    from PySide6.QtGui import QPainter, QWheelEvent
    widget = overlay(qtbot, scale=scale)
    widget.show()
    # Fine black/white stripes become solid averaged mosaic blocks.
    painter = QPainter(widget.desktop)
    painter.setPen(Qt.black)
    for x in range(40, 161, 2):
        painter.drawLine(x, 50, x, 130)
    painter.end()
    before = widget.rendered_image()
    QTest.keyClick(widget, Qt.Key_P)
    assert widget.tool == "Pixelate"
    event = QWheelEvent(QPointF(60, 90), QPointF(60, 90), QPoint(), QPoint(0, 120),
                        Qt.NoButton, Qt.ControlModifier, Qt.NoScrollPhase, False)
    widget.wheelEvent(event)
    assert widget._pixelate_width == 40
    QTest.mousePress(widget, Qt.LeftButton, pos=QPoint(60, 90))
    QTest.mouseMove(widget, QPoint(100, 90))
    QTest.mouseRelease(widget, Qt.LeftButton, pos=QPoint(140, 90))
    after = widget.rendered_image()
    values = [after.pixelColor(x * scale, 60 * scale).red() for x in range(65, 85)]
    assert all(30 < value < 225 for value in values)
    assert len(set(values)) <= 3
    assert after.pixelColor(80 * scale, 25 * scale) == before.pixelColor(80 * scale, 25 * scale)
    assert widget._hit_annotation(QPointF(100, 90)) == 0
    widget.undo()
    assert widget.rendered_image() == before
    widget.close()


def test_region_selection_and_all_annotations_render_without_controls(qtbot):
    widget = overlay(qtbot)
    assert widget._selected
    assert widget.toolbar.isVisible()
    for tool in ("Line", "Arrow", "Circle", "Box", "Numbering", "Text overlay"):
        widget.annotations = [(tool, QPointF(60, 65), QPointF(120, 115), QColor("red"), "1" if tool == "Numbering" else "Hi")]
        image = widget.rendered_image()
        assert image.size() == widget.selection.size()
        red = sum(image.pixelColor(x, y).red() > 180 and image.pixelColor(x, y).green() < 100
                  for x in range(image.width()) for y in range(image.height()))
        assert red > 10, tool
        assert image.pixelColor(0, 0) == QColor("white")
    widget.undo()
    assert widget.annotations == []
    widget.close()


def test_color_persists_and_copy_exports_only_selected_pixels(qtbot, monkeypatch):
    widget = overlay(qtbot, scale=2)
    assert widget.color == QColor("red")
    monkeypatch.setattr(screen_capture.QColorDialog, "getColor", lambda *a: QColor("#00aa55"))
    widget.choose_color()
    QTest.keyClick(widget, Qt.Key_C, Qt.ControlModifier)
    image = QApplication.clipboard().image()
    assert image.width() == widget.selection.width() * 2
    assert image.height() == widget.selection.height() * 2
    assert image.pixelColor(0, 0) == QColor("white")
    second = overlay(qtbot)
    assert second.color == QColor("#00aa55")
    second.close()


def test_save_attachment_and_failure_retains_editable_capture(qtbot, monkeypatch):
    saved = []
    def save(image):
        saved.append(image)
        return "capture.png"
    widget = overlay(qtbot, save)
    signals = []
    widget.attachmentSaved.connect(signals.append)
    QTest.keyClick(widget, Qt.Key_S, Qt.ControlModifier)
    assert len(saved) == 1
    assert signals == ["capture.png"]
    def fail(image):
        raise OSError("disk full")
    widget = overlay(qtbot, fail)
    warnings = []
    monkeypatch.setattr(screen_capture.QMessageBox, "warning", lambda *a: warnings.append(a[-1]))
    widget.save_attachment()
    assert warnings == ["disk full"]
    assert widget.isVisible()
    widget.close()


def test_preferences_save_shortcut(isolated_settings, qtbot):
    prefs = screen_capture.ScreenCapturePreferences()
    qtbot.addWidget(prefs)
    assert prefs.hotkey.keySequence().toString() == "Alt+Shift+S"
    prefs.hotkey.setKeySequence("Ctrl+Alt+G")
    prefs.save()
    second = screen_capture.ScreenCapturePreferences()
    qtbot.addWidget(second)
    assert second.hotkey.keySequence().toString() == "Ctrl+Alt+G"


def test_modal_dialog_blocks_global_and_direct_capture(qtbot, monkeypatch):
    from types import SimpleNamespace
    from PySide6.QtWidgets import QDialog
    from sp.app.ui.screen_capture_hotkeys import CaptureShortcut
    from sp.app.ui.attachments_panel import AttachmentsPanel
    calls = []
    controller = CaptureShortcut(QApplication.instance())
    target = SimpleNamespace(_capture_screen=lambda **kwargs: calls.append("capture"))
    monkeypatch.setattr(controller, "_live_windows", lambda: [target])
    controller._last_window = lambda: target
    modal = QDialog()
    qtbot.addWidget(modal)
    modal.hide()
    modal.setWindowModality(Qt.ApplicationModal)
    modal.show()
    assert QApplication.activeModalWidget() is modal
    controller._activate("capture")
    AttachmentsPanel._capture_screen(SimpleNamespace())
    screen_capture.start_capture(SimpleNamespace(), None, calls.append)
    assert not calls
    modal.close()
    controller._activate("capture")
    assert calls == ["capture"]


def test_capture_cancelled_if_modal_opens_during_delay(qtbot, monkeypatch):
    from types import SimpleNamespace
    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QDialog
    pending, captures = [], []
    monkeypatch.setattr(QTimer, "singleShot", lambda delay, callback: pending.append(callback))
    monkeypatch.setattr(screen_capture, "capture_desktop", lambda *args: captures.append(True))
    parent = SimpleNamespace()
    screen_capture.start_capture(parent, None, lambda *args: captures.append(True))
    assert parent._screenshot_pending
    modal = QDialog()
    qtbot.addWidget(modal)
    modal.hide()
    modal.setWindowModality(Qt.ApplicationModal)
    modal.show()
    pending.pop()()
    assert not captures
    assert not parent._screenshot_pending
    modal.close()


def test_attachment_destination_is_bound_before_page_switch(qtbot, monkeypatch, tmp_path):
    from types import SimpleNamespace
    from sp.app.ui.attachments_panel import AttachmentsPanel
    first = tmp_path / "first" / "page.md"
    first.parent.mkdir()
    first.write_text("page")
    second = tmp_path / "second.md"
    second.write_text("second")
    callbacks = []
    changed = []
    monkeypatch.setattr(screen_capture, "start_capture", lambda parent, save, opened: callbacks.append(save))
    panel = SimpleNamespace(current_page_path=first, _remote_mode=False, _http_client=None,
                            _current_page_key=lambda: "first:page", window=lambda: SimpleNamespace(),
                            _refresh_attachments=lambda: None,
                            attachmentsModified=SimpleNamespace(emit=changed.append))
    AttachmentsPanel._capture_screen(panel)
    panel.current_page_path = second
    image = QImage(10, 20, QImage.Format_ARGB32)
    image.fill(Qt.red)
    filename = callbacks[0](image)
    assert (first.parent / filename).is_file()
    assert not (second.parent / filename).exists()
    assert QImage(str(first.parent / filename)).size() == image.size()
    assert changed == ["screen capture saved"]


def test_global_capture_shortcut_refresh_routes_to_last_window(qapp, monkeypatch, isolated_settings):
    from types import SimpleNamespace
    from PySide6.QtGui import QAction
    from sp.app.ui import screen_capture_hotkeys
    from sp.app.ui.recording_hotkeys import RecordingHotkeys
    monkeypatch.setattr(screen_capture_hotkeys, "QSettings", lambda *args: isolated_settings)
    monkeypatch.setattr(RecordingHotkeys, "start", lambda self: None)
    controller = screen_capture_hotkeys.CaptureShortcut(qapp)
    called = []
    window = SimpleNamespace(_capture_region_action=QAction(), _capture_screen=lambda **kwargs: called.append(kwargs["global_only"]))
    monkeypatch.setattr(controller, "_live_windows", lambda: [window])
    controller._last_window = lambda: window
    controller.refresh()
    assert controller.hotkeys._bindings == (("capture", "Alt+Shift+S", "Capture screen region"),)
    controller._activate("capture")
    assert called == [True]
    isolated_settings.setValue("screenCapture/hotkey", "Ctrl+Alt+G")
    controller.refresh()
    assert controller.hotkeys._bindings[0][1] == "Ctrl+Alt+G"
    isolated_settings.setValue("screenCapture/hotkey", "")
    controller.refresh()
    assert controller.hotkeys._bindings == ()
    controller.hotkeys.close()


def test_global_capture_preferences_preserve_existing_macos_physical_modifiers(qtbot, monkeypatch, isolated_settings):
    from PySide6.QtGui import QKeySequence
    from sp.app.ui import recording_hotkeys, screen_capture_hotkeys

    monkeypatch.setattr(recording_hotkeys.sys, "platform", "darwin")
    monkeypatch.setattr(screen_capture, "QSettings", lambda *args: isolated_settings)
    isolated_settings.setValue(screen_capture_hotkeys.CAPTURE_HOTKEY_KEY, "Ctrl+Shift+K")
    preferences = screen_capture.ScreenCapturePreferences()
    qtbot.addWidget(preferences)
    assert preferences.hotkey.keySequence() == QKeySequence.fromString("Meta+Shift+K", QKeySequence.PortableText)
    preferences.hotkey.setKeySequence(QKeySequence.fromString("Ctrl+Shift+K", QKeySequence.PortableText))
    assert preferences.save()
    assert isolated_settings.value(screen_capture_hotkeys.CAPTURE_HOTKEY_KEY) == "Meta+Shift+K"


@pytest.mark.parametrize("allowed", [True, False])
def test_wayland_screenshot_portal_early_response(qapp, monkeypatch, allowed):
    import asyncio
    from dbus_next import Message, Variant
    from types import SimpleNamespace
    worker = screen_capture._PortalScreenshotWorker()
    ready, failed = [], []
    worker.ready.connect(ready.append)
    worker.failed.connect(failed.append)
    class Bus:
        unique_name = ":1.42"
        disconnected = False
        async def connect(self):
            return self
        def add_message_handler(self, callback):
            self.handler = callback
        async def call(self, message):
            message.serial = 1
            message._marshall()
            if message.member == "AddMatch":
                return Message.new_method_return(message)
            assert message.member == "Screenshot"
            assert message.body[1]["interactive"].value is False
            token = message.body[1]["handle_token"].value
            path = "/org/freedesktop/portal/desktop/request/1_42/" + token
            self.handler(Message.new_signal(path, "org.freedesktop.portal.Request", "Response", "ua{sv}",
                [0 if allowed else 1, {"uri": Variant("s", "file:///tmp/capture.png")}]))
            return Message.new_method_return(message, "o", [path])
        def disconnect(self):
            self.disconnected = True
    bus = Bus()
    monkeypatch.setattr("dbus_next.aio.MessageBus", lambda: bus)
    asyncio.run(worker._capture())
    assert bus.disconnected
    assert ready == (["file:///tmp/capture.png"] if allowed else [])
    assert bool(failed) is not allowed


def test_tool_keys_update_checked_buttons_and_actions(qtbot, monkeypatch):
    widget = overlay(qtbot)
    for key, tool in ((Qt.Key_A, "Arrow"), (Qt.Key_S, "Box"), (Qt.Key_O, "Circle"),
                      (Qt.Key_V, "Select"), (Qt.Key_P, "Pixelate"),
                      (Qt.Key_T, "Text overlay"), (Qt.Key_L, "Line")):
        QTest.keyClick(widget, key)
        assert widget.tool == tool
        assert widget.tool_buttons[tool].isChecked()
    widget.annotations.append(("Line", QPointF(40, 40), QPointF(80, 80), QColor("red"), ""))
    QTest.keyClick(widget, Qt.Key_U)
    assert not widget.annotations
    monkeypatch.setattr(screen_capture.QColorDialog, "getColor", lambda *args: QColor("blue"))
    QTest.keyClick(widget, Qt.Key_C)
    assert widget.color == QColor("blue")
    QTest.keyClick(widget, Qt.Key_Escape)
    assert not widget.isVisible()


def test_escape_finishes_text_before_closing_capture(qtbot, qapp):
    widget = overlay(qtbot)
    widget.show()
    widget.activateWindow()
    widget._set_tool("Text overlay")
    widget._begin_text(QPointF(60, 90))
    qapp.processEvents()
    QTest.keyClicks(widget.text_editor, "Keep this annotation")
    QTest.keyClick(widget.text_editor, Qt.Key_Escape)
    assert widget.isVisible()
    assert widget._text_start is None
    assert not widget.text_frame.isVisible()
    assert widget.tool == "Select"
    assert widget.tool_buttons["Select"].isChecked()
    assert widget.annotations[0][4].text == "Keep this annotation"
    QTest.keyClick(widget, Qt.Key_Escape)
    assert not widget.isVisible()


@pytest.mark.parametrize("exit_method", ["escape", "copy", "save"])
def test_capture_exit_restores_focus_after_overlay_closes(qtbot, monkeypatch, exit_method):
    widget = overlay(qtbot, save=lambda image: "capture.png")
    widget.show()
    callbacks = []
    restored = []
    widget._restore_capture_focus = lambda: restored.append("restored")
    monkeypatch.setattr("PySide6.QtCore.QTimer.singleShot", lambda delay, callback: callbacks.append(callback))
    if exit_method == "escape":
        QTest.keyClick(widget, Qt.Key_Escape)
    elif exit_method == "copy":
        QTest.keyClick(widget, Qt.Key_C, Qt.ControlModifier)
    else:
        widget.save_attachment()
    assert not widget.isVisible()
    assert restored == []
    assert len(callbacks) == 1
    callbacks[0]()
    assert restored == ["restored"]


@pytest.mark.parametrize("tool,point,text", [
    ("Line", QPoint(80, 80), ""), ("Arrow", QPoint(80, 80), ""),
    ("Circle", QPoint(80, 80), ""), ("Box", QPoint(80, 80), ""),
    ("Numbering", QPoint(60, 60), "1"), ("Text overlay", QPoint(65, 55), "Hi"),
])
def test_select_moves_each_annotation_and_undo_restores(qtbot, tool, point, text):
    widget = overlay(qtbot)
    original = (tool, QPointF(60, 60), QPointF(100, 100), QColor("red"), text)
    widget.annotations = [original]
    QTest.keyClick(widget, Qt.Key_V)
    assert widget.tool == "Select"
    assert widget.tool_buttons["Select"].isChecked()
    QTest.mousePress(widget, Qt.LeftButton, pos=point)
    assert widget._selected_annotation == 0
    QTest.mouseMove(widget, point + QPoint(20, 25))
    QTest.mouseRelease(widget, Qt.LeftButton, pos=point + QPoint(20, 25))
    moved = widget.annotations[0]
    assert moved[1] == original[1] + QPointF(20, 25)
    assert moved[2] == original[2] + QPointF(20, 25)
    assert len(widget.annotations) == 1
    widget.undo()
    assert widget.annotations == [original]
    widget.close()


def test_select_picks_topmost_clamps_drag_and_deselects_empty_space(qtbot):
    widget = overlay(qtbot)
    first = ("Box", QPointF(60, 60), QPointF(100, 100), QColor("red"), "")
    top = ("Line", QPointF(60, 80), QPointF(100, 80), QColor("blue"), "")
    widget.annotations = [first, top]
    widget._set_tool("Select")
    QTest.mousePress(widget, Qt.LeftButton, pos=QPoint(80, 80))
    assert widget._selected_annotation == 1
    QTest.mouseMove(widget, QPoint(390, 290))
    QTest.mouseRelease(widget, Qt.LeftButton, pos=QPoint(390, 290))
    bounds = widget._annotation_path(widget.annotations[1]).boundingRect().adjusted(-1.5, -1.5, 1.5, 1.5)
    assert QRect(widget.selection).contains(bounds.toAlignedRect())
    assert widget.annotations[0] == first
    QTest.mouseClick(widget, Qt.LeftButton, pos=QPoint(35, 40))
    assert widget._selected_annotation is None
    assert len(widget.annotations) == 2
    widget.close()


def test_freehand_stroke_renders_moves_and_undoes(qtbot):
    widget = overlay(qtbot)
    QTest.keyClick(widget, Qt.Key_D)
    assert widget.tool == "Draw"
    assert widget.tool_buttons["Draw"].isChecked()
    points = [QPoint(50, 60), QPoint(80, 100), QPoint(110, 60), QPoint(140, 100)]
    QTest.mousePress(widget, Qt.LeftButton, pos=points[0])
    for point in points[1:]:
        QTest.mouseMove(widget, point)
    QTest.mouseRelease(widget, Qt.LeftButton, pos=points[-1])
    original = widget.annotations[0]
    assert original[4] == tuple(QPointF(point) for point in points)
    image = widget.rendered_image()
    assert image.pixelColor(80-widget.selection.x(), 100-widget.selection.y()).green() < 100
    QTest.keyClick(widget, Qt.Key_V)
    QTest.mousePress(widget, Qt.LeftButton, pos=points[1])
    assert widget._selected_annotation == 0
    QTest.mouseRelease(widget, Qt.LeftButton, pos=points[1] + QPoint(15, 20))
    assert widget.annotations[0][4] == tuple(QPointF(point) + QPointF(15, 20) for point in points)
    widget.undo()
    assert widget.annotations == [original]
    widget.undo()
    assert not widget.annotations
    widget.close()


def test_numbering_key_and_freehand_single_click(qtbot):
    widget = overlay(qtbot)
    QTest.keyClick(widget, Qt.Key_1)
    assert widget.tool == "Numbering"
    assert widget.tool_buttons["Numbering"].isChecked()
    QTest.mouseClick(widget, Qt.LeftButton, pos=QPoint(60, 60))
    assert widget.annotations[0][4] == "1"
    QTest.keyClick(widget, Qt.Key_D)
    QTest.mouseClick(widget, Qt.LeftButton, pos=QPoint(110, 110))
    assert widget.annotations[1][0] == "Draw"
    assert len(widget.annotations[1][4]) == 1
    assert widget.rendered_image().pixelColor(110-widget.selection.x(), 110-widget.selection.y()).green() < 100
    widget._set_tool("Select")
    assert widget._hit_annotation(QPointF(110, 110)) == 1
    widget.close()


def test_inline_text_accepts_tool_letters_and_exports_multiline(qtbot):
    widget = overlay(qtbot)
    QTest.keyClick(widget, Qt.Key_T)
    QTest.mouseClick(widget, Qt.LeftButton, pos=QPoint(60, 80))
    assert widget.text_editor.isVisible()
    assert widget.text_editor.hasFocus()
    QTest.keyClicks(widget.text_editor, "labcputds1")
    QTest.keyClick(widget.text_editor, Qt.Key_Return)
    QTest.keyClicks(widget.text_editor, "second line")
    assert widget.tool == "Text overlay"
    assert widget.text_editor.toPlainText() == "labcputds1\nsecond line"
    image = widget.rendered_image()
    assert not widget.text_frame.isVisible()
    assert len(widget.annotations) == 1
    payload = widget.annotations[0][4]
    assert payload.text == "labcputds1\nsecond line"
    assert payload.size == 18
    assert any(image.pixelColor(x, y).green() < 100 for x in range(image.width()) for y in range(image.height()))
    widget.undo()
    assert not widget.annotations
    widget.close()


@pytest.mark.parametrize("modifier", [Qt.ControlModifier, Qt.MetaModifier])
def test_inline_text_size_buttons_and_modified_scroll(qtbot, modifier):
    from PySide6.QtGui import QWheelEvent
    widget = overlay(qtbot)
    widget._set_tool("Text overlay")
    QTest.mouseClick(widget, Qt.LeftButton, pos=QPoint(50, 90))
    QTest.keyClicks(widget.text_editor, "Text")
    QTest.mouseClick(widget.text_larger, Qt.LeftButton)
    assert widget._text_size == 20
    QTest.mouseClick(widget.text_smaller, Qt.LeftButton)
    assert widget._text_size == 18
    assert widget.text_editor.hasFocus()
    def scroll(amount, modifiers):
        event = QWheelEvent(QPointF(10, 10), QPointF(widget.text_editor.mapToGlobal(QPoint(10, 10))),
                            QPoint(), QPoint(0, amount), Qt.NoButton, modifiers, Qt.NoScrollPhase, False)
        QApplication.sendEvent(widget.text_editor.viewport(), event)
    scroll(120, modifier)
    assert widget._text_size == 20
    scroll(-120, modifier)
    assert widget._text_size == 18
    scroll(120, Qt.NoModifier)
    assert widget._text_size == 18
    QTest.mouseClick(widget.text_larger, Qt.LeftButton)
    QTest.keyClick(widget.text_editor, Qt.Key_Return, Qt.ControlModifier)
    assert widget.annotations[0][4].size == 20
    assert not widget.text_frame.isVisible()
    assert widget._annotation_path(widget.annotations[0]).boundingRect().height() > 18
    widget.close()


def test_existing_inline_text_reedit_preserves_size_and_undo(qtbot):
    widget = overlay(qtbot)
    widget._set_tool("Text overlay")
    QTest.mouseClick(widget, Qt.LeftButton, pos=QPoint(60, 90))
    QTest.keyClicks(widget.text_editor, "Before")
    widget._change_text_size(8)
    widget._set_tool("Select")
    original = widget.annotations[0]
    point = widget._annotation_path(original).boundingRect().center().toPoint()
    QTest.mouseDClick(widget, Qt.LeftButton, pos=point)
    assert widget.text_editor.isVisible()
    assert widget._text_size == 26
    widget.text_editor.selectAll()
    QTest.keyClicks(widget.text_editor, "After")
    widget._finish_text()
    assert len(widget.annotations) == 1
    assert widget.annotations[0][4].text == "After"
    assert widget.annotations[0][4].size == 26
    widget.undo()
    assert widget.annotations == [original]
    widget.close()


def test_click_off_inline_text_commits_and_returns_to_select(qtbot):
    widget = overlay(qtbot)
    widget._set_tool("Text overlay")
    QTest.mouseClick(widget, Qt.LeftButton, pos=QPoint(50, 80))
    QTest.keyClicks(widget.text_editor, "Done")
    QTest.mouseClick(widget, Qt.LeftButton, pos=QPoint(180, 160))
    assert widget.tool == "Select"
    assert widget.tool_buttons["Select"].isChecked()
    assert not widget.text_frame.isVisible()
    assert widget._text_start is None
    assert len(widget.annotations) == 1
    assert widget.annotations[0][4].text == "Done"
    QTest.mouseClick(widget, Qt.LeftButton, pos=QPoint(180, 160))
    assert len(widget.annotations) == 1
    assert not widget.text_frame.isVisible()
    widget.close()


def test_ctrl_s_commits_inline_text_and_saves_capture(qtbot):
    saved = []
    widget = overlay(qtbot, lambda image: saved.append(image) or "capture.png")
    widget._set_tool("Text overlay")
    QTest.mouseClick(widget, Qt.LeftButton, pos=QPoint(50, 90))
    QTest.keyClicks(widget.text_editor, "Save inline")
    QTest.keyClick(widget.text_editor, Qt.Key_S, Qt.ControlModifier)
    assert len(saved) == 1
    assert widget.annotations[0][4].text == "Save inline"
    assert not widget.isVisible()


@pytest.mark.parametrize("stale_page", [False, True])
@pytest.mark.parametrize("save_method", ["shortcut", "paperclip"])
def test_main_capture_binds_active_page_before_lazy_attachment_sync(qtbot, monkeypatch, tmp_path, stale_page, save_method):
    from types import SimpleNamespace
    from sp.app.ui.main_window import MainWindow
    from sp.app.ui.attachments_panel import AttachmentsPanel
    old = tmp_path / "old" / "page.md"
    active = tmp_path / "active" / "page.md"
    for page in (old, active):
        page.parent.mkdir()
        page.write_text("page")
    panel = AttachmentsPanel()
    qtbot.addWidget(panel)
    panel.set_vault_root(str(tmp_path))
    if stale_page:
        panel.set_page(old)
    captures = []
    def start(parent, save, opened):
        desktop = QPixmap(400, 300)
        desktop.fill(Qt.white)
        widget = screen_capture.ScreenCaptureOverlay(desktop, QRect(0, 0, 400, 300), save)
        qtbot.addWidget(widget)
        opened(widget)
        widget.selection = QRect(20, 30, 180, 150)
        widget._selected = True
        captures.append(widget)
    monkeypatch.setattr(screen_capture, "start_capture", start)
    owner = SimpleNamespace(vault_root=str(tmp_path), current_path="/active/page.md",
                            right_panel=SimpleNamespace(attachments_panel=panel))
    MainWindow._capture_screen(owner)
    assert panel.current_page_path == active
    widget = captures[0]
    assert widget.save_image is not None
    # Switching pages during annotation must not redirect the saved PNG.
    panel.set_page(old)
    owner.current_path = "/old/page.md"
    if save_method == "shortcut":
        QTest.keyClick(widget, Qt.Key_S, Qt.ControlModifier)
    else:
        widget.save_attachment()
    files = list(active.parent.glob("capture-*.png"))
    assert len(files) == 1
    assert QImage(str(files[0])).size() == widget.selection.size()
    assert not list(old.parent.glob("capture-*.png"))
    assert not widget.isVisible()


def test_global_capture_save_shortcut_uses_file_picker_and_saves_selection(qtbot, monkeypatch, tmp_path):
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QPushButton
    desktop = QPixmap(400, 300)
    desktop.fill(Qt.red)
    overlay = screen_capture.ScreenCaptureOverlay(desktop, QRect(0, 0, 400, 300))
    qtbot.addWidget(overlay)
    overlay.selection = QRect(10, 20, 120, 100)
    overlay._selected = True
    destination = tmp_path / "capture.png"
    monkeypatch.setattr(screen_capture, "choose_capture_file", lambda *args: destination)
    overlay.show()
    assert not any(button.accessibleName().startswith("Attach") for button in overlay.toolbar.findChildren(QPushButton))
    QTest.keyClick(overlay, Qt.Key_S, Qt.ControlModifier)
    saved = QPixmap(str(destination))
    assert (saved.width(), saved.height()) == (120, 100)
    assert saved.toImage().pixelColor(0, 0) == QColor(Qt.red)


@pytest.mark.parametrize("contextual", [False, True])
@pytest.mark.parametrize("outcome", ["saved", "cancel", "error"])
def test_save_as_closes_capture_only_after_success(qtbot, monkeypatch, tmp_path, contextual, outcome):
    from shiboken6 import isValid

    widget = overlay(qtbot, save=(lambda image: "attached.png") if contextual else None)
    closed, warnings = [], []
    widget.captureClosed.connect(lambda: closed.append(True))
    destination = tmp_path / "saved.png"
    if outcome == "error":
        destination = tmp_path / "missing-folder" / "saved.png"
    monkeypatch.setattr(screen_capture, "choose_capture_file",
                        lambda *args: None if outcome == "cancel" else destination)
    monkeypatch.setattr(screen_capture.QMessageBox, "warning", lambda *args: warnings.append(args))
    save_as = next(button for button in widget.toolbar.findChildren(screen_capture.QPushButton)
                   if button.accessibleName().startswith("Save As"))
    QTest.mouseClick(save_as, Qt.LeftButton)
    if outcome == "saved":
        assert not widget.isVisible()
        assert closed == [True]
    QTest.qWait(5)
    if outcome == "saved":
        assert not QImage(str(destination)).isNull()
        assert closed == [True]
        assert not isValid(widget) or not widget.isVisible()
    else:
        assert widget.isVisible()
        assert not closed
        assert not destination.exists()
    assert bool(warnings) == (outcome == "error")


def test_global_capture_does_not_bind_page_left_open(qtbot, monkeypatch, tmp_path):
    from sp.app.ui.attachments_panel import AttachmentsPanel
    page = tmp_path / "Page.md"
    page.write_text("Page")
    panel = AttachmentsPanel()
    qtbot.addWidget(panel)
    panel.set_page(page)
    launches = []
    monkeypatch.setattr(screen_capture, "start_capture", lambda parent, save, opened: launches.append(save))
    panel._capture_screen(global_only=True)
    panel._capture_screen()
    assert launches[0] is None
    assert callable(launches[1])


@pytest.mark.parametrize("contextual", [False, True])
def test_capture_toolbar_has_one_save_as_and_rotates_output(qtbot, contextual):
    from PySide6.QtGui import QPainter
    from PySide6.QtWidgets import QPushButton

    desktop = QPixmap(160, 120)
    desktop.fill(Qt.red)
    painter = QPainter(desktop)
    painter.fillRect(40, 10, 30, 35, Qt.blue)
    painter.end()
    overlay = screen_capture.ScreenCaptureOverlay(
        desktop, QRect(0, 0, 160, 120), (lambda image: "saved") if contextual else None
    )
    qtbot.addWidget(overlay)
    overlay.selection = QRect(10, 10, 60, 35)
    overlay._selected = True
    buttons = overlay.toolbar.findChildren(QPushButton)
    assert sum(button.accessibleName().startswith("Save As") for button in buttons) == 1
    rotate = next(button for button in buttons if button.accessibleName() == "Rotate 90° clockwise")
    assert not rotate.icon().isNull()
    rotate.click()
    image = overlay.rendered_image()
    assert (image.width(), image.height()) == (35, 60)
    assert image.pixelColor(0, 0) == QColor(Qt.red)
    assert image.pixelColor(0, 59) == QColor(Qt.blue)
    overlay.undo()
    assert overlay.rendered_image().size().width() == 60
    overlay.redo()
    assert overlay.rendered_image().size().width() == 35
    overlay.close()


def test_r_rotates_region_and_still_types_in_text_annotation(qtbot):
    from PySide6.QtTest import QTest

    desktop = QPixmap(240, 200)
    desktop.fill(Qt.red)
    overlay = screen_capture.ScreenCaptureOverlay(desktop, QRect(0, 0, 240, 200))
    qtbot.addWidget(overlay)
    overlay.selection = QRect(10, 10, 100, 80)
    overlay._selected = True
    overlay.show()
    overlay.activateWindow()
    QTest.qWait(10)
    QTest.keyClick(overlay, Qt.Key_R)
    assert overlay.rendered_image().size().width() == 80
    overlay._begin_text(QPointF(30, 50))
    QTest.keyClicks(overlay.text_editor, "r")
    assert overlay.text_editor.toPlainText() == "r"
    assert overlay.selection.width() == 80
    overlay.close()
