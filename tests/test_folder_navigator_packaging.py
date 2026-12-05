from __future__ import annotations

from pathlib import Path
import importlib.util
import os
import shutil
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[1]


def test_folder_navigator_icon_set_has_all_platform_formats() -> None:
    icons = ROOT / "sp" / "assets" / "icons"
    assert (icons / "FolderNavigator.ico").stat().st_size > 0
    assert (icons / "FolderNavigator.icns").stat().st_size > 0
    for size in (16, 24, 32, 48, 64, 128, 256, 512, 1024):
        assert (icons / "linux-png" / f"folder-navigator-{size}x{size}.png").stat().st_size > 0


def test_pyinstaller_specs_bundle_the_icon_assets() -> None:
    for spec_name in ("sp.spec", "sp-macos.spec"):
        spec = (ROOT / "packaging" / spec_name).read_text()
        assert "for subdir in ['assets', 'slipstream', 'rag', 'ai']" in spec


def test_desktop_bundles_require_pinned_ripgrep() -> None:
    for spec_name in ("sp.spec", "sp-macos.spec"):
        spec = (ROOT / "packaging" / spec_name).read_text()
        assert "packaging', 'vendor', 'ripgrep'" in spec
        assert "Missing pinned ripgrep binary" in spec

    for workflow_name in ("windows-build.yml", "linux-build.yml", "macos-build.yml"):
        workflow = (ROOT / ".github" / "workflows" / workflow_name).read_text()
        if workflow_name == "macos-build.yml":
            assert "bash packaging/macos/build-macos.sh --dmg-only" in workflow
            builder = (ROOT / "packaging/macos/build-macos.sh").read_text()
            assert '"$VENV_PYTHON" ../../packaging/fetch_ripgrep.py' in builder
        else:
            assert "python packaging/fetch_ripgrep.py" in workflow


def test_ripgrep_fetch_manifest_covers_release_platforms() -> None:
    path = ROOT / "packaging" / "fetch_ripgrep.py"
    spec = importlib.util.spec_from_file_location("fetch_ripgrep", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    try:
        spec.loader.exec_module(module)
    finally:
        sys.modules.pop(spec.name, None)

    assert module.RIPGREP_VERSION == "15.2.0"
    for platform_name in ("win32", "linux", "darwin"):
        for machine in ("x86_64", "aarch64"):
            artifact = module.artifact_for(platform_name, machine)
            assert artifact.filename.startswith(("ripgrep-15.2.0", "ripgrep_15.2.0"))
            assert len(artifact.sha256) == 64


def test_linux_installer_registers_folder_navigator_identity() -> None:
    script = (ROOT / "packaging" / "linux-desktop" / "install-linux.sh").read_text(encoding="utf-8")
    assert "stillpoint-folder-navigator.desktop" in script
    assert "folder-navigator-512x512.png" in script
    assert "--folder-navigator" in script
    assert "StartupWMClass=stillpoint-folder-navigator" in script


def test_linux_installer_registers_diagram_editor_identities() -> None:
    script = (ROOT / "packaging" / "linux-desktop" / "install-linux.sh").read_text(encoding="utf-8")
    assert "for editor in plantuml mermaid excalidraw" in script
    assert "stillpoint-$editor.desktop" in script
    assert "$editor-512x512.png" in script
    assert "StartupWMClass=stillpoint-$editor" in script


def test_macos_bundle_includes_companion_launcher_and_icon() -> None:
    script = (ROOT / "packaging" / "macos" / "build-macos.sh").read_text()
    launcher_script = (
        ROOT / "packaging" / "macos" / "build-folder-navigator-app.sh"
    ).read_text()
    workflow = (ROOT / ".github" / "workflows" / "macos-build.yml").read_text()

    assert 'FOLDER_NAV_APP="$OUTPUT_DIR/StillPoint Folder Navigator.app"' in script
    assert 'build-folder-navigator-app.sh "$OUTPUT_DIR"' in script
    assert "../../dist/StillPoint Folder Navigator.app" not in script
    assert "FolderNavigator.icns" in launcher_script
    assert "app.stillpoint.foldernavigator" in launcher_script
    assert 'exec "$STILLPOINT_EXECUTABLE" --folder-navigator "$@"' in launcher_script
    assert "bash packaging/macos/build-macos.sh --dmg-only" in workflow
    assert 'cp -R "$FOLDER_NAV_APP" "$DMG_STAGE/"' in script
    assert "path: packaging/macos/dist/StillPoint-macOS-AppleSilicon.dmg" in workflow
    assert "upload-release-asset.sh packaging/macos/dist/StillPoint-macOS-AppleSilicon.dmg" in workflow


def test_macos_companion_builder_creates_app_in_requested_output(tmp_path: Path) -> None:
    script = ROOT / "packaging" / "macos" / "build-folder-navigator-app.sh"
    subprocess.run(
        [str(script), str(tmp_path), "1.2.3"],
        check=True,
        env={**os.environ, "PLUTIL_BIN": shutil.which("true")},
    )

    app = tmp_path / "StillPoint Folder Navigator.app"
    executable = app / "Contents" / "MacOS" / "stillpoint-folder-navigator"
    plist = app / "Contents" / "Info.plist"
    assert executable.stat().st_mode & 0o111
    assert "--folder-navigator" in executable.read_text()
    assert "<string>1.2.3</string>" in plist.read_text()
    assert (app / "Contents" / "Resources" / "FolderNavigator.icns").is_file()


def test_macos_build_bundles_main_app_and_folder_navigator_only() -> None:
    script = (ROOT / "packaging" / "macos" / "build-macos.sh").read_text()
    workflow = (ROOT / ".github" / "workflows" / "macos-build.yml").read_text()
    for build in (script, workflow):
        assert "StillPoint.app" in build
        assert "StillPoint Folder Navigator.app" in build
        assert "stillpoint-capture" not in build
        assert "StillPoint Quick Capture.app" not in build
