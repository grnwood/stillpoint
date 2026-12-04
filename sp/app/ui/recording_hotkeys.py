"""Native global hotkeys for recording and Quick Capture."""
from __future__ import annotations

import asyncio
import ctypes
import os
from pathlib import Path
import sys
import time
import uuid

from PySide6.QtCore import QAbstractNativeEventFilter, QCoreApplication, QObject, QSettings, QSocketNotifier, QStandardPaths, QThread, QTimer, Qt, Signal
from PySide6.QtGui import QGuiApplication

START_BINDINGS = (("start", "R", "Start screen recording"),)
BINDINGS = (("pause", "P", "Pause/resume screen recording"),
            ("stop", "S", "Stop screen recording and review"))
RECORDING_HOTKEY_FALLBACK = "Use the recording bar or tray."
PORTAL_APP_ID = "app.stillpoint.StillPoint"
HOTKEY_IDS = {action: index for index, action in enumerate(
    ("pause", "stop", "start", "capture", "quick_capture", "focus_stillpoint", "clipboard_manager", "voice_recording"), 1
)}
# CarbonEvents.h: kEventHotKeyPressed / kEventHotKeyReleased.
MAC_HOTKEY_PRESSED = 5
MAC_HOTKEY_RELEASED = 6
# Physical key positions shared by shortcut capture and Carbon registration.
MAC_KEY_CODES = {
    "A": 0, "S": 1, "D": 2, "F": 3, "H": 4, "G": 5,
    "Z": 6, "X": 7, "C": 8, "V": 9, "B": 11, "Q": 12,
    "W": 13, "E": 14, "R": 15, "Y": 16, "T": 17, "1": 18,
    "2": 19, "3": 20, "4": 21, "6": 22, "5": 23, "9": 25,
    "7": 26, "8": 28, "0": 29, "O": 31, "U": 32, "I": 34,
    "P": 35, "L": 37, "J": 38, "K": 40, "N": 45, "M": 46,
    "SPACE": 49, "TAB": 48, "RETURN": 36, "ENTER": 36, "F1": 122, "F2": 120,
    "F3": 99, "F4": 118, "F5": 96, "F6": 97, "F7": 98, "F8": 100,
    "F9": 101, "F10": 109, "F11": 103, "F12": 111,
    "`": 50, "~": 50,
}


def _binding_key(sequence):
    """Legacy letter bindings retain the recording modifier chord."""
    parts = sequence.split("+")
    if len(parts) == 1:
        return ({"CTRL", "ALT", "SHIFT"} if len(sequence) == 1 else set()), sequence
    modifiers, key = {part.upper() for part in parts[:-1]}, parts[-1]
    if key == "~":
        modifiers.add("SHIFT")
    return modifiers, key


def _binding_description(sequence):
    return f"Ctrl+Alt+Shift+{sequence}" if len(sequence) == 1 else sequence


def native_hotkey(sequence):
    """Convert Qt portable modifiers to the physical modifiers used by Carbon."""
    if sys.platform != "darwin":
        return sequence
    return "+".join({"Ctrl": "Meta", "Meta": "Ctrl"}.get(part, part) for part in sequence.split("+"))


def recording_shortcuts(settings=None):
    if settings is None:
        settings = QSettings("StillPoint", "StillPoint")
    return tuple(
        (action, settings.value(f"screenRecording/{action}Hotkey", native_hotkey(_binding_description(default))), label)
        for action, default, label in (*START_BINDINGS, *BINDINGS)
    )


def recording_bindings(actions, settings=None):
    return tuple(
        (action, native_hotkey(sequence), label)
        for action, sequence, label in recording_shortcuts(settings) if action in actions and sequence
    )


def _portal_trigger(sequence):
    parts = _binding_description(sequence).split("+")
    modifiers = ["LOGO" if part.upper() == "META" else part.upper() for part in parts[:-1]]
    key = parts[-1]
    if key == "~" and "SHIFT" not in modifiers:
        modifiers.append("SHIFT")
    keysym = {"Space": "space", "Enter": "KP_Enter", "~": "asciitilde", "`": "grave"}.get(key, key.lower() if len(key) == 1 else key)
    return "+".join([*modifiers, keysym])


