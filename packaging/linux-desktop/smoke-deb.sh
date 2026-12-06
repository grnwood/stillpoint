#!/usr/bin/env bash
# Run inside a disposable, clean Ubuntu container. Never run on a user's machine.
set -euo pipefail
package=${1:?Path to the .deb is required}
source_root=${2:?Path to the source checkout is required}
test -f /.dockerenv
export DEBIAN_FRONTEND=noninteractive
apt-get update
apt-get install -y --no-install-recommends python3 xvfb xauth desktop-file-utils
apt-get install -y --no-install-recommends "$package"
test -x /usr/bin/stillpoint
test -x /opt/stillpoint/_internal/rg
test "$(readlink /usr/bin/stillpoint)" = /opt/stillpoint/stillpoint
desktop-file-validate /usr/share/applications/stillpoint*.desktop /usr/share/applications/app.stillpoint.StillPoint.desktop
test -z "$(dpkg --verify stillpoint)"
xvfb-run -a env QT_QPA_PLATFORM=xcb python3 "$source_root/packaging/desktop_startup_smoke.py" /usr/bin/stillpoint

# Reinstall exercises replacement and maintainer scripts without copying files
# outside dpkg. Preserve a user-owned vault/config through reinstall and removal.
vault=$(mktemp -d /tmp/stillpoint-user-vault.XXXXXX)
printf 'Keep my notes\n' > "$vault/Notes.md"
apt-get install -y --reinstall --no-install-recommends "$package"
test -z "$(dpkg --verify stillpoint)"
apt-get purge -y stillpoint
test ! -e /usr/bin/stillpoint
test ! -e /opt/stillpoint/stillpoint
test ! -e /usr/share/applications/stillpoint.desktop
test ! -e /usr/share/applications/stillpoint-folder-navigator.desktop
test ! -e /usr/share/applications/app.stillpoint.StillPoint.desktop
test "$(cat "$vault/Notes.md")" = 'Keep my notes'
