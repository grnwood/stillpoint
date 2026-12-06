"""Package the existing Linux PyInstaller bundle; no Python install is needed by users."""
from __future__ import annotations

import argparse
import hashlib
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import tempfile


ROOT = Path(__file__).resolve().parents[2]
# Ubuntu 24.04 is the build baseline. Include Qt's dynamically loaded platform
# and WebEngine dependencies, which a scan of the main executable alone misses.
DEPENDENCIES = (
    "libc6 (>= 2.39)", "libgcc-s1", "libstdc++6 (>= 13.1)",
    "libglib2.0-0t64", "libfontconfig1", "libfreetype6", "libexpat1", "zlib1g",
    "libdbus-1-3", "libegl1", "libgl1", "libopengl0", "libgbm1", "libdrm2",
    "libnss3", "libnspr4", "libasound2t64", "libpulse0", "libcups2t64",
    "libx11-6", "libx11-xcb1", "libxext6", "libxrender1", "libxi6",
    "libxfixes3", "libxcomposite1", "libxdamage1", "libxrandr2", "libxtst6", "libsm6", "libice6",
    "libxcb1", "libxcb-cursor0", "libxcb-icccm4", "libxcb-image0",
    "libxcb-keysyms1", "libxcb-randr0", "libxcb-render-util0", "libxcb-render0",
    "libxcb-shape0", "libxcb-shm0", "libxcb-sync1", "libxcb-xfixes0", "libxcb-xkb1",
    "libxcb-glx0", "libxcb-xinerama0",
    "libxkbcommon0", "libxkbcommon-x11-0",
    "libwayland-client0", "libwayland-cursor0", "libwayland-egl1",
)
EDITORS = {
    "plantuml": "PlantUML", "mermaid": "Mermaid", "excalidraw": "Excalidraw",
    "link_navigator": "Link Navigator", "tasks": "Tasks", "calendar": "Calendar", "ai": "AI Chat",
}


def release_version(value=None):
    if value is None:
        source = (ROOT / "sp/__init__.py").read_text(encoding="utf-8")
        match = re.search(r"^VERSION\s*=\s*['\"]([^'\"]+)['\"]", source, re.M)
        if not match:
            raise ValueError("VERSION is missing from sp/__init__.py")
        value = match.group(1)
    if not re.fullmatch(r"v?\d+\.\d+\.\d+[a-z]?", value):
        raise ValueError(f"Invalid release version: {value!r}")
    return value.removeprefix("v")


def validate_bundle(bundle):
    executable = bundle / "stillpoint"
    with executable.open("rb") as stream:
        header = stream.read(20)
    if (header[:6] != b"\x7fELF\x02\x01" or len(header) < 20
            or struct.unpack_from("<H", header, 18)[0] != 62):
        raise ValueError("The .deb requires a Linux x86-64 executable, not a macOS/Windows/ARM bundle")
    for name in ("stillpoint", "_internal/rg", "run-server.sh", "_launch.sh"):
        if not os.access(bundle / name, os.X_OK):
            raise ValueError(f"Missing executable in bundle: {name}")
    for path in bundle.rglob("*"):
        if path.is_symlink() and not path.resolve().is_relative_to(bundle):
            raise ValueError(f"Bundle symlink escapes the application: {path}")
    for name in ("LICENSE", "NOTICE"):
        if not (bundle / "_internal" / name).is_file():
            raise ValueError(f"Missing bundled license file: {name}")


def desktop_entry(name, icon, wm_class, *, arguments="", hidden=False):
    return (
        "[Desktop Entry]\nType=Application\n"
        f"Name={name}\nExec=/opt/stillpoint/stillpoint{arguments}\nIcon={icon}\n"
        "Terminal=false\nCategories=Office;Utility;\nStartupNotify=true\n"
        f"StartupWMClass={wm_class}\n" + ("NoDisplay=true\n" if hidden else "")
    )


def cache_script(actions):
    return f"""#!/bin/sh
set -e
case "$1" in
    {actions})
        if command -v update-desktop-database >/dev/null 2>&1; then
            update-desktop-database -q /usr/share/applications || true
        fi
        if command -v gtk-update-icon-cache >/dev/null 2>&1; then
            gtk-update-icon-cache -q -t /usr/share/icons/hicolor || true
        fi
        ;;
esac
exit 0
"""


