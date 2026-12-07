# TwinDesk

**One mouse, one clipboard, two laptops, and a parrot on each screen.**

TwinDesk lets a Windows laptop and a Linux (Hyprland/Wayland) laptop behave like one desk:

- **Mouse:** push the mouse past the edge of the Windows screen and it carries on, on the Linux screen.
- **Clipboard:** copy text, pictures or files on one laptop and paste them on the other.
- **Keyboards:** each laptop keeps its own keyboard.

<p align="center"><img src="docs/twindesk-states.png" alt="Malaang the parrot: sharing, waiting, mouse on the other laptop, switched off" width="640"></p>

**Malaang** (Urdu/Punjabi *malang*, a carefree wanderer) is a little parrot that sits in the corner
of both screens. He is the on/off switch and the status light, and he remembers what you've copied.
**Nothing is shared unless the parrots on *both* laptops are switched ON.**

## Features

- **One mouse for two computers.** A Bluetooth or USB mouse paired to Windows moves seamlessly onto
  the Linux screen, then back. Clicks, scrolling (including smooth scrolling), side buttons and
  dragging all work.
- **Shared clipboard.**
    - Text copies both ways, with line endings converted for each system.
    - Pictures (screenshots, "Copy image" in a browser, Paint, ...) copy both ways, up to 15 MB.
    - Copied files and whole folders, up to 2 GB per copy, transfer in the background and paste
      into Explorer or Nautilus.
- **Malaang the parrot** on both laptops:
    - an ON/OFF switch for each laptop
    - a live status ring
    - the full text of what's copied right now
    - a recent-clips list you can copy from again, on both laptops at once
    - speech bubbles when something is copied or the other laptop switches on or off
    - you can drag him anywhere on screen
- **Two-key switch.** Sharing only runs while both laptops are switched ON. Either side can stop it
  instantly.
- **Secure by default.**
    - Every message is encrypted and authenticated (ChaCha20-Poly1305) with keys derived from a
      pairing key.
    - Machines without the key get no answer at all, not even to discovery.
- **Zero setup on the network.** Windows finds the Linux laptop automatically on the LAN.
- **Survives Wi-Fi hiccups.** If the link stalls, the mouse comes straight back to Windows, and
  the connection keeps going.

## How it works

```
 Windows (mouse paired here)                          Linux (Hyprland, Wayland)
 ┌──────────────────────────┐   encrypted TCP 24800   ┌──────────────────────────────┐
 │ low-level mouse hook     │ ──── mouse events ────▶ │ virtual mouse (/dev/uinput)  │
 │ clipboard listener       │ ◀── text + files ────▶ │ wl-clipboard                 │
 │ Malaang (Tk) + tray      │ ◀── ON/OFF states ───▶ │ Malaang (GTK4 layer-shell)   │
 └──────────────────────────┘   UDP 24800 discovery   └──────────────────────────────┘
```

**On Windows**, a low-level mouse hook notices when the cursor reaches the shared edge. Windows then
holds its own cursor in place and streams the mouse movement to Linux.

**On Linux**, the movement drives a virtual mouse. Hyprland's IPC places the cursor and detects
when it should come back.

Mouse motion also travels as encrypted UDP packets on port 24800 when UDP gets through. On a
weak Wi-Fi link a lost packet then costs a few pixels of movement instead of freezing the cursor
until TCP resends it; without UDP everything stays on TCP.

Mouse events and clipboard or file data use separate encrypted channels, so a big file never
makes the mouse lag.

## Requirements

