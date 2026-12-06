========================================
  StillPoint - Linux Installation
========================================

Thank you for downloading StillPoint!

INSTALLATION OPTIONS
--------------------

Debian/Ubuntu: use the .deb download for package-managed installation:
  sudo apt install ./stillpoint_VERSION_amd64.deb
Replace VERSION with the version in the downloaded filename.
Requires x86-64 Ubuntu 24.04 or a compatible newer system (glibc 2.39+).
Upgrade by installing a newer .deb; uninstall with sudo apt remove stillpoint.

For the ZIP download:

Option 1: System-wide ZIP Install
  Installs to /opt/stillpoint with desktop launcher

  sudo ./install-linux.sh

  This will:
  ✓ Install StillPoint to /opt/stillpoint
  ✓ Create StillPoint and Folder Navigator launchers in your applications menu
  ✓ Add 'stillpoint' command to your PATH
  ✓ Install the desktop icon

Do not run this ZIP installer over a package-managed .deb installation.

Option 2: Run Without Installing
  You can run StillPoint directly from this folder:

  ./stillpoint

  Note: No desktop launcher or menu entry will be created

Option 3: Run API Server Only
  Starts the FastAPI server without the desktop UI:

  ./run-server.sh

  Environment variables:
    SERVER_ADMIN_PASSWORD   (required unless STILLPOINT_SERVER_INSECURE=1)
    STILLPOINT_VAULTS_ROOT  (optional, default: ./vaults)
    STILLPOINT_SERVER_HOST  (optional, default: 0.0.0.0)
    STILLPOINT_SERVER_PORT  (optional, default: 8000)
    STILLPOINT_SERVER_INSECURE=1  (optional, NOT RECOMMENDED)

AFTER INSTALLATION
------------------

Launch from:
  - Applications menu → Accessories → StillPoint
  - Applications menu → StillPoint Folder Navigator
  - Terminal: stillpoint
  - Or search for "StillPoint" in your app launcher

QUICK CAPTURE SHORTCUT (Linux)
------------------------------

While StillPoint is running, press Ctrl+Alt+Space from any application.
Change or clear the binding in StillPoint Preferences. On Wayland, approve
the shortcut in the desktop portal if prompted.

Quick Capture via stdin:
  echo "Idea..." | stillpoint --quick-capture

Quick Capture with a specific vault/page:
  stillpoint --quick-capture --vault /path/to/vault --page :Projects:Ideas --text "Idea..."

UNINSTALL
---------

For a .deb installation:
  sudo apt remove stillpoint

Only for an installation made with the ZIP installer:
  sudo rm -rf /opt/stillpoint
  sudo rm /usr/local/bin/stillpoint
  sudo rm /usr/share/applications/stillpoint.desktop
  sudo rm /usr/share/applications/app.stillpoint.StillPoint.desktop
  sudo rm /usr/share/icons/stillpoint.png

TROUBLESHOOTING
---------------

If the icon doesn't appear:
  - Make sure icons/linux-png/stillpoint-512x512.png exists in _internal/sp/assets/
  - Run: sudo update-desktop-database

If you see "Permission denied":
  - Make sure to run install-linux.sh with sudo
  - Or run directly: chmod +x ./stillpoint && ./stillpoint

For more help, visit:
https://github.com/grnwood/StillPoint

========================================