def stage_package(bundle: Path, stage: Path, version: str):
    bundle = bundle.resolve()
    version = release_version(version)
    validate_bundle(bundle)
    if stage.exists():
        raise ValueError(f"Package staging directory already exists: {stage}")
    app = stage / "opt/stillpoint"
    shutil.copytree(bundle, app, symlinks=True)
    command = stage / "usr/bin/stillpoint"
    command.parent.mkdir(parents=True)
    command.symlink_to("/opt/stillpoint/stillpoint")
    applications = stage / "usr/share/applications"
    applications.mkdir(parents=True)
    entries = {
        "stillpoint": desktop_entry("StillPoint", "stillpoint", "stillpoint"),
        "app.stillpoint.StillPoint": desktop_entry("StillPoint", "stillpoint", "stillpoint", hidden=True),
        "stillpoint-folder-navigator": desktop_entry(
            "StillPoint Folder Navigator", "stillpoint-folder-navigator", "stillpoint-folder-navigator",
            arguments=" --folder-navigator",
        ),
    }
    for editor, title in EDITORS.items():
        entries[f"stillpoint-{editor}"] = desktop_entry(
            f"StillPoint {title}", f"stillpoint-{editor}", f"stillpoint-{editor}", hidden=True,
        )
    for name, contents in entries.items():
        (applications / f"{name}.desktop").write_text(contents, encoding="utf-8")

    source_icons = app / "_internal/sp/assets/icons/linux-png"
    for source_name in ("stillpoint", "folder-navigator", *EDITORS):
        if not (source_icons / f"{source_name}-512x512.png").is_file():
            raise ValueError(f"Missing application icon: {source_name}")
        target_name = "stillpoint" if source_name == "stillpoint" else f"stillpoint-{source_name}"
        for size in (16, 24, 32, 48, 64, 128, 256, 512, 1024):
            source = source_icons / f"{source_name}-{size}x{size}.png"
            if source.is_file():
                target = stage / f"usr/share/icons/hicolor/{size}x{size}/apps/{target_name}.png"
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source, target)
    docs = stage / "usr/share/doc/stillpoint"
    docs.mkdir(parents=True)
    shutil.copy2(app / "_internal/LICENSE", docs / "copyright")
    shutil.copy2(app / "_internal/NOTICE", docs / "NOTICE")

    payload = sorted(path for path in stage.rglob("*") if path.is_file() and not path.is_symlink())
    size = (sum(path.stat().st_size for path in payload) + 1023) // 1024
    metadata = stage / "DEBIAN"
    metadata.mkdir()
    (metadata / "control").write_text(
        f"Package: stillpoint\nVersion: {version}\nArchitecture: amd64\n"
        "Section: editors\nPriority: optional\n"
        "Maintainer: StillPoint contributors <grnwood@users.noreply.github.com>\n"
        "Homepage: https://github.com/grnwood/stillpoint\n"
        f"Installed-Size: {size}\nDepends: {', '.join(DEPENDENCIES)}\n"
        "Recommends: xdg-desktop-portal, xdg-utils\n"
        "Suggests: default-jre-headless, graphviz, tesseract-ocr\n"
        "Description: Local-first notes, tasks, and knowledge management\n"
        " Includes the desktop application, Folder Navigator, and bundled Python/Qt runtime.\n",
        encoding="utf-8",
    )
    (metadata / "postinst").write_text(cache_script("configure"), encoding="utf-8")
    (metadata / "postrm").write_text(cache_script("remove|purge"), encoding="utf-8")
    with (metadata / "md5sums").open("w", encoding="utf-8") as checksums:
        for path in payload:
            with path.open("rb") as stream:
                digest = hashlib.file_digest(stream, "md5").hexdigest()
            checksums.write(f"{digest}  {path.relative_to(stage).as_posix()}\n")
    for path in (stage, *stage.rglob("*")):
        if not path.is_symlink():
            executable = path.is_dir() or path.name in ("postinst", "postrm") or bool(path.stat().st_mode & 0o111)
            path.chmod(0o755 if executable else 0o644)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bundle", type=Path, default=ROOT / "dist/stillpoint")
    parser.add_argument("--output-dir", type=Path, default=ROOT / "dist")
    parser.add_argument("--version", default=os.environ.get("STILLPOINT_VERSION"))
    parser.add_argument("--stage-only", type=Path, help="Prepare a package tree without running dpkg-deb")
    parser.add_argument("--print-runtime-packages", action="store_true")
    args = parser.parse_args()
    if args.print_runtime_packages:
        print(" ".join(dependency.split()[0] for dependency in DEPENDENCIES))
        return
    version = release_version(args.version)
    if args.stage_only:
        stage_package(args.bundle, args.stage_only, version)
        print(args.stage_only)
        return
    if shutil.which("dpkg-deb") is None:
        parser.error("dpkg-deb is required; build the .deb on Debian/Ubuntu or use --stage-only")
    args.output_dir.mkdir(parents=True, exist_ok=True)
    output = args.output_dir.resolve() / f"stillpoint_{version}_amd64.deb"
    with tempfile.TemporaryDirectory(prefix="stillpoint-deb-") as work:
        stage = Path(work) / "package"
        stage_package(args.bundle, stage, version)
        subprocess.run(["dpkg-deb", "--build", "--root-owner-group", str(stage), str(output)], check=True)
    print(output)


if __name__ == "__main__":
    main()