class RecordingHotkeys(QObject):
    activated = Signal(str)
    ready = Signal()
    statusChanged = Signal(str)

    def __init__(self, parent=None, *, bindings=BINDINGS, fallback=RECORDING_HOTKEY_FALLBACK):
        super().__init__(parent)
        self._bindings = tuple(bindings)
        self._fallback = fallback
        self.status = "Global shortcuts not registered"
        self._backend = None
        self._last_activation = {}
        self.activation_token = ""
        self._open = False

    def start(self):
        if not self._bindings:
            self._registered("Global shortcuts disabled")
            return
        if self._open:
            self.ready.emit()
            return
        self._open = True
        self.status = "Registering global shortcuts…"
        self.statusChanged.emit(self.status)
        try:
            platform = QGuiApplication.platformName().lower()
            if sys.platform == "win32":
                self._backend = _WindowsHotkeys(self._dispatch, self._bindings)
            elif sys.platform == "darwin":
                self._backend = _MacHotkeys(self._dispatch, self._bindings)
            elif platform.startswith("wayland"):
                self._backend = _PortalHotkeys(QCoreApplication.instance(), bindings=self._bindings, fallback=self._fallback)
                self._backend.activated.connect(self._dispatch)
                self._backend.registered.connect(self._registered)
                self._backend.start()
                return
            elif platform == "xcb":
                self._backend = _X11Hotkeys(self._dispatch, self, self._bindings)
            else:
                raise RuntimeError("this desktop has no supported global-shortcut backend")
            labels = {"start": "start recording", "pause": "pause/resume", "stop": "stop/review", "quick_capture": "Quick Capture", "focus_stillpoint": "Focus StillPoint", "clipboard_manager": "Clipboard Manager", "voice_recording": "Record audio"}
            description = " · ".join(f"{_binding_description(key)}: {labels.get(action, action)}" for action, key, _ in self._bindings)
            self._registered(description.replace("Ctrl+Alt", "Control+Option") if sys.platform == "darwin" else description)
        except Exception as exc:
            self.close()
            self._registered(f"Global shortcuts unavailable: {exc}. {self._fallback}")

    def _registered(self, status):
        if "unavailable" in status.lower() or "were revoked" in status.lower():
            self.close()
        self.status = status
        self.statusChanged.emit(status)
        self.ready.emit()

    def _dispatch(self, action, token=""):
        if not self._open or action not in {binding[0] for binding in self._bindings}:
            return
        now = time.monotonic()
        if now - self._last_activation.get(action, -1) < 0.4:
            return
        self._last_activation[action] = now
        self.activation_token = token
        try:
            self.activated.emit(action)
        finally:
            self.activation_token = ""

    def close(self):
        self._open = False
        if self._backend is not None:
            self._backend.close()
            self._backend = None
        self._last_activation.clear()

    def set_bindings(self, bindings):
        if self._bindings != bindings:
            self.close()
            self._bindings = bindings
            self.status = "Global shortcuts not registered"

    def activate_window(self, window):
        """Supply X11 with the global keypress time, which Qt never received."""
        if isinstance(self._backend, _X11Hotkeys):
            self._backend.activate_window(int(window.winId()))


