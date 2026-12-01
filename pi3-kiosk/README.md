# Pi 3 Monitoring Kiosk

A dedicated Raspberry Pi 3 Model B v2 + 7" touchscreen, running nothing but a
full-screen Chromium pointed at the "Kiosk Overview" Grafana dashboard
(`http://192.168.0.219:30807/d/kiosk-overview/kiosk-overview`). See
`docs/superpowers/specs/2026-08-06-monitoring-kiosk-design.md` for the full
design and rationale.

**Prerequisite:** Tasks 1-4 of `docs/superpowers/plans/2026-08-06-monitoring-kiosk.md`
must be deployed first (beehive exporters, Prometheus scrape config, Grafana
anonymous access, the dashboard itself) — this device only consumes them.
As of 2026-08-06 those are deployed and verified against the live clusters.

## 1. Flash the OS

Using Raspberry Pi Imager, flash **Raspberry Pi OS Lite (64-bit)**. In the
Imager's advanced options (gear icon / Ctrl+Shift+X) before writing:
- Set hostname: `kiosk`
- Enable SSH, set a username/password (or your public key)
- Configure Wi-Fi (or plan to use Ethernet) so it's reachable on the LAN on
  first boot
- Set locale/timezone to your local timezone (e.g. `Europe/Bucharest`) — this
  matters later for the nightly reboot timer, which runs on local time.

Boot the Pi with the 7" touchscreen attached, then SSH in for everything
below.

## 2. Install packages

```bash
sudo apt update
sudo apt install -y xserver-xorg xinit x11-xserver-utils openbox chromium-browser unclutter
```

`chromium-browser` installs fine (it's a transitional metapackage) but is not
an actual command — verified on a Raspberry Pi OS Trixie image (2026-06-18):
only `chromium` resolves as a binary (`which chromium-browser` → not found,
`which chromium` → `/usr/bin/chromium`). `pi3-kiosk/xinitrc` invokes
`chromium`, not `chromium-browser`, for this reason.

## 3. Allow X to start without a display manager

```bash
echo "allowed_users=anybody" | sudo tee /etc/X11/Xwrapper.config
```

Without this, `startx` launched from a systemd service (not an interactive
login shell) fails with an X server permission error.

## 4. Create the kiosk user

```bash
sudo useradd -m -s /bin/bash kiosk
sudo usermod -aG tty,video,input,render kiosk
```

## 5. Free up tty1

A getty (login prompt) runs on tty1 by default and will fight `kiosk.service`
for control of that console — both trying to own the same VT leaves Xorg
unable to open it (`xf86OpenConsole: Cannot open virtual console 1`).

```bash
sudo systemctl disable --now getty@tty1.service
sudo systemctl mask getty@tty1.service
```

## 6. Install the PAM service, xinitrc, and systemd service

The obvious `PAMName=login` in the systemd unit does not work for a
non-interactive, pre-authenticated launch like this one — see the comment
block in `pi3-kiosk/kiosk.service` for what specifically breaks. Instead,
`kiosk.service` uses a minimal custom PAM service (`kiosk-x`) that grants
just enough of a logind session for Xorg to get console/VT permission.

From your machine, copy this repo's files onto the Pi (replace `kiosk.local`
with the Pi's actual hostname/IP):

```bash
scp pi3-kiosk/xinitrc kiosk@kiosk.local:/home/kiosk/.xinitrc
scp pi3-kiosk/kiosk.service kiosk@kiosk.local:/tmp/kiosk.service
scp pi3-kiosk/kiosk-x.pam kiosk@kiosk.local:/tmp/kiosk-x.pam
```

Then on the Pi:

```bash
chmod +x /home/kiosk/.xinitrc
sudo mv /tmp/kiosk-x.pam /etc/pam.d/kiosk-x
sudo mv /tmp/kiosk.service /etc/systemd/system/kiosk.service
sudo systemctl daemon-reload
sudo systemctl enable --now kiosk.service
```

## 7. Verify

```bash
systemctl status kiosk.service
```
Expected: `active (running)`. The touchscreen should show the Kiosk Overview
dashboard within a few seconds. Tap the dashboard-search icon in Grafana's
top nav to confirm you can navigate to another existing dashboard (Grafana's
own chrome is intentionally left visible; only Chromium's own browser UI is
hidden by `--kiosk`).

Test crash recovery:
```bash
pkill chromium
```
Expected: within a few seconds, `kiosk.service`'s `Restart=always` relaunches
X and Chromium automatically.

Test full power-cycle:
Physically power-cycle the Pi (unplug/replug). Expected: the dashboard is on
screen again with no manual interaction, once boot completes.

## Nightly reboot

The kiosk reboots itself nightly at 02:00 local — inside the QNAP/beehive
cluster's existing 00:30-08:45 local power-off window (see
`k8s/grafana-alerts.yaml`'s `nas-powered-off` mute timing). Riding that
window means: no new "quiet hours" to separately track, and the beehive half
of the dashboard is already showing "down" at that time regardless, so
nothing is lost by the kiosk itself being briefly unavailable then. This also
guards against the slow-memory-leak pattern of a Chromium kiosk session left
running for weeks on a 1GB-RAM Pi 3.

Install:

```bash
scp pi3-kiosk/kiosk-reboot.service pi3-kiosk/kiosk-reboot.timer kiosk@kiosk.local:/tmp/
```

On the Pi:

```bash
sudo timedatectl set-timezone Europe/Bucharest   # match your local timezone
sudo mv /tmp/kiosk-reboot.service /tmp/kiosk-reboot.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now kiosk-reboot.timer
```

Verify:

```bash
systemctl list-timers kiosk-reboot.timer
```
Expected: shows a `NEXT` time at 02:00 local (today or tomorrow, whichever is
sooner).
