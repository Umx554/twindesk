# Changelog

## 0.4.1 (2026-12-07)

- Malaang now starts switched **OFF** after each login. Set `enabled_on_start = true` to keep the
  old behaviour. Existing installs: change `enabled_on_start` in `config.toml`.

## 0.4.0 (2026-12-07)

- **Pictures on the clipboard:** copied images (screenshots, "Copy image" in a browser, Paint)
  now sync both ways and show in Malaang's history, up to 15 MB. Windows offers them as PNG and
  as a bitmap, so every app can paste them.
- **Smoother mouse on weak Wi-Fi:** mouse motion also travels as encrypted UDP packets on port
  24800. A lost packet no longer freezes the cursor while TCP resends it. Falls back to TCP when
  UDP doesn't get through.
- **Fixes:**
    - a copy that an app announced twice was sent twice, and the second one echoed back
    - Linux could echo a received clipboard back when `wl-paste` reported it more than once
- **Docs:** `docs/network-troubleshooting.md` for slow or freezing connections.
- Compatible with 0.3.0: the new features turn on only when both laptops run 0.4.0.

## 0.3.0 (2026-12-07)

- **Renamed** the project from "Bridge" to **TwinDesk**. The command is now `twindesk`.
- **Parrot name:** the parrot is called **Malaang**.
- **Migration:** existing configs and pairing keys are carried over automatically from
  `%APPDATA%\bridge` or `~/.config/bridge`, and the installers remove the old Bridge autostart.
- **Packaging:** added `pyproject.toml`, so `pip install .` provides a `twindesk` command.

## 0.2.0

- **Malaang the parrot**, on both laptops. Click it for the ON/OFF switch, the status of both
  laptops, what's on the clipboard and a recent-clips list you can copy from again. Drag it
  anywhere. A speech bubble pops up when something is copied or the other laptop switches on or
  off.
- **Two-key switch:** sharing runs only while **both** laptops are switched ON (protocol 2).
- **Wi-Fi stalls:** a stall of 3 seconds gives the mouse back to Windows but keeps the connection.
  The link is only dropped after 10 seconds of silence.
- **Hyprland 0.55+:** works with the Lua config, using the `hl.dsp.*` dispatchers and
  `hyprland.lua`.
- **Fixes:**
    - received clipboard text never reached the Linux clipboard, because `wl-copy` kept the
      output pipe open
    - the Linux agent couldn't restart right after quitting (control port in TIME_WAIT)

## 0.1.0

- **First version:**
    - one mouse (paired to Windows) moves onto the Linux laptop
    - text and files sync both ways
    - encrypted LAN link with a pairing key, and automatic discovery
    - tray icon and hotkeys