class _X11Hotkeys:
    def __init__(self, callback, parent, bindings=BINDINGS):
        from Xlib import X, XK, display, error
        self._X = X
        self._display = display.Display()
        self._root = self._display.screen().root
        self._keys = {}
        self._grabs = []
        self._notifier = None
        self._callback = callback
        self._down = set()
        self._activation_time = 0
        try:
            numlock_code = self._display.keysym_to_keycode(XK.string_to_keysym("Num_Lock"))
            numlock_mask = 0
            for modifier, codes in enumerate(self._display.get_modifier_mapping()):
                if numlock_code and numlock_code in codes:
                    numlock_mask |= 1 << modifier
            ignored = {0, X.LockMask, numlock_mask, X.LockMask | numlock_mask}
            self._modifier_mask = X.ControlMask | X.Mod1Mask | X.ShiftMask | X.Mod4Mask
            for action, key, _description in bindings:
                mods, letter = _binding_key(key)
                modifiers = sum(mask for name, mask in (("CTRL", X.ControlMask), ("ALT", X.Mod1Mask),
                                                        ("SHIFT", X.ShiftMask), ("META", X.Mod4Mask)) if name in mods)
                keysym = _portal_trigger(key).rsplit("+", 1)[-1]
                code = self._display.keysym_to_keycode(XK.string_to_keysym(keysym))
                if not code:
                    raise RuntimeError(f"cannot find the {key} key on this keyboard")
                self._keys[code, modifiers] = action
                for lock_mask in ignored:
                    caught = error.CatchError(error.BadAccess)
                    mask = modifiers | lock_mask
                    self._root.grab_key(code, mask, False, X.GrabModeAsync, X.GrabModeAsync, onerror=caught)
                    self._display.sync()
                    if caught.get_error() is not None:
                        raise RuntimeError(f"{_binding_description(key)} is already in use")
                    self._grabs.append((code, mask))
            self._notifier = QSocketNotifier(self._display.fileno(), QSocketNotifier.Read, parent)
            self._notifier.activated.connect(self._events)
        except Exception:
            self.close()
            raise

    def _events(self, *_args):
        # X11 represents auto-repeat as adjacent release/press events with the
        # same timestamp. Retain the held-key state across those pairs.
        events = []
        while self._display.pending_events():
            events.append(self._display.next_event())
        for index, event in enumerate(events):
            if event.type == self._X.KeyRelease:
                following = events[index + 1] if index + 1 < len(events) else None
                repeat = (following is not None and following.type == self._X.KeyPress
                          and following.detail == event.detail and following.time == event.time)
                if not repeat:
                    self._down.discard(event.detail)
            elif event.type == self._X.KeyPress:
                action = self._keys.get((event.detail, event.state & self._modifier_mask))
                if action is not None and event.detail not in self._down:
                    self._down.add(event.detail)
                    self._activation_time = event.time
                    try:
                        self._callback(action)
                    finally:
                        self._activation_time = 0

    def activate_window(self, window_id):
        from Xlib.protocol.event import ClientMessage

        if not self._activation_time:
            return
        # Qt's X connection has an old user timestamp when another app has
        # focus. Use the actual global keypress so focus prevention recognizes
        # this as a user request (EWMH _NET_ACTIVE_WINDOW).
        message = ClientMessage(
            window=window_id,
            client_type=self._display.intern_atom("_NET_ACTIVE_WINDOW"),
            data=(32, [1, self._activation_time, 0, 0, 0]),
        )
        self._root.send_event(message, event_mask=self._X.SubstructureRedirectMask | self._X.SubstructureNotifyMask)
        self._display.flush()

    def close(self):
        if self._notifier is not None:
            self._notifier.setEnabled(False)
            self._notifier.deleteLater()
            self._notifier = None
        if self._display is not None:
            for code, mask in self._grabs:
                self._root.ungrab_key(code, mask)
            self._display.sync()
            self._display.close()
            self._display = None


