# Monitoring Kiosk — Design Spec

**Date:** 2026-08-06
**Status:** Approved, ready for implementation plan

## Problem

A second Raspberry Pi (Pi 3 Model B v2) with a 7" touchscreen is being dedicated as a
wall-mounted status display. It should show Prometheus/Grafana statistics and Kubernetes
health for **both** clusters (`rpi5-server` and the QNAP/beehive `default` context), do
nothing else, and come back up on its own after every reboot/power cycle.

## Constraints going in

- Single existing Grafana + Prometheus (`kube-prometheus-stack`) instance lives only on
  `rpi5-server`. There is no monitoring stack of any kind on the QNAP/beehive cluster.
- The only thing on beehive currently scraped from rpi5-server's Prometheus is Garage's
  admin `/metrics` (token-gated), added as a one-off `additionalScrapeConfigs` static
  target — see `k8s/monitoring-values.yaml`. There is no `kube-state-metrics` or
  `node-exporter` on beehive, so neither node health nor pod health for that cluster
  exists as a metric anywhere today.
- The QNAP box hosting beehive is **physically powered off every night, 00:30–08:45
  local**. This is already accounted for in `k8s/grafana-alerts.yaml` via a
  `nas-powered-off` mute timing applied to the `iot-garage-down` alert. Anything new that
  touches beehive's reachability must treat this window as expected downtime, not a
  fault.
- Pi 3 Model B v2 has 1 GB RAM and a quad-core Cortex-A53 — modest. The device does
  nothing but drive this display, so its whole RAM/CPU budget goes to the kiosk browser.

## Architecture

```
rpi5-server cluster (existing)              QNAP/beehive cluster (existing)
┌───────────────────────────┐               ┌────────────────────────────┐
│ Prometheus (monitoring ns)│◄───scrape──────┤ NEW: kube-state-metrics    │
│  + existing rpi5 KSM/NE   │  cross-LAN,    │      + node-exporter       │
│                           │  NodePort,     │  (standalone charts, no    │
│ Grafana (monitoring ns)   │  no auth       │   Prometheus/Grafana here) │
│  - existing dashboards    │                └────────────────────────────┘
│  - NEW compact kiosk      │
│    overview dashboard     │
│  - NEW anonymous Viewer   │
│    access                 │
└─────────────┬─────────────┘
              │ HTTP, LAN, no auth
              ▼
   Pi 3 Model B v2 + 7" touchscreen (NEW)
   Raspberry Pi OS Lite (64-bit) — X11 + openbox + Chromium --kiosk
   Autostarts via systemd, nightly reboot inside the NAS power-off window
```

Nothing new runs on rpi5-server or the Pi 3 talks to the database, ingester, or any IoT
service directly — the kiosk only ever talks to Grafana. All new cross-cluster
observability data flows through the existing single Prometheus, so there is still only
one place to query platform health from.

## Components

### 1. QNAP-side exporters (new)

- Install `kube-state-metrics` and `prometheus-node-exporter` as standalone charts (not
  the full `kube-prometheus-stack`) on the `default` context, in a new `monitoring`
  namespace there. No second Prometheus/Grafana on beehive — keeps that box light and
  keeps a single pane of glass.
- Expose each via a `NodePort` in the extended `61xxx` range used by everything QNAP-side
  that rpi5-server's Prometheus reaches cross-cluster (avoid the already-used
  `61900`/`61901`/`61903`).
- No bearer-token auth in front of them — matches how rpi5-server's own
  kube-state-metrics/node-exporter are already trusted LAN-wide with no gate, unlike
  Garage's admin API which does carry a token.

### 2. Prometheus scrape config (rpi5-server, existing file)

- Add two `additionalScrapeConfigs` static-target jobs to `k8s/monitoring-values.yaml`,
  same shape as the existing `garage-health` job, pointed at
  `192.168.0.150:<kube-state-metrics-nodeport>` and
  `192.168.0.150:<node-exporter-nodeport>`.
- Label both jobs (e.g. `cluster: beehive`) so panels and any future alert rules can
  distinguish beehive's series from rpi5-server's own node/pod metrics.
