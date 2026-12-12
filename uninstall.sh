#!/bin/bash
# Removes what install.sh set up:
#   - menu entry, 'thermal-imaging-app' command, udev rule, saved settings
#   - optionally (asks): the Debian packages install.sh installed, and this folder
#
# Your snapshots and videos (~/Pictures/Thermal, ~/Videos/Thermal) are never deleted.
#
# Usage: ./uninstall.sh        ask before removing packages / this folder
#        ./uninstall.sh -y     remove them without asking
set -euo pipefail
export LC_ALL=C

usage() {
    sed -n '2,9p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'
}

ASSUME_YES=0

ask() {  # ask "question" -> success for yes. Without a terminal (and without -y) the answer is no.
    if [ "$ASSUME_YES" -eq 1 ]; then
        echo "$1 [y/N] y"
        return 0
    fi
    [ -t 0 ] || { echo "$1 [y/N] n (no terminal)"; return 1; }
    local reply
    read -r -p "$1 [y/N] " reply
    [[ "$reply" =~ ^[Yy] ]]
}

installed() {  # installed PKG... -> prints the ones that are installed
    dpkg-query -W -f='${db:Status-Abbrev} ${Package}\n' "$@" 2>/dev/null | awk '$1 ~ /^.i/ {print $2}' | sort -u
}

would_remove() {  # would_remove PKG... -> every package 'apt-get purge PKG...' would take away
    apt-get -s purge "$@" 2>/dev/null | awk '$1 == "Purg" || $1 == "Remv" {print $2}' | sort -u
}

remove_packages() {
    local list="$STATE_DIR/installed-packages"
    if [ ! -s "$list" ]; then
        echo "==> No packages to remove (install.sh did not install any on this machine)"
        rm -rf "$STATE_DIR"
        return 0
    fi
    local recorded recorded_list present keep=() kept=() p
    recorded=$(sort -u "$list")
    mapfile -t recorded_list <<< "$recorded"
    mapfile -t present < <(installed "${recorded_list[@]}")
    if [ "${#present[@]}" -eq 0 ]; then
        echo "==> The packages install.sh installed are already gone"
        rm -rf "$STATE_DIR"
        return 0
    fi

    # Only remove packages whose removal takes nothing else with it, i.e. packages
    # that no software installed since then has come to depend on.
    if [ -z "$(would_remove "${present[@]}" | comm -23 - <(echo "$recorded"))" ]; then
        keep=("${present[@]}")
    else
        for p in "${present[@]}"; do
            if [ -z "$(would_remove "$p" | comm -23 - <(echo "$recorded"))" ]; then
                keep+=("$p")
            else
                kept+=("$p")
            fi
        done
        if [ -n "$(would_remove "${keep[@]}" | comm -23 - <(echo "$recorded"))" ]; then
            keep=()   # still entangled: don't guess
            kept=("${present[@]}")
        fi
    fi

    if [ "${#keep[@]}" -gt 0 ]; then
        local main_pkgs
        main_pkgs=$(printf '%s\n' "${keep[@]}" | grep -xE 'python3-(pyqt6|opencv|numpy|usb)' | paste -sd, - | sed 's/,/, /g' || true)
        echo "==> install.sh installed ${#keep[@]} package(s) that nothing else needs: ${main_pkgs:-dependencies}${main_pkgs:+ and dependencies}"
        if ask "    Remove them?"; then
            sudo apt-get purge -y "${keep[@]}"
            if [ "${#kept[@]}" -eq 0 ]; then
                rm -rf "$STATE_DIR"
            else
                printf '%s\n' "${kept[@]}" > "$list"
            fi
        else
            echo "    Kept. Run ./uninstall.sh again to remove them later."
        fi
    fi
    if [ "${#kept[@]}" -gt 0 ]; then
        echo "==> Keeping ${#kept[@]} package(s) that other software now needs: $(printf '%s ' "${kept[@]}" | cut -c1-200)"
    fi
}

delete_folder() {
    local here
    here="$(pwd -P 2>/dev/null || true)"
    cd / && rm -rf -- "$APP_DIR"
    echo "    Deleted."
    case "$here/" in
        "$APP_DIR"/*) echo "    (Your terminal is still inside the deleted folder - run 'cd ~'.)" ;;
    esac
}

main() {
    case "${1:-}" in
        "") ;;
        -y|--yes) ASSUME_YES=1 ;;
        -h|--help) usage; return 0 ;;
        *) echo "Unknown option: $1" >&2; usage >&2; return 2 ;;
    esac
    if [ "$(id -u)" -eq 0 ]; then
        echo "Run this as your normal user (not with sudo); it asks for sudo when needed." >&2
        return 1
    fi

    APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
    STATE_DIR="$HOME/.local/share/thermal-imaging-app"

    echo "==> Removing menu entry and launcher"
    rm -f "$HOME/.local/share/applications/thermal-imaging-app.desktop"
    if [ -L "$HOME/.local/bin/thermal-imaging-app" ]; then
        rm -f "$HOME/.local/bin/thermal-imaging-app"
    fi
    update-desktop-database "$HOME/.local/share/applications" 2>/dev/null || true

    if [ -e /etc/udev/rules.d/60-thermal-camera.rules ]; then
        echo "==> Removing udev rule"
        sudo rm -f /etc/udev/rules.d/60-thermal-camera.rules
        sudo udevadm control --reload-rules || true
        sudo udevadm trigger --subsystem-match=usb --attr-match=idVendor=0bda || true
    fi

    echo "==> Removing saved settings"
    rm -rf "$HOME/.config/thermal-imaging-app"

    if command -v apt-get >/dev/null; then
        remove_packages
    fi

    local d
    for d in "$HOME/Pictures/Thermal" "$HOME/Videos/Thermal"; do
        if [ -d "$d" ]; then
            echo "==> Keeping your files in $d"
        fi
    done

    # Last step: deleting the folder this script lives in.
    if [ -f "$APP_DIR/install.sh" ] && [ -d "$APP_DIR/thermal_app" ] \
        && [ "$APP_DIR" != "/" ] && [ "$APP_DIR" != "$HOME" ]; then
        if [ -d "$APP_DIR/.git" ] && [ -n "$(git -C "$APP_DIR" status --porcelain 2>/dev/null)" ]; then
            if [ "$ASSUME_YES" -eq 1 ]; then
                echo "==> Keeping $APP_DIR: it has uncommitted changes"
            elif ask "==> Delete the app folder $APP_DIR? It has UNCOMMITTED CHANGES"; then
                delete_folder
            fi
        elif ask "==> Delete the app folder $APP_DIR?"; then
            delete_folder
        fi
    fi

    echo
    echo "Thermal Imaging has been uninstalled."
}

main "$@"; exit $?
