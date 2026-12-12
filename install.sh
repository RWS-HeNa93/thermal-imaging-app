#!/bin/bash
# Installs Thermal Imaging for the current user on Debian / Ubuntu:
#   - Debian packages it needs (PyQt6, OpenCV, numpy, pyusb)
#   - a udev rule giving you access to the camera's shutter calibration
#   - a "Thermal Imaging" menu entry and a 'thermal-imaging-app' command
#
# The app runs from this folder: keep it, update with 'git pull', and remove
# everything again with ./uninstall.sh. Safe to run again.
set -euo pipefail
export LC_ALL=C

APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
STATE_DIR="$HOME/.local/share/thermal-imaging-app"
PACKAGES=(python3-pyqt6 python3-opencv python3-numpy python3-usb)

if [ "$(id -u)" -eq 0 ]; then
    echo "Run this as your normal user (not with sudo); it asks for sudo when needed." >&2
    exit 1
fi
if ! command -v apt-get >/dev/null || ! command -v dpkg-query >/dev/null; then
    echo "This installer supports Debian / Ubuntu (apt) only." >&2
    exit 1
fi

installed_packages() {
    dpkg-query -W -f='${db:Status-Abbrev} ${Package}\n' 2>/dev/null | awk '$1 ~ /^.i/ {print $2}' | sort -u
}

echo "==> Installing packages: ${PACKAGES[*]}"
before=$(mktemp)
after=$(mktemp)
trap 'rm -f "$before" "$after"' EXIT
installed_packages > "$before"
if ! sudo apt-get install -y "${PACKAGES[@]}"; then
    echo "==> Refreshing package lists and retrying"
    sudo apt-get update
    sudo apt-get install -y "${PACKAGES[@]}"
fi
installed_packages > "$after"

# Remember exactly which packages this installer added, so uninstall.sh can offer
# to remove those (and only those) again. Pre-existing packages are never listed.
mkdir -p "$STATE_DIR"
{ comm -13 "$before" "$after"; cat "$STATE_DIR/installed-packages" 2>/dev/null || true; } \
    | sed '/^$/d' | sort -u > "$STATE_DIR/installed-packages.new"
mv "$STATE_DIR/installed-packages.new" "$STATE_DIR/installed-packages"
echo "$APP_DIR" > "$STATE_DIR/app-dir"

echo "==> Installing udev rule (camera command channel access)"
sudo install -m 0644 "$APP_DIR/packaging/60-thermal-camera.rules" /etc/udev/rules.d/60-thermal-camera.rules
sudo udevadm control --reload-rules || true
sudo udevadm trigger --subsystem-match=usb --attr-match=idVendor=0bda || true

echo "==> Installing menu entry and launcher"
mkdir -p "$HOME/.local/bin" "$HOME/.local/share/applications"
ln -sfn "$APP_DIR/thermal-imaging-app" "$HOME/.local/bin/thermal-imaging-app"
sed_dir=$(printf '%s' "$APP_DIR" | sed 's/[&|\\]/\\&/g')
sed "s|@APP_DIR@|$sed_dir|g" "$APP_DIR/packaging/thermal-imaging-app.desktop" \
    > "$HOME/.local/share/applications/thermal-imaging-app.desktop"
update-desktop-database "$HOME/.local/share/applications" 2>/dev/null || true

me="$(id -un)"
relogin=0
if ! id -nG "$me" | grep -qw video; then
    echo "==> Adding $me to the 'video' group"
    sudo usermod -aG video "$me"
    relogin=1
fi

echo "==> Checking"
if ! python3 -c "import PyQt6.QtWidgets, cv2, numpy, usb.core" || ! "$APP_DIR/thermal-imaging-app" --version; then
    echo "The app's Python modules failed to load - see the error above." >&2
    exit 1
fi

echo
echo "Done. Start 'Thermal Imaging' from the applications menu or run: thermal-imaging-app"
case ":$PATH:" in
    *":$HOME/.local/bin:"*) ;;
    *) echo "Note: ~/.local/bin is not on your PATH yet - log out and back in, or use the menu entry." ;;
esac
if [ "$relogin" -eq 1 ]; then
    echo "Log out and back in so the new 'video' group membership takes effect."
fi
