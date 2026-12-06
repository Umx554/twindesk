#!/usr/bin/env bash
# Removes TwinDesk from this Linux machine. Config (~/.config/twindesk) and ~/TwinDesk are kept.
set -u
HYPR="$HOME/.config/hypr"
pkill -f "twindesk parrot" 2>/dev/null || true   # first, or it would restart the agent
"$HOME/.local/bin/twindesk" quit 2>/dev/null || true
rm -rf "$HOME/.local/share/twindesk" "$HOME/.local/bin/twindesk" "$HYPR/twindesk.conf" "$HYPR/twindesk.lua"
sed -i "\#source = $HYPR/twindesk.conf#d; /^# TwinDesk (mouse\/clipboard sharing with Windows)$/d" "$HYPR/hyprland.conf" 2>/dev/null || true
sed -i '/^-- TwinDesk (mouse\/clipboard sharing with Windows)$/d; /^require("hypr.twindesk")$/d' "$HYPR/hyprland.lua" 2>/dev/null || true
sudo rm -f /etc/udev/rules.d/60-twindesk-uinput.rules /etc/modules-load.d/twindesk-uinput.conf
hyprctl reload >/dev/null 2>&1 || true
echo "TwinDesk removed."