class _WindowsHotkeys(QAbstractNativeEventFilter):
    def __init__(self, callback, bindings=BINDINGS):
        super().__init__()
        from ctypes import wintypes
        self._msg_type = wintypes.MSG
        self._user32 = ctypes.WinDLL("user32", use_last_error=True)
        self._user32.RegisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int, wintypes.UINT, wintypes.UINT]
        self._user32.RegisterHotKey.restype = wintypes.BOOL
        self._user32.UnregisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int]
        self._user32.UnregisterHotKey.restype = wintypes.BOOL
        self._callback = callback
        self._ids = {}
        self._installed = False
        try:
            for action, key, _ in bindings:
                identifier = 0x534F + HOTKEY_IDS[action]
                mods, letter = _binding_key(key)
                modifiers = sum(mask for name, mask in (("CTRL", 2), ("ALT", 1), ("SHIFT", 4), ("META", 8)) if name in mods)
                vk = {"SPACE": 0x20, "TAB": 0x09, "RETURN": 0x0D, "ENTER": 0x0D, "~": 0xC0, "`": 0xC0}.get(letter.upper(), 0)
                if len(letter) == 1 and letter.isascii() and letter.isalnum():
                    vk = ord(letter.upper())
                elif letter.startswith("F") and letter[1:].isdigit() and 1 <= int(letter[1:]) <= 24:
                    vk = 0x6F + int(letter[1:])
                if not vk:
                    raise RuntimeError(f"unsupported global shortcut key: {letter}")
                if not self._user32.RegisterHotKey(None, identifier, 0x4000 | modifiers, vk):
                    raise RuntimeError(f"{_binding_description(key)} could not be registered (error {ctypes.get_last_error()})")
                self._ids[identifier] = action
            QCoreApplication.instance().installNativeEventFilter(self)
            self._installed = True
        except Exception:
            self.close()
            raise

    def nativeEventFilter(self, event_type, message):
        if bytes(event_type) in (b"windows_generic_MSG", b"windows_dispatcher_MSG"):
            msg = self._msg_type.from_address(int(message))
            if msg.message == 0x0312 and msg.wParam in self._ids:  # WM_HOTKEY
                self._callback(self._ids[msg.wParam])
                return True, 0
        return False, 0

    def close(self):
        if self._installed:
            QCoreApplication.instance().removeNativeEventFilter(self)
            self._installed = False
        for identifier in self._ids:
            self._user32.UnregisterHotKey(None, identifier)
        self._ids.clear()


class _HotkeyID(ctypes.Structure):
    _fields_ = [("signature", ctypes.c_uint32), ("id", ctypes.c_uint32)]


class _EventType(ctypes.Structure):
    _fields_ = [("eventClass", ctypes.c_uint32), ("eventKind", ctypes.c_uint32)]


class _MacHotkeys:
    def __init__(self, callback, bindings=BINDINGS):
        self._carbon = ctypes.CDLL("/System/Library/Frameworks/Carbon.framework/Carbon")
        carbon = self._carbon
        pointer = ctypes.c_void_p
        status = ctypes.c_int32
        self._handler = pointer()
        self._refs = []
        self._ids = {}
        self._callback = callback
        self._held = set()
        carbon.GetEventKind.argtypes = [pointer]
        carbon.GetEventKind.restype = ctypes.c_uint32
        carbon.GetApplicationEventTarget.restype = pointer
        carbon.RegisterEventHotKey.argtypes = [ctypes.c_uint32, ctypes.c_uint32, _HotkeyID, pointer, ctypes.c_uint32, ctypes.POINTER(pointer)]
        carbon.RegisterEventHotKey.restype = status
        carbon.UnregisterEventHotKey.argtypes = [pointer]
        carbon.UnregisterEventHotKey.restype = status
        carbon.RemoveEventHandler.argtypes = [pointer]
        carbon.RemoveEventHandler.restype = status
        handler_type = ctypes.CFUNCTYPE(status, pointer, pointer, pointer)
        self._handler_callback = handler_type(self._event)
        carbon.InstallEventHandler.argtypes = [pointer, handler_type, ctypes.c_uint32, ctypes.POINTER(_EventType), pointer, ctypes.POINTER(pointer)]
        carbon.InstallEventHandler.restype = status
        carbon.GetEventParameter.argtypes = [pointer, ctypes.c_uint32, ctypes.c_uint32, pointer, ctypes.c_uint32, pointer, pointer]
        carbon.GetEventParameter.restype = status
        try:
            specs = (_EventType * 2)(_EventType(int.from_bytes(b"keyb", "big"), MAC_HOTKEY_PRESSED),
                                     _EventType(int.from_bytes(b"keyb", "big"), MAC_HOTKEY_RELEASED))
            target = carbon.GetApplicationEventTarget()
            result = carbon.InstallEventHandler(target, self._handler_callback, 2, specs, None, ctypes.byref(self._handler))
            if result:
                raise RuntimeError(f"could not install macOS hotkey handler ({result})")
            # Carbon uses the physical Control key, not Qt's Command mapping.
            for action, key, _ in bindings:
                identifier = HOTKEY_IDS[action]
                mods, letter = _binding_key(key)
                keycode = MAC_KEY_CODES.get(letter.upper())
                if keycode is None:
                    raise RuntimeError(f"unsupported global shortcut key: {letter}")
                modifiers = sum(mask for name, mask in (("CTRL", 4096), ("ALT", 2048), ("SHIFT", 512), ("META", 256)) if name in mods)
                ref = pointer()
                result = carbon.RegisterEventHotKey(keycode, modifiers,
                    _HotkeyID(int.from_bytes(b"StPr", "big"), identifier), target, 0, ctypes.byref(ref))
                if result:
                    raise RuntimeError(f"{_binding_description(key)} is unavailable ({result})")
                self._refs.append(ref)
                self._ids[identifier] = action
        except Exception:
            self.close()
            raise

    def _event(self, _next, event, _data):
        identifier = _HotkeyID()
        result = self._carbon.GetEventParameter(event, int.from_bytes(b"----", "big"),
            int.from_bytes(b"hkid", "big"), None, ctypes.sizeof(identifier), None, ctypes.byref(identifier))
        if (result == 0 and identifier.signature == int.from_bytes(b"StPr", "big")
                and identifier.id in self._ids):
            kind = self._carbon.GetEventKind(event)
            if kind == MAC_HOTKEY_RELEASED:
                self._held.discard(identifier.id)
            elif kind == MAC_HOTKEY_PRESSED and identifier.id not in self._held:
                self._held.add(identifier.id)
                self._callback(self._ids[identifier.id])
            return 0
        return -9874  # eventNotHandledErr

    def close(self):
        for ref in self._refs:
            self._carbon.UnregisterEventHotKey(ref)
        self._refs.clear()
        if self._handler.value:
            self._carbon.RemoveEventHandler(self._handler)
            self._handler = ctypes.c_void_p()