| | Windows | Linux |
|---|---|---|
| OS | Windows 10 or 11 | Arch-based with **Hyprland**, tested on [Omarchy](https://omarchy.org) with Hyprland 0.57 (Lua config); the classic `hyprland.conf` works too |
| Python | 3.11+ ([python.org](https://www.python.org/downloads/), with the `py` launcher) | 3.11+ (system Python) |
| Packages | `cryptography`, `pillow` (installed for you) | `python-evdev python-cryptography wl-clipboard libnotify python-gobject gtk4 gtk4-layer-shell python-cairo` (installed for you) |
| Network | Same LAN or Wi-Fi as the Linux laptop | TCP and UDP port 24800 reachable from the LAN (setup opens it in `ufw`) |

## Install

**1. Windows** (where the mouse is paired). Clone this repository (or download it as a ZIP), then in PowerShell:

```powershell
git clone https://github.com/Umx554/twindesk.git
cd twindesk
powershell -ExecutionPolicy Bypass -File .\windows\install.ps1
# Linux laptop on your LEFT instead of the right?  add:  -PeerSide left
```

The script:

- installs the Python packages
- creates a config with a new **pairing key** and prints the key
- starts TwinDesk and Malaang the parrot
- adds both to Windows startup

**2. Linux.** Copy this folder over, or `git clone` it, then run as your normal user from a
terminal inside Hyprland:

```bash
bash linux/setup.sh ABCDE-FGHJK-LMNPQ-RSTUV         # your pairing key; Windows laptop is to the LEFT
bash linux/setup.sh ABCDE-FGHJK-LMNPQ-RSTUV right   # Windows laptop is to the RIGHT
```

The script:

- installs packages with `pacman`
- lets your user create the virtual mouse (a udev rule on `/dev/uinput`)
- opens port 24800 for the local network in `ufw`
- adds autostart and a hotkey to Hyprland
- starts TwinDesk and Malaang the parrot

That's it. Switch both parrots **ON** and the ring turns green.

## Using it

**Click Malaang** to open his panel:

- **Power button:** this laptop's switch. Both laptops must be ON to share.
- **Status:** whether each laptop is ON, OFF or not found yet.
- **Copied now:** the full text that's on the clipboard, or the copied file names.
- **Recent:** earlier clips. **Copy** puts one back on the clipboard of both laptops, and **✕**
  forgets it.

**Drag him** anywhere; he remembers the spot.

On Windows, **right-click** him for a quick menu.

| Ring | Meaning |
|---|---|
| 🟢 green | sharing: both laptops ON and connected |
| 🟠 amber | this laptop is ON, waiting for the other one to be found or switched ON |
| 🔵 blue | your mouse is on the other laptop right now |
| ⚪ grey, asleep | this laptop is switched OFF |
| 🔴 red | the background agent isn't running (Malaang starts it for you) |

| | Windows | Linux |
|---|---|---|
| Switch this laptop on/off | click Malaang, **Ctrl+Alt+M**, or the tray icon | click Malaang or **Super+Alt+B** |
| Command line | `.\twindesk.cmd on / off / toggle / status / state / clear` | `twindesk on / off / toggle / status / state / clear` |
| Received files | `%USERPROFILE%\TwinDesk\Incoming` | `~/TwinDesk/Incoming` (cleaned after 24 h) |
| Config and log | `%APPDATA%\twindesk\` | `~/.config/twindesk/` |

**Tips:**

- **Corners:** the 60 px at each screen corner never switch screens, so the close button is still
  easy to hit.
- **Held buttons:** the mouse never switches while a button is held down.
- **Stuck cursor:** if the cursor ever seems stuck on Linux, press **Ctrl+Alt+M** on Windows.
- **Starts switched off:** after each login both parrots start OFF, so nothing is shared until you
  switch them on. Set `enabled_on_start = true` in `config.toml` to start switched on instead.

## Configuration

`config.toml` is created by the installers and commented line by line. The settings you're most
likely to change:

| Setting | Default | Meaning |
|---|---|---|
| `peer_side` | `right` (Windows) / `left` (Linux) | where the other screen is, seen from this one |
| `connect` | `"auto"` | Windows: find Linux on the LAN, or give a fixed IP if broadcasts are blocked |
| `enabled_on_start` | `false` | start switched ON |
| `clipboard`, `files` | `true` | sync text, sync files |
| `max_file_mb` | `2048` | largest copy that is transferred |
| `hotkey` | `ctrl+alt+m` | Windows on/off hotkey |
| `linux_file_clip_type` | `x-special/gnome-copied-files` | use `text/uri-list` for file managers other than Nautilus |

## Security

- **Pairing key:** 20 random characters (about 100 bits), entered on both machines. Session keys
  are derived from it with HKDF-SHA256.
- **Encryption:** all traffic, including discovery, is authenticated, and everything except
  discovery is encrypted with ChaCha20-Poly1305.
- **Two-key switch:** both people must switch their parrot ON before any mouse, clipboard or file
  data is shared.
- **Password managers:** clipboard content they mark as private is never synced or kept in the
  history (Windows `ExcludeClipboardContentFromMonitorProcessing`; KeePassXC's hint on Linux).
- **Clipboard history:** it lives only in memory and is never written to disk. Programs on the
  same computer can read it through the local control port on 127.0.0.1.

## Troubleshooting

| Symptom | Fix |
|---|---|
| Ring stays amber, "looking for the other laptop" | Check both laptops are on the same network. Guest or isolated Wi-Fi blocks discovery: set `connect = "<linux-ip>"` in the Windows config. On Linux, check `sudo ufw status` allows port 24800. |
| The handshake fails in the log | The pairing keys differ: compare `twindesk key` on both laptops. |
| Cursor too fast or slow on Linux | Change `sensitivity` in `~/.config/hypr/twindesk.lua` (or `twindesk.conf`), then run `hyprctl reload`. |
| Pasting files does nothing | The files are always in `~/TwinDesk/Incoming`. Try `linux_file_clip_type = "text/uri-list"`. |
| Mouse freezes, then jumps back to Windows; files copy slowly | The Wi-Fi between the laptops is losing packets. See [docs/network-troubleshooting.md](docs/network-troubleshooting.md). |
| Text you only *select* ends up on the other laptop | The app copies on select, so it really is on the clipboard. In Claude Code, run `/config` and turn off **Copy on select**. TwinDesk itself ignores the Linux "select to paste" selection. |

**Logs:** `%APPDATA%\twindesk\twindesk.log` on Windows and `~/.config/twindesk/twindesk.log` on Linux.
Run `twindesk run -v` for debug output.

## Limits and roadmap

- **Windows to Linux only:** the mouse must be paired to Windows. Pairing it to Linux is planned.
- **No drag-and-drop:** there's no dragging of files or windows between screens yet; copy and
  paste files instead.
- **Elevated windows:** Windows can't send input to admin windows or the lock screen. This is a
  Windows security rule.
- **Two computers:** one Windows and one Linux laptop, for now.

## Development

```bash
python tests/test_loopback.py      # both machines simulated in one process (any OS)
python tests/test_linux_logic.py   # Linux injector + Hyprland logic with fakes (any OS)
python tests/test_hypr_ipc.py      # Hyprland Lua / classic dispatcher selection (any OS)
python tests/test_udp.py           # UDP fast path: replayed, forged and foreign packets are dropped
py tests/test_windows_live.py      # real Windows hook + clipboard (moves the cursor briefly)
```

Project layout:

- `twindesk/core.py`: the state machine
- `twindesk/net.py`: the encrypted link and discovery
- `twindesk/platform_win.py` and `twindesk/platform_linux.py`: OS-specific code
- `twindesk/parrot/`: the parrot UI, with `art.py` holding his vector drawing

## License

[MIT](LICENSE)
