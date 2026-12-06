# Mouse is slow, freezes, then jumps back to Windows

TwinDesk hands the mouse back to Windows when nothing arrives from the other laptop for 3 seconds
(the log says *"No data from … for a few seconds: taking the mouse back"*). That almost always
means the Wi-Fi link between the laptops is dropping packets or stalling, not a TwinDesk bug.
A VPN such as Tailscale doesn't help: on the same network it rides the same Wi-Fi.

Since 0.4.0, mouse motion also travels over UDP (log: *"UDP fast path … is working"*), so lost
packets cost a few pixels instead of freezing the cursor. A bad link still slows clicks and files.

## Measure it

From Windows (use the Linux laptop's IP from the TwinDesk log):

```powershell
ping -n 40 192.168.100.120
```

Healthy: **0% loss**, times mostly **under 20 ms**.

What we measured on 2026-12-07:

| Test | Result |
|---|---|
| Windows → Linux ping | 10–32% loss, 3–1731 ms |
| Windows → router, Linux → router ping | 0% loss, 2–4 ms on average |
| `scp` 20 MB, Windows → Linux / Linux → Windows | 0.05 MB/s / 0.13 MB/s |
| TwinDesk 5 MB file, Windows → Linux / Linux → Windows | 57 KB/s / 132 KB/s (same as `scp`: the link is the limit) |
| Linux Wi-Fi (`iw dev wlp1s0 link`) | 5 GHz ch 40, signal −60 dBm, **sending at 6.5 Mbit/s (the slowest rate), 9–12 dBm transmit power** |
| Windows Wi-Fi (`netsh wlan show interfaces`) | Realtek 8821CE on **2.4 GHz** ch 2, 72 Mbit/s |

So each packet crosses two weak radio hops through the router: Windows on crowded 2.4 GHz, and
Linux sending at very low power.

## 1. Linux: Wi-Fi power and power saving

Power saving was already off on 2026-12-07 (`iw dev wlp1s0 get power_save` → off). If it's ever
on:

```bash
sudo iw dev wlp1s0 set power_save off
printf '[DriverQuirks]\nPowerSaveDisable=*\n' | sudo tee -a /etc/iwd/main.conf
sudo systemctl restart iwd
```

The low transmit power is the bigger problem. Try, in this order:

```bash
iw dev wlp1s0 info | grep txpower               # 9-12 dBm is low; 20 is normal
sudo iw reg set XX                               # XX = your two-letter country code; it sets the allowed power
sudo iw dev wlp1s0 set txpower auto
iw dev wlp1s0 link | grep -E "signal|bitrate"   # tx bitrate should climb well above 6.5 MBit/s
```

To keep the region after a reboot, set `WIRELESS_REGDOM="XX"` (your country code) in `/etc/conf.d/wireless-regdom`
(it currently says `"MY"`).

Moving the Linux laptop closer to the router also helps a lot at this transmit power.

## 2. Windows: move to 5 GHz

1. Device Manager → Network adapters → **Realtek 8821CE** → **Advanced** tab.
2. Set **Concurrent Operation Preference** away from "2.4GHz Single Channel Operation" if
   5 GHz is offered, and set **Multi-Channel Concurrent** to **Disabled** if you don't use the
   Windows hotspot.
3. If listed, set **Preferred Band** to **Prefer 5 GHz**.
4. Power Options → Change plan settings → Advanced → Wireless Adapter Settings → **On battery:
   Maximum Performance** (it's on medium power saving now).
5. Disconnect and reconnect to the Wi-Fi, then check:

```powershell
netsh wlan show interfaces    # want: Band : 5 GHz
```

## 3. Best possible: a cable

A USB-C-to-USB-C or Ethernet cable between the laptops gives ~1 ms and no drops. Give the cable
link IPs, then set `connect = "<linux ip on the cable>"` in `%APPDATA%\twindesk\config.toml`.

## Check again

Re-run the ping test. If it's clean and the mouse still freezes, check `%APPDATA%\twindesk\twindesk.log`.
