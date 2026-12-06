# Linux installation

## Debian installer

The GitHub desktop workflow publishes `stillpoint_VERSION_amd64.deb` alongside `StillPoint-linux-x86_64.zip`. The package targets x86-64 Ubuntu 24.04 and compatible newer Debian-based systems. The bundled binaries require glibc 2.39 or newer.

Tagged GitHub Releases offer the `.deb` directly. Downloads from an Actions run's Artifacts section are wrapped in a ZIP by GitHub; extract that ZIP to get the `.deb` installer.

Download the package and install it with its actual filename, for example:

```bash
sudo apt install ./stillpoint_1.8.0b_amd64.deb
```

APT installs the required system libraries. Python, Qt, and ripgrep are bundled. StillPoint and Folder Navigator appear in the application menu, and `stillpoint` is available in the terminal. Global Shortcuts and ScreenCast on Wayland still depend on the portal backend supplied by your desktop environment. Java/Graphviz for PlantUML and Tesseract for OCR are optional system tools.

Install a newer downloaded `.deb` the same way to upgrade. The package does not add an APT repository. To remove it:

```bash
sudo apt remove stillpoint
```

The package owns `/opt/stillpoint`, `/usr/bin/stillpoint`, desktop identities, and application icons. Its maintainer scripts only refresh desktop/icon caches. Vaults and personal settings are not part of the package and are left in place.

## ZIP and source installations

The ZIP remains available for other distributions. It has the same binary compatibility baseline; build from source for older systems. Run `./stillpoint` from the extracted directory, or run `sudo ./install-linux.sh` for the existing system-wide installer. The ZIP installer uses `/opt/stillpoint` and `/usr/local/bin/stillpoint` and requires root. Do not run it on top of a package-managed installation; use one installation method.

## Building the Debian package

Build the desktop with `packaging/sp.spec` on Ubuntu 24.04, then run:

```bash
python packaging/linux-desktop/build-deb.py
```

The builder accepts `--bundle`, `--version`, and `--output-dir`. The default version comes from `STILLPOINT_VERSION` or `sp/__init__.py`. It rejects non-Linux or non-x86-64 executables. `dpkg-deb` is required to produce the archive; `--stage-only DIRECTORY` prepares the same package tree without Debian tools.

The GitHub workflow validates the package archive and launches a fresh vault from the installed package in a clean Ubuntu container. It also checks reinstallation, package integrity, desktop files, removal, and preservation of a user vault before publishing the `.deb` and ZIP.
