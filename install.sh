#!/bin/bash
# Installs dependencies (Debian packages), the udev rule for the camera, a menu
# entry and a 'thermal-imaging-app' command. Safe to run again.
set -euo pipefail
APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

echo "==> Installing packages"
sudo apt-get install -y python3-pyqt6 python3-opencv python3-numpy python3-usb

echo "==> Installing udev rule (camera command channel access)"
sudo install -m 0644 "$APP_DIR/packaging/60-thermal-camera.rules" /etc/udev/rules.d/60-thermal-camera.rules
sudo udevadm control --reload-rules
sudo udevadm trigger --subsystem-match=usb --attr-match=idVendor=0bda

echo "==> Installing menu entry and launcher"
mkdir -p "$HOME/.local/bin" "$HOME/.local/share/applications"
ln -sf "$APP_DIR/thermal-imaging-app" "$HOME/.local/bin/thermal-imaging-app"
sed "s|@APP_DIR@|$APP_DIR|g" "$APP_DIR/packaging/thermal-imaging-app.desktop" \
    > "$HOME/.local/share/applications/thermal-imaging-app.desktop"
update-desktop-database "$HOME/.local/share/applications" 2>/dev/null || true

if ! id -nG "$USER" | grep -qw video; then
    echo "==> Adding $USER to the 'video' group (log out and back in afterwards)"
    sudo usermod -aG video "$USER"
fi

echo
echo "Done. Start 'Thermal Imaging' from the applications menu or run: thermal-imaging-app"