def installed_portal_app_id() -> str:
    """Select the desktop entry available on this Linux installation."""
    applications = QStandardPaths.ApplicationsLocation
    if (not QStandardPaths.locate(applications, f"{PORTAL_APP_ID}.desktop")
            and QStandardPaths.locate(applications, "stillpoint.desktop")):
        return "stillpoint"
    return PORTAL_APP_ID


class _PortalHotkeys(QThread):
    activated = Signal(str, str)
    registered = Signal(str)

    def __init__(self, parent=None, *, bindings=BINDINGS, fallback=RECORDING_HOTKEY_FALLBACK):
        super().__init__(parent)
        self._bindings = tuple(bindings)
        self._fallback = fallback
        self._loop = None
        self._task = None
        self._session = None
        self._responses = {}
        self._pending = {}

    def run(self):
        asyncio.run(self._run())

    async def _run(self):
        bus = None
        try:
            from dbus_next import Message, MessageType, Variant
            from dbus_next.aio import MessageBus
            self._loop = asyncio.get_running_loop()
            self._task = asyncio.current_task()
            if self.isInterruptionRequested():
                return
            bus = await MessageBus().connect()
            self._bus, self._Message, self._Variant = bus, Message, Variant
            self._MessageType = MessageType
            bus.add_message_handler(self._message)
            if not (os.environ.get("FLATPAK_ID") or os.environ.get("SNAP") or Path("/.flatpak-info").exists()):
                # New portal backends require an installed desktop identity for
                # unsandboxed clients. Older portals lack Registry entirely.
                reply = await bus.call(Message(destination="org.freedesktop.portal.Desktop",
                    path="/org/freedesktop/portal/desktop", interface="org.freedesktop.host.portal.Registry",
                    member="Register", signature="sa{sv}", body=[installed_portal_app_id(), {}]))
                if (reply is not None and reply.message_type == MessageType.ERROR
                        and reply.error_name not in ("org.freedesktop.DBus.Error.UnknownMethod", "org.freedesktop.DBus.Error.UnknownInterface")):
                    raise RuntimeError("could not register StillPoint's desktop identity; install its Linux desktop entry")
            for interface in ("org.freedesktop.portal.Request", "org.freedesktop.portal.GlobalShortcuts", "org.freedesktop.portal.Session"):
                reply = await bus.call(Message(destination="org.freedesktop.DBus", path="/org/freedesktop/DBus",
                    interface="org.freedesktop.DBus", member="AddMatch", signature="s",
                    body=[f"type='signal',sender='org.freedesktop.portal.Desktop',interface='{interface}'"]))
                self._check_reply(reply)
            reply = await bus.call(Message(destination="org.freedesktop.DBus", path="/org/freedesktop/DBus",
                interface="org.freedesktop.DBus", member="AddMatch", signature="s",
                body=["type='signal',sender='org.freedesktop.DBus',interface='org.freedesktop.DBus',member='NameOwnerChanged',arg0='org.freedesktop.portal.Desktop'"]))
            self._check_reply(reply)
            token = "stillpoint_" + uuid.uuid4().hex
            result = await self._request("CreateSession", "a{sv}", [{
                "handle_token": Variant("s", token), "session_handle_token": Variant("s", token)}])
            self._session = result["session_handle"].value
            shortcuts = [[action, {"description": Variant("s", description),
                          "preferred_trigger": Variant("s", _portal_trigger(key))}]
                         for action, key, description in self._bindings]
            result = await self._request("BindShortcuts", "oa(sa{sv})sa{sv}",
                [self._session, shortcuts, "", {"handle_token": Variant("s", "bind_" + uuid.uuid4().hex)}])
            bound = result.get("shortcuts")
            entries = bound.value if bound is not None else []
            descriptions = {identifier: props.get("trigger_description") for identifier, props in entries}
            if not all(action in descriptions for action, _, _ in self._bindings):
                raise RuntimeError("the desktop did not grant all requested shortcuts")
            text = " · ".join(f"{descriptions[action].value if descriptions[action] else key}: {description}"
                              for action, key, description in self._bindings)
            self.registered.emit(text)
            await asyncio.Future()
        except asyncio.CancelledError:
            pass
        except Exception as exc:
            detail = "the desktop shortcut prompt timed out" if isinstance(exc, TimeoutError) else str(exc) or type(exc).__name__
            self.registered.emit(f"Global shortcuts unavailable: {detail}. {self._fallback}")
        finally:
            if bus is not None:
                bus.disconnect()  # Portal closes all sessions owned by this connection.
            self._loop = None
            self._task = None

    def _check_reply(self, reply):
        if reply is None or reply.message_type == self._MessageType.ERROR:
            raise RuntimeError(str(reply.body[0]) if reply is not None and reply.body else "portal request failed")

    async def _request(self, member, signature, body):
        reply = await self._bus.call(self._Message(destination="org.freedesktop.portal.Desktop",
            path="/org/freedesktop/portal/desktop", interface="org.freedesktop.portal.GlobalShortcuts",
            member=member, signature=signature, body=body))
        self._check_reply(reply)
        path = reply.body[0]
        if path in self._responses:
            response = self._responses.pop(path)
        else:
            future = asyncio.get_running_loop().create_future()
            self._pending[path] = future
            try:
                response = await asyncio.wait_for(future, timeout=120)
            finally:
                self._pending.pop(path, None)
        code, results = response
        if code:
            raise RuntimeError("global shortcut permission was cancelled or denied")
        return results

    def _message(self, message):
        if message.message_type != self._MessageType.SIGNAL:
            return
        if (message.interface == "org.freedesktop.DBus" and message.member == "NameOwnerChanged"
                and message.body[0] == "org.freedesktop.portal.Desktop" and message.body[1]):
            self.registered.emit(f"Global shortcuts unavailable: the desktop portal restarted. {self._fallback}")
            if self._task is not None:
                self._task.cancel()
        elif message.interface == "org.freedesktop.portal.Request" and message.member == "Response":
            future = self._pending.get(message.path)
            if future is not None and not future.done():
                future.set_result(message.body)
            else:
                self._responses[message.path] = message.body
        elif (message.interface == "org.freedesktop.portal.GlobalShortcuts" and message.member == "Activated"
              and self._session and message.body[0] == self._session):
            token = message.body[3].get("activation_token")
            self.activated.emit(message.body[1], token.value if token is not None else "")
        elif (message.interface == "org.freedesktop.portal.Session" and message.member == "Closed"
              and self._session and message.path == self._session):
            self.registered.emit(f"Global shortcuts were revoked by the desktop. {self._fallback}")
            if self._task is not None:
                self._task.cancel()

    def close(self):
        self.requestInterruption()
        loop, task = self._loop, self._task
        if loop is not None and task is not None:
            try:
                loop.call_soon_threadsafe(task.cancel)
            except RuntimeError:
                pass
        self.wait(3000)
        if not self.isRunning():
            self.deleteLater()


