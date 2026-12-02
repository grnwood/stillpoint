"""Best-effort native focus handoff after a temporary screen capture overlay."""
from __future__ import annotations

import ctypes
from contextlib import closing
import os
import sys

from PySide6.QtGui import QGuiApplication


class _MacFocus:
    def __init__(self):
        self.objc = ctypes.CDLL("/usr/lib/libobjc.A.dylib")
        self.objc.objc_getClass.argtypes = [ctypes.c_char_p]
        self.objc.objc_getClass.restype = ctypes.c_void_p
        self.objc.sel_registerName.argtypes = [ctypes.c_char_p]
        self.objc.sel_registerName.restype = ctypes.c_void_p
        self.address = ctypes.cast(self.objc.objc_msgSend, ctypes.c_void_p).value

    def send(self, result, receiver, selector, arguments=(), values=()):
        function = ctypes.CFUNCTYPE(result, ctypes.c_void_p, ctypes.c_void_p, *arguments)(self.address)
        return function(receiver, self.objc.sel_registerName(selector), *values)

    def foreground(self):
        workspace = self.send(ctypes.c_void_p, self.objc.objc_getClass(b"NSWorkspace"), b"sharedWorkspace")
        application = self.send(ctypes.c_void_p, workspace, b"frontmostApplication")
        pid = self.send(ctypes.c_int, application, b"processIdentifier") if application else 0
        return pid, pid

    def activate(self, target):
        application = self.send(ctypes.c_void_p, self.objc.objc_getClass(b"NSRunningApplication"),
                                b"runningApplicationWithProcessIdentifier:", (ctypes.c_int,), (target[0],))
        if application:
            # No ActivateAllWindows: return to the application's last active window.
            self.send(ctypes.c_bool, application, b"activateWithOptions:", (ctypes.c_ulong,), (0,))


class _WindowsFocus:
    def __init__(self):
        self.user32 = ctypes.WinDLL("user32", use_last_error=True)
        self.user32.GetForegroundWindow.restype = ctypes.c_void_p
        self.user32.GetWindowThreadProcessId.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong)]
        self.user32.GetWindowThreadProcessId.restype = ctypes.c_ulong
        self.user32.SetForegroundWindow.argtypes = [ctypes.c_void_p]
        self.user32.SetForegroundWindow.restype = ctypes.c_bool

    def window_pid(self, window):
        pid = ctypes.c_ulong()
        self.user32.GetWindowThreadProcessId(window, ctypes.byref(pid))
        return pid.value

    def foreground(self):
        window = self.user32.GetForegroundWindow()
        return window, self.window_pid(window) if window else 0

    def activate(self, target):
        # Do not activate a recycled window handle after its owner exits.
        if self.window_pid(target[0]) == target[1]:
            self.user32.SetForegroundWindow(target[0])


class _X11Focus:
    def foreground(self):
        from Xlib import Xatom, display
        with closing(display.Display()) as connection:
            root = connection.screen().root
            active = root.get_full_property(connection.intern_atom("_NET_ACTIVE_WINDOW"), Xatom.WINDOW)
            if active is None or not len(active.value) or not active.value[0]:
                return 0, 0
            window = connection.create_resource_object("window", int(active.value[0]))
            pid = window.get_full_property(connection.intern_atom("_NET_WM_PID"), Xatom.CARDINAL)
            return window.id, int(pid.value[0]) if pid is not None and len(pid.value) else 0

    def activate(self, target):
        from Xlib import X, Xatom, display, protocol
        with closing(display.Display()) as connection:
            window = connection.create_resource_object("window", target[0])
            pid = window.get_full_property(connection.intern_atom("_NET_WM_PID"), Xatom.CARDINAL)
            if pid is None or not len(pid.value) or int(pid.value[0]) != target[1]:
                return
            root = connection.screen().root
            active = root.get_full_property(connection.intern_atom("_NET_ACTIVE_WINDOW"), Xatom.WINDOW)
            requestor = int(active.value[0]) if active is not None and len(active.value) else 0
            event = protocol.event.ClientMessage(window=target[0],
                client_type=connection.intern_atom("_NET_ACTIVE_WINDOW"),
                data=(32, [1, X.CurrentTime, requestor, 0, 0]))
            root.send_event(event, event_mask=X.SubstructureRedirectMask | X.SubstructureNotifyMask)
            connection.flush()


def capture_focus_restore():
    """Snapshot the external app now; return a safe, one-use restore callback.

    Wayland deliberately leaves activation to its compositor. No subprocesses,
    automation permissions, or additional platform dependencies are used here.
    """
    try:
        platform = QGuiApplication.platformName().lower()
        if sys.platform == "darwin" and platform == "cocoa":
            backend = _MacFocus()
        elif sys.platform == "win32" and platform == "windows":
            backend = _WindowsFocus()
        elif platform == "xcb":
            backend = _X11Focus()
        else:
            return None
        target = backend.foreground()
        if not target[0] or not target[1] or target[1] == os.getpid():
            return None
    except Exception:
        return None
    restored = False
    allowed_processes = {os.getpid()}

    def restore():
        nonlocal restored
        if restored:
            return
        restored = True
        try:
            current = backend.foreground()
            # If the user switched elsewhere during capture, honor that choice.
            if current[0] and current[1] not in allowed_processes:
                return
            backend.activate(target)
        except Exception:
            pass  # A closed target or unavailable window manager is harmless.

    restore.allow_process = allowed_processes.add
    return restore