- Expected behavior, not a bug: both jobs report `up == 0` every night during
  00:30–08:45 local while the QNAP box is powered off. No mute timing is added for this
  in Prometheus/Alertmanager terms because Alertmanager is disabled in this stack
  (`alertmanager.enabled: false`); Grafana's own unified alerting is what carries mute
  timings here, and this change adds no new Grafana alert rules (see "Explicitly out of
  scope" below).

### 3. Grafana anonymous access (existing instance, config change)

- Enable `auth.anonymous.enabled: true` with `org_role: Viewer` on the existing Grafana
  in `k8s/monitoring-values.yaml`.
- Rationale: the kiosk Pi needs to load a dashboard on every boot with zero interaction.
  The alternative — storing the Grafana admin password in a Chromium profile on a
  wall-mounted device — is worse on every axis (a device that can be physically taken
  gets write access to dashboards/alerts, not just a view). Viewer role cannot edit
  dashboards, alert rules, or data sources.
- This does open read-only Grafana access to anyone on the LAN without a login. Given
  the existing project posture (Mosquitto's anonymous listener, unauthenticated
  node-exporter/kube-state-metrics already trusted LAN-wide), this is consistent with
  how "LAN-trusted" is already used elsewhere in this platform, not a new trust
  boundary.

### 4. New compact "kiosk overview" dashboard (new, provisioned as code)

- A dashboard JSON provisioned via a ConfigMap labeled `grafana_dashboard: "1"`, in a new
  `k8s/grafana-dashboards.yaml`. The dashboard sidecar (`sidecar.dashboards.enabled:
  true`) is already on in `monitoring-values.yaml`; this just gives it something to
  load. Same code-as-config pattern `k8s/grafana-alerts.yaml` already uses for alert
  rules (`grafana_alert: "1"`), applied to dashboards instead of hand-importing through
  the UI like the existing dashboards (315, 1860, 8588, 15038) were.
- Laid out for 800×480 (the standard 7" touch panel resolution), one screen, no
  scrolling:

  | Row    | Panels                                                                                                                       |
  |--------|------------------------------------------------------------------------------------------------------------------------------|
  | Top    | Two stat tiles: rpi5-server node Ready/NotReady, beehive node Ready/NotReady                                                    |
  | Middle | Pod status table, both clusters side by side — any pod not `Running`/`Completed`, with restart counts                          |
  | Bottom | Existing platform alert state as stat tiles, sourced from the `ALERTS` metric already defined by `k8s/prometheus-rules.yaml` (cold-storage down, ArchiverStale, ArchiverRunFailed, FibaroBridgeStale) |

- This becomes the kiosk's default/home dashboard.

### 5. Pi 3 kiosk software stack (new device)

- **OS**: Raspberry Pi OS Lite, 64-bit (Bookworm). No desktop environment — the display
  stack is hand-assembled to leave maximum RAM to Chromium.
- **Display stack**: `xserver-xorg` + `xinit` + `openbox` (bare window manager, just
  enough to run one fullscreen app) + `chromium-browser` + `unclutter` (hide the cursor).
  The official 7" touchscreen works over DSI with no extra driver install on Raspberry
  Pi OS.
- **Launch mechanism**: a single systemd service (`kiosk.service`) running `startx` as an
  unprivileged `kiosk` user directly out of `multi-user.target` — no getty/autologin
  chain. `Restart=always` with a short `RestartSec` so a Chromium or X crash
  self-recovers instead of leaving a dead screen.
- **`.xinitrc`** run by that service:
  1. `xset s off -dpms` — disable screen blanking/power-saving (this display should never
     sleep on its own).
  2. `unclutter &`
  3. `openbox-session &`
  4. `chromium-browser --kiosk --noerrdialogs --disable-infobars --no-first-run
     --disable-session-crashed-bubble --overscroll-history-navigation=0
     http://192.168.0.219:30807/d/<kiosk-dashboard-uid>`
- **Touch interaction**: Chromium's own browser chrome (address bar, tabs) is hidden by
  `--kiosk`, but Grafana's own top nav is left visible (dashboard opened normally, not
  with `?kiosk=tv`), so a tap on Grafana's dashboard-search icon lets you navigate to any
  of the existing full dashboards when more depth than the wall-display view is wanted.
  `--overscroll-history-navigation=0` prevents a stray touch swipe from navigating
  Chromium back/forward out of Grafana entirely (there's no address bar to recover with
  if that happens).
- **Nightly reboot**: a systemd timer reboots the Pi at **02:00 local**, inside the
  existing 00:30–08:45 NAS-power-off window rather than an independently chosen time.
  Rationale: (a) rides a maintenance window this project already treats as expected
  downtime instead of inventing a new one to track, (b) the beehive half of the kiosk
  dashboard is already showing "down" during that window regardless, so there's no
  additional information lost by the kiosk itself being briefly unavailable then, (c)
  guards against the slow-memory-leak pattern of a Chromium kiosk session left running
  for weeks on a 1 GB Pi 3, at a time nobody is looking at the screen.

## Explicitly out of scope

- No new Grafana/Prometheus alert rules for beehive node/pod health. This spec is a
  passive status board, not a new paging path. If a `BeehiveNodeDown`-style alert is
  wanted later, it must reuse the existing `nas-powered-off` mute timing from
  `k8s/grafana-alerts.yaml` — noted here so a future addition doesn't have to
  rediscover the power-off schedule from scratch.
- No touchscreen calibration step — the official Raspberry Pi 7" panel is used, which
  Raspberry Pi OS handles natively.
- No VPN/remote access consideration — the kiosk and Grafana are both LAN-only, same as
  the rest of this platform's internal services.
- No changes to the existing rpi5-server dashboards (315, 1860, 8588, 15038) — they stay
  reachable via touch navigation but are not resized or altered.

## Testing / verification plan

- After deploying the QNAP exporters: `curl` each NodePort directly from another LAN
  host and confirm Prometheus-format output, then check the Prometheus targets page
  (`/targets`) shows both new `beehive-*` jobs as `up` (outside the 00:30–08:45 window).
- After the scrape config + dashboard land: open the new dashboard from a regular
  browser and confirm it shows real node/pod data for both clusters, and that the
  platform alert stat tiles reflect current `ALERTS` state (cross-check one against
  `just logs` / `kubectl get events` for a service known to be healthy right now).
- After enabling Grafana anonymous access: confirm from a private/incognito window (no
  stored login) that the dashboard loads with no login prompt, and separately confirm an
  anonymous session cannot save/edit a dashboard (Viewer role enforced).
- On the Pi 3: power-cycle it (not just reboot) and confirm the kiosk dashboard is on
  screen within a reasonable boot time with no manual interaction. Kill the Chromium
  process manually over SSH and confirm `kiosk.service` relaunches it. Tap the
  dashboard-search icon and confirm navigation to another dashboard works and back.
- Leave it running overnight once and confirm: the beehive panels show down during
  00:30–08:45 as expected (not alarming), the scheduled 02:00 reboot happens, and the
  kiosk dashboard is back on screen after the NAS itself comes back up.