class RecordingStartShortcut(QObject):
    """One persistent start binding per process, routed to its last active vault."""
    def __init__(self, app):
        super().__init__(app)
        self._windows = []
        self._last_window = None
        self._settings = QSettings("StillPoint", "StillPoint")
        self._configured_bindings = None
        self._settings_timer = QTimer(self, interval=2000)
        self._settings_timer.timeout.connect(self._check_settings)
        self.hotkeys = RecordingHotkeys(self, bindings=())
        self.hotkeys.activated.connect(self._activate)
        self.hotkeys.statusChanged.connect(self._status_changed)
        app.aboutToQuit.connect(self.hotkeys.close)
        app.focusChanged.connect(self._focus_changed)

    def register_window(self, window):
        import weakref
        if not any(reference() is window for reference in self._windows):
            self._windows.append(weakref.ref(window))
        self._last_window = weakref.ref(window)
        if not self._settings_timer.isActive():
            self._settings_timer.start()
        self.refresh()

    def refresh(self):
        self._check_settings(force=True)

    def _check_settings(self, *, force=False):
        self._settings.sync()
        bindings = recording_bindings(("start",), self._settings)
        if force or bindings != self._configured_bindings:
            self._configured_bindings = bindings
            self.hotkeys.set_bindings(bindings)
            QTimer.singleShot(0, self.hotkeys, self.hotkeys.start)

    def _live_windows(self):
        import shiboken6
        windows = [reference() for reference in self._windows]
        return [window for window in windows if window is not None and shiboken6.isValid(window)]

    def _focus_changed(self, _old, widget):
        import weakref
        while widget is not None:
            if any(widget is window for window in self._live_windows()):
                self._last_window = weakref.ref(widget)
                return
            widget = widget.parentWidget()

    def _capture_target(self, windows):
        from PySide6.QtWidgets import QApplication

        active = QApplication.activeWindow() if QApplication.applicationState() == Qt.ApplicationActive else None
        while active is not None:
            if active in windows and active.isVisible() and not active.isMinimized():
                return active, False
            active = active.parentWidget()
        last = self._last_window() if self._last_window else None
        return (last if last in windows else windows[-1] if windows else None), True

    def _status_changed(self, status):
        for window in self._live_windows():
            action = getattr(window, "_record_screen_action", None)
            if action is not None:
                action.setToolTip("Record the screen and save it to a file or attach it to the current page\n" + status)
            if "unavailable" in status.lower() and window.isActiveWindow():
                window.statusBar().showMessage(status, 8000)

    def _activate(self, action):
        if action != "start":
            return
        windows = self._live_windows()
        # Start cannot toggle or overwrite an active recording.
        for window in windows:
            panel = getattr(getattr(window, "right_panel", None), "attachments_panel", None)
            for attribute in ("_screen_dialog", "_global_screen_dialog"):
                recording = getattr(panel, attribute, None)
                if recording is not None and recording._state in (
                        "waiting", "shortcuts", "countdown", "starting", "recording", "paused", "retrying", "stopping"):
                    return
        target, global_only = self._capture_target(windows)
        if target is not None:
            target._start_screen_recording_from_hotkey(global_only=global_only)


def register_recording_start_shortcut(window):
    app = QCoreApplication.instance()
    if app is None:
        return
    controller = getattr(app, "_stillpoint_recording_start_shortcut", None)
    if controller is None:
        controller = RecordingStartShortcut(app)
        app._stillpoint_recording_start_shortcut = controller
    controller.register_window(window)
