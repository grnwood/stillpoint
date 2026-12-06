from __future__ import annotations

import hashlib
import importlib.util
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile

import pytest


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "packaging/linux-desktop/build-deb.py"
spec = importlib.util.spec_from_file_location("stillpoint_deb", SCRIPT)
deb = importlib.util.module_from_spec(spec)
spec.loader.exec_module(deb)


@pytest.fixture
def bundle(tmp_path):
    root = tmp_path / "bundle with spaces"
    root.mkdir()
    header = bytearray(64)
    header[:6] = b"\x7fELF\x02\x01"
    header[18:20] = (62).to_bytes(2, "little")
    executable = root / "stillpoint"
    executable.write_bytes(header)
    executable.chmod(0o755)
    internal = root / "_internal"
    internal.mkdir()
    shutil.copy2(executable, internal / "rg")
    for name in ("run-server.sh", "_launch.sh"):
        (root / name).write_text("#!/bin/sh\nexit 0\n")
        (root / name).chmod(0o755)
    for name in ("LICENSE", "NOTICE"):
        shutil.copy2(ROOT / name, internal / name)
    icons = internal / "sp/assets/icons/linux-png"
    icons.mkdir(parents=True)
    for name in ("stillpoint", "folder-navigator", *deb.EDITORS):
        shutil.copy2(ROOT / f"sp/assets/icons/linux-png/{name}-512x512.png", icons)
    (internal / "linked-rg").symlink_to("rg")
    (root / ".hidden-resource").write_text("keep me\n")
    return root


def test_deb_payload_has_launchers_licenses_permissions_and_integrity(bundle, tmp_path):
    stage = tmp_path / "package"
    deb.stage_package(bundle, stage, "v1.8.0b")
    control = (stage / "DEBIAN/control").read_text()
    assert "Version: 1.8.0b\n" in control
    assert "Architecture: amd64\n" in control
    assert "libc6 (>= 2.39)" in control
    assert "libxcb-cursor0" in control
    assert (stage / "usr/bin/stillpoint").readlink() == Path("/opt/stillpoint/stillpoint")
    assert (stage / "opt/stillpoint/.hidden-resource").read_text() == "keep me\n"
    assert (stage / "opt/stillpoint/_internal/linked-rg").readlink() == Path("rg")
    assert not (stage / "usr/local").exists()
    applications = stage / "usr/share/applications"
    assert "NoDisplay=true" in (applications / "app.stillpoint.StillPoint.desktop").read_text()
    assert " --folder-navigator\n" in (applications / "stillpoint-folder-navigator.desktop").read_text()
    for entry in applications.glob("*.desktop"):
        data = dict(line.split("=", 1) for line in entry.read_text().splitlines() if "=" in line)
        assert (stage / f"usr/share/icons/hicolor/512x512/apps/{data['Icon']}.png").is_file()
        assert entry.stat().st_mode & 0o777 == 0o644
        assert data["Categories"] == "Office;"
    assert (stage / "usr/share/doc/stillpoint/copyright").read_bytes() == (ROOT / "LICENSE").read_bytes()
    for name in ("postinst", "postrm"):
        script = stage / "DEBIAN" / name
        assert script.stat().st_mode & 0o777 == 0o755
        subprocess.run(["sh", "-n", str(script)], check=True)
    assert (stage / "opt/stillpoint/stillpoint").stat().st_mode & 0o777 == 0o755
    for line in (stage / "DEBIAN/md5sums").read_text().splitlines():
        digest, name = line.split("  ", 1)
        assert hashlib.md5((stage / name).read_bytes()).hexdigest() == digest
    validator = shutil.which("desktop-file-validate")
    if validator:
        result = subprocess.run([validator, *map(str, applications.glob("*.desktop"))], check=True, capture_output=True, text=True)
        assert not result.stdout and not result.stderr


@pytest.mark.parametrize("version", ["v1.8.0\nDepends: unsafe", "../1.8.0", "latest", "1.8"])
def test_invalid_version_is_rejected(version):
    with pytest.raises(ValueError, match="Invalid release version"):
        deb.release_version(version)


def test_non_linux_and_escaping_bundles_are_rejected(bundle, tmp_path):
    executable = bundle / "stillpoint"
    linux_header = executable.read_bytes()
    executable.write_bytes(b"not a Linux executable")
    with pytest.raises(ValueError, match="Linux x86-64"):
        deb.stage_package(bundle, tmp_path / "bad", "1.8.0")
    assert not (tmp_path / "bad").exists()
    executable.write_bytes(linux_header)
    (bundle / "_internal/outside").symlink_to("/etc/passwd")
    with pytest.raises(ValueError, match="symlink escapes"):
        deb.stage_package(bundle, tmp_path / "bad", "1.8.0")
    assert not (tmp_path / "bad").exists()


@pytest.mark.skipif(shutil.which("dpkg-deb") is None, reason="Requires Debian packaging tools; runs in Linux CI")
def test_real_deb_archive_ownership_version_and_manifest(bundle, tmp_path):
    output = tmp_path / "output"
    subprocess.run([sys.executable, str(SCRIPT), "--bundle", str(bundle),
                    "--output-dir", str(output), "--version", "v1.8.0"], check=True)
    package = output / "stillpoint_1.8.0_amd64.deb"
    metadata = subprocess.check_output(["dpkg-deb", "--field", str(package)], text=True)
    assert "Version: 1.8.0\n" in metadata
    assert "Architecture: amd64\n" in metadata
    tar = tmp_path / "payload.tar"
    with tar.open("wb") as stream:
        subprocess.run(["dpkg-deb", "--fsys-tarfile", str(package)], stdout=stream, check=True)
    with tarfile.open(tar) as archive:
        members = archive.getmembers()
        assert all(member.uid == member.gid == 0 for member in members)
        assert all(not (member.mode & 0o022) for member in members if not member.issym())
        assert any(member.name.lstrip("./") == "opt/stillpoint/stillpoint" for member in members)
        assert not any(member.name.startswith("./DEBIAN") for member in members)


def test_linux_workflow_builds_and_publishes_deb_and_existing_zip():
    workflow = (ROOT / ".github/workflows/linux-build.yml").read_text()
    assert "runs-on: ubuntu-24.04" in workflow
    assert "build-deb.py" in workflow
    assert "smoke-deb.sh" in workflow
    assert "packaging/desktop_startup_smoke.py" in workflow
    assert 'bash packaging/upload-release-asset.sh "$DEB_PACKAGE"' in workflow
    assert "upload-release-asset.sh StillPoint-linux-x86_64.zip" in workflow


def test_integrity_check_prints_the_mismatch_instead_of_hiding_it(tmp_path):
    script = (ROOT / "packaging/linux-desktop/smoke-deb.sh").read_text()
    start = script.index("verify_package() {")
    end = script.index("\n}", start) + 2
    command = tmp_path / "dpkg"
    command.write_text('#!/bin/sh\nprintf "missing /usr/share/doc/stillpoint/NOTICE\\n"\n')
    command.chmod(0o755)
    import os
    result = subprocess.run(["bash", "-c", script[start:end] + "\nverify_package"],
                            env={**os.environ, "PATH": str(tmp_path) + os.pathsep + os.environ["PATH"]},
                            capture_output=True, text=True)
    assert result.returncode == 1
    assert "Installed package verification failed" in result.stderr
    assert "/usr/share/doc/stillpoint/NOTICE" in result.stderr
