import importlib.util
import json
from pathlib import Path
import subprocess
from types import SimpleNamespace

import httpx
import pytest

from sp.app import qt_runtime


@pytest.mark.parametrize("platform", ["win32", "darwin", "linux"])
def test_affected_binding_never_enters_root_frame(qtbot, monkeypatch, platform):
    from sp.app.ui.markdown_editor import MarkdownEditor
    editor = MarkdownEditor()
    qtbot.addWidget(editor)
    monkeypatch.setattr(qt_runtime.sys, "platform", platform)
    monkeypatch.setattr(qt_runtime, "_qtgui_version", lambda: "6.12.1")
    monkeypatch.setattr(editor, "document", lambda: pytest.fail("would enter native rootFrame traversal"))
    editor._scroll_margin_retry_pending = True
    editor._apply_scroll_past_end_margin()
    assert not editor._scroll_margin_retry_pending


@pytest.mark.parametrize("platform,version,required", [
    ("win32", (6, 12, 0), True), ("win32", (6, 12, 1), True),
    ("win32", (6, 11, 2), False), ("darwin", (6, 12, 1), True),
    ("darwin", (6, 11, 2), False), ("linux", (6, 12, 1), True),
])
def test_workaround_uses_compiled_binding_version(monkeypatch, platform, version, required):
    monkeypatch.setattr(qt_runtime.sys, "platform", platform)
    monkeypatch.setattr(qt_runtime, "_qtgui_version", lambda: ".".join(map(str, version)))
    assert qt_runtime.needs_text_frame_workaround() is required


def test_runtime_report_identifies_compiled_modules(tmp_path):
    report = tmp_path / "runtime.json"
    qt_runtime.write_runtime_info(report, responsive=True)
    info = json.loads(report.read_text())
    assert info["responsive"]
    assert info["bindings"]["PySide6.QtGui"]["version"] == qt_runtime._qtgui_version()
    assert info["bindings"]["PySide6.QtGui"]["path"] == qt_runtime.QtGui.__file__


def test_unattended_api_error_records_response_instead_of_opening_dialog(tmp_path):
    report = tmp_path / "responsive.json"
    window = SimpleNamespace()
    qt_runtime.install_startup_smoke_error_handlers(window, report)
    request = httpx.Request("POST", "http://127.0.0.1:8765/api/vault/select")
    response = httpx.Response(500, json={"detail": "Failed to initialize vault: database is locked"},
                              request=request)
    error = httpx.HTTPStatusError("Server error", request=request, response=response)
    with pytest.raises(RuntimeError, match="Failed to set vault"):
        window._alert_api_error(error, "Failed to set vault")
    info = json.loads(report.read_text())
    assert not info["responsive"]
    assert info["error"]["status"] == 500
    assert "database is locked" in info["error"]["body"]
    assert info["error"]["url"].endswith("/api/vault/select")


def smoke_module():
    path = Path(__file__).resolve().parents[1] / "packaging/desktop_startup_smoke.py"
    spec = importlib.util.spec_from_file_location("desktop_startup_smoke", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize("actual_version", ["6.11.2", "6.12.1"])
def test_bundle_check_requires_matching_runtime_and_responsive_page(monkeypatch, actual_version):
    smoke = smoke_module()
    def launch(arguments, **kwargs):
        target = Path(arguments[-1])
        if "--runtime-info" in arguments:
            info = dict(pyside=actual_version, shiboken=actual_version, qt=actual_version,
                        bindings={"PySide6.QtGui": dict(version=actual_version)})
        else:
            assert "--vault" in arguments
            assert kwargs["timeout"] == 60
            info = dict(responsive=True, page="/Fresh Vault/Fresh Vault.md")
        target.write_text(json.dumps(info))
        return subprocess.CompletedProcess(arguments, 0)
    monkeypatch.setattr(smoke.subprocess, "run", launch)
    if actual_version == "6.12.1":
        with pytest.raises(RuntimeError, match="Frozen Qt runtime differs"):
            smoke.run_check(Path("stillpoint.exe"), "6.11.2")
    else:
        smoke.run_check(Path("stillpoint.exe"), "6.11.2")


def test_failed_process_emits_report_and_startup_log(monkeypatch, capsys):
    smoke = smoke_module()
    def launch(arguments, **kwargs):
        target = Path(arguments[-1])
        if "--runtime-info" in arguments:
            target.write_text(json.dumps(dict(pyside="6.11.2", shiboken="6.11.2", qt="6.11.2", bindings={})))
            return subprocess.CompletedProcess(arguments, 0)
        target.write_text(json.dumps(dict(responsive=False, error="API selection failed")))
        (target.parent / "startup.log").write_text("Detailed API exception")
        raise subprocess.CalledProcessError(1, arguments)
    monkeypatch.setattr(smoke.subprocess, "run", launch)
    with pytest.raises(subprocess.CalledProcessError):
        smoke.run_check(Path("stillpoint.exe"), "6.11.2")
    output = capsys.readouterr().out
    assert "API selection failed" in output
    assert "Detailed API exception" in output
