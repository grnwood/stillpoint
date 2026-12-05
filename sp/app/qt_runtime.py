"""Identify the loaded Qt bindings, independently of the application version."""
import json
import os
from pathlib import Path
import sys
from functools import lru_cache

import PySide6
import shiboken6
from PySide6 import QtCore, QtGui, QtWidgets


def _native_file_version(path):
    if sys.platform != "win32":
        return None
    import ctypes
    version = ctypes.WinDLL("version", use_last_error=True)
    version.GetFileVersionInfoSizeW.argtypes = [ctypes.c_wchar_p, ctypes.POINTER(ctypes.c_uint)]
    version.GetFileVersionInfoSizeW.restype = ctypes.c_uint
    version.GetFileVersionInfoW.argtypes = [ctypes.c_wchar_p, ctypes.c_uint, ctypes.c_uint, ctypes.c_void_p]
    version.GetFileVersionInfoW.restype = ctypes.c_bool
    version.VerQueryValueW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p,
                                     ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(ctypes.c_uint)]
    version.VerQueryValueW.restype = ctypes.c_bool
    size = version.GetFileVersionInfoSizeW(str(path), None)
    if not size:
        return None
    buffer = ctypes.create_string_buffer(size)
    pointer, length = ctypes.c_void_p(), ctypes.c_uint()
    if (not version.GetFileVersionInfoW(str(path), 0, size, buffer)
            or not version.VerQueryValueW(buffer, "\\", ctypes.byref(pointer), ctypes.byref(length))
            or length.value < 52):
        return None
    fields = ctypes.cast(pointer, ctypes.POINTER(ctypes.c_uint32 * 13)).contents
    return f"{fields[2] >> 16}.{fields[2] & 65535}.{fields[3] >> 16}"


@lru_cache(maxsize=1)
def _qtgui_version():
    # QtGui.pyd has no VERSIONINFO resource; the adjacent Qt6Gui DLL does.
    return (_native_file_version(Path(QtGui.__file__).with_name("Qt6Gui.dll"))
            or QtCore.qVersion())


def needs_text_frame_workaround():
    # 6.12 return-value parenting can loop inside QTextDocument.rootFrame().
    # Use the native QtGui version, since package metadata alone cannot
    # identify a replaced/mixed native binding in an installed bundle.
    # Confirmed on Windows and macOS; this binding code is shared by platforms.
    return _qtgui_version().startswith("6.12.")


def runtime_info():
    from sp import VERSION
    info = dict(application_version=VERSION, executable=sys.executable,
                python=sys.version, pyside=PySide6.__version__,
                shiboken=shiboken6.__version__, qt=QtCore.qVersion(),
                bindings={module.__name__: dict(version=_native_file_version(module.__file__)
                                                or QtCore.__version__, path=module.__file__)
                          for module in (QtCore, QtGui, QtWidgets)},
                text_frame_workaround=needs_text_frame_workaround())
    if sys.platform == "win32":
        import ctypes
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.GetModuleHandleW.argtypes = [ctypes.c_wchar_p]
        kernel.GetModuleHandleW.restype = ctypes.c_void_p
        kernel.GetModuleFileNameW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_uint]
        kernel.GetModuleFileNameW.restype = ctypes.c_uint
        info["loaded_dlls"] = {}
        for name in ("Qt6Core.dll", "Qt6Gui.dll", "Qt6Widgets.dll", "shiboken6.abi3.dll"):
            handle = kernel.GetModuleHandleW(name)
            buffer = ctypes.create_unicode_buffer(32768)
            if handle and kernel.GetModuleFileNameW(handle, buffer, len(buffer)):
                info["loaded_dlls"][name] = buffer.value
    return info


def write_runtime_info(path, **extra):
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    info = {**runtime_info(), **extra}
    temporary = target.with_name(target.name + f".{os.getpid()}.tmp")
    temporary.write_text(json.dumps(info, indent=2), encoding="utf-8")
    temporary.replace(target)


def install_startup_smoke_error_handlers(window, report_path):
    """Report unattended startup errors instead of waiting inside a modal dialog."""
    def fail(message, exc=None):
        response = getattr(exc, "response", None)
        detail = dict(message=message, exception=str(exc) if exc is not None else None)
        if response is not None:
            detail.update(status=response.status_code, body=response.text,
                          url=str(response.request.url))
        write_runtime_info(report_path, responsive=False, error=detail)
        raise RuntimeError(f"Startup smoke check failed: {detail}") from exc

    window._alert = lambda message: fail(message)
    window._alert_api_error = lambda exc, fallback: fail(fallback, exc)
    window._alert_issue_report = lambda message, exception, stacktrace: fail(
        f"{message}\n{exception}\n{stacktrace}")
