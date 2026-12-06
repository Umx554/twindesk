#!/usr/bin/env bash
# Removes Malaang from this Linux machine. Config (~/.config/malaang) and ~/Malaang are kept.
set -u
HYPR="$HOME/.config/hypr"
pkill -f "malaang parrot" 2>/dev/null || true   # first, or it would restart the agent
"$HOME/.local/bin/malaang" quit 2>/dev/null || true
rm -rf "$HOME/.local/share/malaang" "$HOME/.local/bin/malaang" "$HYPR/malaang.conf" "$HYPR/malaang.lua"
sed -i "\#source = $HYPR/malaang.conf#d; /^# Malaang (mouse\/clipboard sharing with Windows)$/d" "$HYPR/hyprland.conf" 2>/dev/null || true
sed -i '/^-- Malaang (mouse\/clipboard sharing with Windows)$/d; /^require("hypr.malaang")$/d' "$HYPR/hyprland.lua" 2>/dev/null || true
sudo rm -f /etc/udev/rules.d/60-malaang-uinput.rules /etc/modules-load.d/malaang-uinput.conf
hyprctl reload >/dev/null 2>&1 || true
echo "Malaang removed."
