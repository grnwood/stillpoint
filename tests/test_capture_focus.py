import pytest

from sp.app.ui import capture_focus


@pytest.mark.parametrize("system,platform,backend", [
    ("darwin", "cocoa", "_MacFocus"), ("win32", "windows", "_WindowsFocus"),
    ("linux", "xcb", "_X11Focus"),
])
@pytest.mark.parametrize("foreground,expected", [((2, 100), [(1, 200)]), ((3, 300), []), ((1, 200), []), ((0, 0), [(1, 200)])])
def test_capture_restores_previous_app_only_if_stillpoint_has_focus(monkeypatch, system, platform, backend, foreground, expected):
    state = [(1, 200)]
    activated = []
    class Backend:
        def foreground(self):
            return state[0]
        def activate(self, target):
            activated.append(target)
    monkeypatch.setattr(capture_focus.sys, "platform", system)
    monkeypatch.setattr(capture_focus.QGuiApplication, "platformName", lambda: platform)
    monkeypatch.setattr(capture_focus.os, "getpid", lambda: 100)
    monkeypatch.setattr(capture_focus, backend, Backend)
    restore = capture_focus.capture_focus_restore()
    state[0] = foreground
    restore()
    restore()
    assert activated == expected


@pytest.mark.parametrize("foreground", [(0, 0), (1, 0), (1, 100)])
def test_unknown_or_already_focused_stillpoint_needs_no_handoff(monkeypatch, foreground):
    class Backend:
        def foreground(self):
            return foreground
    monkeypatch.setattr(capture_focus.sys, "platform", "darwin")
    monkeypatch.setattr(capture_focus.QGuiApplication, "platformName", lambda: "cocoa")
    monkeypatch.setattr(capture_focus.os, "getpid", lambda: 100)
    monkeypatch.setattr(capture_focus, "_MacFocus", Backend)
    assert capture_focus.capture_focus_restore() is None


def test_wayland_leaves_focus_to_compositor(monkeypatch):
    monkeypatch.setattr(capture_focus.QGuiApplication, "platformName", lambda: "wayland")
    assert capture_focus.capture_focus_restore() is None


def test_focus_backend_failure_does_not_block_capture(monkeypatch):
    monkeypatch.setattr(capture_focus.sys, "platform", "darwin")
    monkeypatch.setattr(capture_focus.QGuiApplication, "platformName", lambda: "cocoa")
    def unavailable():
        raise OSError("unavailable")
    monkeypatch.setattr(capture_focus, "_MacFocus", unavailable)
    assert capture_focus.capture_focus_restore() is None


def test_helper_process_may_return_focus_to_original_app(monkeypatch):
    state = [(1, 200)]
    activated = []
    class Backend:
        def foreground(self): return state[0]
        def activate(self, target): activated.append(target)
    monkeypatch.setattr(capture_focus.sys, "platform", "darwin")
    monkeypatch.setattr(capture_focus.QGuiApplication, "platformName", lambda: "cocoa")
    monkeypatch.setattr(capture_focus.os, "getpid", lambda: 100)
    monkeypatch.setattr(capture_focus, "_MacFocus", Backend)
    restore = capture_focus.capture_focus_restore()
    restore.allow_process(150)
    state[0] = (2, 150)
    restore()
    assert activated == [(1, 200)]
