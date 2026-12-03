"""Activate the application when presenting a user-requested window."""
import sys

from PySide6.QtGui import QGuiApplication


def activate_application():
    """Bring macOS's application forward as well as its individual Qt window."""
    if sys.platform != "darwin" or QGuiApplication.platformName() != "cocoa":
        return
    try:
        import ctypes
        objc = ctypes.CDLL("/usr/lib/libobjc.A.dylib")
        objc.objc_getClass.argtypes = [ctypes.c_char_p]
        objc.objc_getClass.restype = ctypes.c_void_p
        objc.sel_registerName.argtypes = [ctypes.c_char_p]
        objc.sel_registerName.restype = ctypes.c_void_p
        address = ctypes.cast(objc.objc_msgSend, ctypes.c_void_p).value
        send_id = ctypes.CFUNCTYPE(ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p)(address)
        application = send_id(objc.objc_getClass(b"NSApplication"), objc.sel_registerName(b"sharedApplication"))
        send_bool = ctypes.CFUNCTYPE(None, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_bool)(address)
        send_bool(application, objc.sel_registerName(b"activateIgnoringOtherApps:"), True)
    except (OSError, AttributeError, TypeError):
        pass  # Retain Qt activation when the native runtime is unavailable.
