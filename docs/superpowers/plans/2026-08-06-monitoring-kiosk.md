# Monitoring Kiosk Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Get Prometheus/Grafana stats and k8s health for both clusters (`rpi5-server` and QNAP/`default`) onto a wall-mounted Pi 3 + 7" touchscreen kiosk that autostarts after every reboot.

**Architecture:** Deploy lightweight `kube-state-metrics`/`node-exporter` on the QNAP cluster (which has none today), scrape them cross-cluster into the existing single Prometheus on `rpi5-server` (same pattern already used for Garage), add one compact Grafana dashboard sized for the 800×480 panel, enable Grafana anonymous Viewer access so the kiosk needs no stored credentials, then hand off a runbook for the human to image and configure the Pi 3 itself (X11 + openbox + Chromium kiosk, autostarted via systemd, nightly-rebooted inside the NAS's existing power-off window).

**Tech Stack:** Helm (`prometheus-community/kube-state-metrics`, `prometheus-community/prometheus-node-exporter`), Prometheus `additionalScrapeConfigs`, Grafana provisioned dashboard JSON via the existing ConfigMap sidecar, Raspberry Pi OS Lite (Bookworm, 64-bit), Xorg + openbox + Chromium, systemd.

## Global Constraints

- Design source of truth: `docs/superpowers/specs/2026-08-06-monitoring-kiosk-design.md`. Follow it for anything not spelled out below.
- Two independent k3s clusters. `rpi5-server` is the default `kubectl`/`helm` context; the QNAP/beehive cluster requires an explicit `--kube-context default` (helm) or `--context default` (kubectl) on every command — never assume the ambient context.
- QNAP NodePorts already in use: `61407, 61432, 61800, 61801, 61883, 61884, 61900, 61903`. This plan claims `61081` (kube-state-metrics) and `61100` (node-exporter) — verified free against the live cluster on 2026-08-06.
- The QNAP box is physically powered off 00:30–08:45 local daily (existing `nas-powered-off` Grafana mute timing in `k8s/grafana-alerts.yaml`). Any new beehive-side target reporting `up == 0` in that window is expected, not a bug — do not add alerting or paging for it.
- No new Prometheus/Alertmanager/Grafana alert rules in this plan — this is a passive display, not a new paging path (see spec's "Explicitly out of scope").
- Grafana admin credentials are never committed to git (existing `grafana-admin-credentials` Secret pattern in `k8s/monitoring-values.yaml:21-46`) — nothing in this plan changes that; the kiosk uses anonymous Viewer access instead, not stored admin creds.
- Per this user's global instructions, the assistant does not run `git add`/`git commit`/`git push` — every task ends with a "stage for the user to commit" step, not an actual commit.
- Pi 3 tasks (5 and 6) produce a runbook only. No SSH access to the device from this environment — the human runs those commands themselves at the physical device or their own SSH session.

---

### Task 1: QNAP-side kube-state-metrics + node-exporter

**Files:**
- Create: `k8s/qnap-kube-state-metrics-values.yaml`
- Create: `k8s/qnap-node-exporter-values.yaml`
- Modify: `k8s/PORT-MAPPINGS.md`
- Modify: `.claude/skills/k8s-helm/SKILL.md` (QNAP NAS section note)

**Interfaces:**
- Produces: two live HTTP metrics endpoints Task 2 depends on — `http://192.168.0.150:61081/metrics` (kube-state-metrics) and `http://192.168.0.150:61100/metrics` (node-exporter), both unauthenticated Prometheus exposition format.

- [ ] **Step 1: Confirm the gap**

Run: `kubectl --context default get ns monitoring`
Expected: `Error from server (NotFound): namespaces "monitoring" not found` — confirms nothing is deployed yet.

- [ ] **Step 2: Add the Helm repo (idempotent if already present)**

```bash
helm repo add prometheus-community https://prometheus-community.github.io/helm-charts
helm repo update
```

- [ ] **Step 3: Create the values files**

Create `k8s/qnap-kube-state-metrics-values.yaml`:

```yaml
# kube-state-metrics on the QNAP/beehive cluster — scraped cross-cluster by
# the single Prometheus on rpi5-server (see additionalScrapeConfigs in
# k8s/monitoring-values.yaml). No local Prometheus/Grafana on this cluster.
service:
  type: NodePort
  nodePort: 61081
resources:
  requests:
    cpu: 10m
    memory: 32Mi
  limits:
    cpu: 50m
    memory: 64Mi
```

Create `k8s/qnap-node-exporter-values.yaml`:

```yaml
# node-exporter on the QNAP/beehive cluster — scraped cross-cluster by
# the single Prometheus on rpi5-server (see additionalScrapeConfigs in
# k8s/monitoring-values.yaml). No local Prometheus/Grafana on this cluster.
service:
  type: NodePort
  nodePort: 61100
resources:
  requests:
    cpu: 10m
    memory: 16Mi
  limits:
    cpu: 50m
    memory: 32Mi
```

- [ ] **Step 4: Create the namespace and install both charts**

```bash
kubectl --context default create namespace monitoring
helm install ksm prometheus-community/kube-state-metrics \
  --kube-context default --namespace monitoring \
  --values k8s/qnap-kube-state-metrics-values.yaml
helm install node-exporter prometheus-community/prometheus-node-exporter \
  --kube-context default --namespace monitoring \
  --values k8s/qnap-node-exporter-values.yaml
```

- [ ] **Step 5: Verify both are running and reachable**

```bash
kubectl --context default -n monitoring get pods
```
Expected: both pods `Running`/`1/1`.

```bash
curl -s http://192.168.0.150:61081/metrics | head -5
curl -s http://192.168.0.150:61100/metrics | head -5
```
Expected: Prometheus exposition-format text (lines starting `# HELP` / `# TYPE`) from both, not connection errors.

- [ ] **Step 6: Update `k8s/PORT-MAPPINGS.md`**

Add two rows to the existing table:

```markdown
| kube-state-metrics (beehive) |                  | `8080`        | `61081`   | `beehive`     |
| node-exporter (beehive)      |                  | `9100`        | `61100`   | `beehive`     |
```

- [ ] **Step 7: Update `.claude/skills/k8s-helm/SKILL.md`**

Add a line after the existing QNAP NAS table (near the `db-dr-sync` CronJob note), matching the style of the existing rpi5-server `monitoring` namespace note:

```markdown
`monitoring` namespace on QNAP (`default` context): `kube-state-metrics` NodePort 61081, `node-exporter` NodePort 61100 — scraped cross-cluster by rpi5-server's Prometheus (see
`additionalScrapeConfigs` in `k8s/monitoring-values.yaml`). No local Prometheus/Grafana on this cluster; both report `up == 0` during the 00:30–08:45 local NAS power-off window, which is expected.
```

- [ ] **Step 8: Stage for commit**

```bash
git status
git add k8s/qnap-kube-state-metrics-values.yaml k8s/qnap-node-exporter-values.yaml k8s/PORT-MAPPINGS.md .claude/skills/k8s-helm/SKILL.md
```
Leave the commit itself to the user.

---

### Task 2: Wire beehive metrics into the existing Prometheus

**Files:**
- Modify: `k8s/monitoring-values.yaml:87-107` (the `additionalScrapeConfigs` block)

**Interfaces:**
- Consumes: the two endpoints Task 1 produced (`192.168.0.150:61081`, `192.168.0.150:61100`).
- Produces: two new Prometheus jobs, `beehive-kube-state-metrics` and `beehive-node-exporter`, that Task 4's dashboard queries by name.

- [ ] **Step 1: Confirm the gap**

```bash
curl -s 'http://192.168.0.219:30808/api/v1/label/job/values' | grep beehive
```
Expected: no output — the jobs don't exist yet.

- [ ] **Step 2: Add the two scrape jobs**

In `k8s/monitoring-values.yaml`, inside `prometheus.prometheusSpec.additionalScrapeConfigs`, immediately after the existing `garage-health` job (after line 107, `- 192.168.0.150:61903`), add:

```yaml
      # kube-state-metrics/node-exporter on beehive — no local Prometheus there,
      # so these are reached the same cross-cluster way as garage-health above.
      # Unlike Garage's admin API, neither carries a bearer token: this matches
      # how rpi5-server's own kube-state-metrics/node-exporter are already
      # trusted LAN-wide with no gate in front of them.
      #
      # Both report up == 0 during 00:30-08:45 local — the QNAP box is powered
      # off then (see the nas-powered-off mute timing in k8s/grafana-alerts.yaml).
      # That is expected, not a fault.
      - job_name: beehive-kube-state-metrics
        metrics_path: /metrics
        scrape_interval: 60s
        static_configs:
          - targets:
              - 192.168.0.150:61081
      - job_name: beehive-node-exporter
        metrics_path: /metrics
        scrape_interval: 60s
        static_configs:
          - targets:
              - 192.168.0.150:61100
```

- [ ] **Step 3: Apply via helm upgrade**

```bash
helm upgrade monitoring prometheus-community/kube-prometheus-stack \
  --namespace monitoring \
  --values k8s/monitoring-values.yaml
kubectl -n monitoring rollout status statefulset/prometheus-monitoring-kube-prometheus-prometheus
```

- [ ] **Step 4: Verify the jobs are up**

```bash
curl -s 'http://192.168.0.219:30808/api/v1/label/job/values' | grep beehive
```
Expected: `"beehive-kube-state-metrics"` and `"beehive-node-exporter"` both present.

```bash
curl -s 'http://192.168.0.219:30808/api/v1/query?query=up%7Bjob%3D~%22beehive.%2B%22%7D'
```
Expected: both series present with `"value":[...,"1"]` (run this outside the 00:30–08:45 local window, or a `0` there is correct, not a failure).

- [ ] **Step 5: Stage for commit**

```bash
git status
git add k8s/monitoring-values.yaml
```
Leave the commit itself to the user.

---

### Task 3: Enable Grafana anonymous Viewer access

**Files:**
- Modify: `k8s/monitoring-values.yaml:55-65` (the existing `grafana.ini` block)

**Interfaces:**
- Produces: unauthenticated, read-only Grafana access on port 30807, which Task 5's Chromium kiosk depends on (no credentials to configure on the Pi 3).

- [ ] **Step 1: Confirm the gap**

```bash
curl -s -o /dev/null -w '%{http_code}\n' http://192.168.0.219:30807/api/org
```
Expected: `401` — anonymous access is not yet enabled.

- [ ] **Step 2: Add the anonymous auth block**

In `k8s/monitoring-values.yaml`, inside the existing `grafana.ini` map (lines 55-65), add an `auth.anonymous` section alongside the existing `server`/`smtp` sections:

```yaml
  grafana.ini:
    server:
      root_url: "http://192.168.0.219:30807"
    smtp:
      enabled: true
      host: "${SMTP_HOST}"
      user: "${SMTP_USER}"
      password: "${SMTP_PASSWORD}"
      from_address: "${SMTP_FROM}"
      from_name: "IoT Grafana"
      startTLS_policy: NoStartTLS
    # Anonymous, Viewer-only access for the Pi 3 kiosk display (see
    # docs/superpowers/specs/2026-08-06-monitoring-kiosk-design.md). Viewer
    # role cannot edit dashboards, alert rules, or data sources — this is a
    # read-only hole in an otherwise LAN-trusted setup, consistent with how
    # Mosquitto's anonymous listener and the unauthenticated node-exporter/
    # kube-state-metrics endpoints are already trusted LAN-wide.
    auth.anonymous:
      enabled: true
      org_role: Viewer
```

- [ ] **Step 3: Apply via helm upgrade**

```bash
helm upgrade monitoring prometheus-community/kube-prometheus-stack \
  --namespace monitoring \
  --values k8s/monitoring-values.yaml
kubectl -n monitoring rollout status deployment/monitoring-grafana
```

- [ ] **Step 4: Verify anonymous access works and is read-only**

```bash
curl -s http://192.168.0.219:30807/api/org
```
Expected: `200` with JSON org info (not a `401`).

```bash
curl -s -o /dev/null -w '%{http_code}\n' -X POST http://192.168.0.219:30807/api/dashboards/db \
  -H 'Content-Type: application/json' -d '{"dashboard":{"title":"should-not-be-allowed"}}'
```
Expected: `401` or `403` — an anonymous Viewer session cannot create/edit dashboards.

- [ ] **Step 5: Stage for commit**

```bash
git status
git add k8s/monitoring-values.yaml
```
Leave the commit itself to the user (note: Task 2 also modifies this same file — if both are still uncommitted, this `git add` is a no-op repeat, which is fine).

---

### Task 4: "Kiosk Overview" Grafana dashboard, provisioned as code

**Files:**
- Create: `k8s/grafana-dashboards.yaml`
- Modify: `k8s/MONITORING.md` (document the new dashboard)

**Interfaces:**
- Consumes: the `beehive-kube-state-metrics`/`beehive-node-exporter` job names from Task 2, the `GarageDown`/`ArchiverStale`/`ArchiverRunFailed`/`FibaroBridgeStale` alert names already defined in `k8s/prometheus-rules.yaml`, and the `prometheus` datasource uid already provisioned by the existing `monitoring-kube-prometheus-grafana-datasource` ConfigMap.
- Produces: a dashboard reachable at `/d/kiosk-overview/kiosk-overview` on the existing Grafana, which Task 5's Chromium kiosk points at.

- [ ] **Step 1: Confirm the gap**

```bash
curl -s http://192.168.0.219:30807/api/dashboards/uid/kiosk-overview
```
Expected: `{"message":"Dashboard not found"}` — doesn't exist yet.

- [ ] **Step 2: Create `k8s/grafana-dashboards.yaml`**

```yaml
# Dashboards provisioned as code, loaded by the existing Grafana sidecar
# (sidecar.dashboards.enabled: true in k8s/monitoring-values.yaml) via the
# grafana_dashboard: "1" label — same mechanism k8s/grafana-alerts.yaml uses
# for alert rules via grafana_alert: "1", applied here to dashboards instead
# of hand-importing through the UI.
apiVersion: v1
kind: ConfigMap
metadata:
  name: grafana-kiosk-dashboard
  namespace: monitoring
  labels:
    grafana_dashboard: "1"
data:
  kiosk-overview.json: |
    {
      "annotations": { "list": [] },
      "editable": true,
      "fiscalYearStartMonth": 0,
      "graphTooltip": 0,
      "id": null,
      "links": [],
      "liveNow": false,
      "panels": [
        {
          "id": 1,
          "type": "stat",
          "title": "rpi5-server Node",
          "gridPos": { "h": 4, "w": 12, "x": 0, "y": 0 },
          "datasource": { "type": "prometheus", "uid": "prometheus" },
          "targets": [
            { "refId": "A", "instant": true, "expr": "sum(kube_node_status_condition{condition=\"Ready\", status=\"true\", job=\"kube-state-metrics\"})" }
          ],
          "fieldConfig": {
            "defaults": {
              "mappings": [ { "type": "value", "options": { "0": { "text": "DOWN" }, "1": { "text": "READY" } } } ],
              "thresholds": { "mode": "absolute", "steps": [ { "color": "red", "value": null }, { "color": "green", "value": 1 } ] },
              "color": { "mode": "thresholds" }
            },
            "overrides": []
          },
          "options": { "reduceOptions": { "calcs": ["lastNotNull"], "fields": "", "values": false }, "textMode": "value_and_name", "colorMode": "background", "graphMode": "none", "justifyMode": "auto", "orientation": "auto" }
        },
        {
          "id": 2,
          "type": "stat",
          "title": "beehive Node",
          "gridPos": { "h": 4, "w": 12, "x": 12, "y": 0 },
          "datasource": { "type": "prometheus", "uid": "prometheus" },
          "targets": [
            { "refId": "A", "instant": true, "expr": "sum(kube_node_status_condition{condition=\"Ready\", status=\"true\", job=\"beehive-kube-state-metrics\"})" }
          ],
          "fieldConfig": {
            "defaults": {
              "mappings": [ { "type": "value", "options": { "0": { "text": "DOWN" }, "1": { "text": "READY" } } } ],
              "thresholds": { "mode": "absolute", "steps": [ { "color": "red", "value": null }, { "color": "green", "value": 1 } ] },
              "color": { "mode": "thresholds" }
            },
            "overrides": []
          },
          "options": { "reduceOptions": { "calcs": ["lastNotNull"], "fields": "", "values": false }, "textMode": "value_and_name", "colorMode": "background", "graphMode": "none", "justifyMode": "auto", "orientation": "auto" }
        },
        {
          "id": 3,
          "type": "table",
          "title": "Unhealthy Pods",
          "gridPos": { "h": 8, "w": 12, "x": 0, "y": 4 },
          "datasource": { "type": "prometheus", "uid": "prometheus" },
          "targets": [
            { "refId": "A", "instant": true, "format": "table", "expr": "kube_pod_status_phase{phase!~\"Running|Succeeded\"} == 1" }
          ],
          "transformations": [
            {
              "id": "organize",
              "options": {
                "excludeByName": { "Time": true, "__name__": true, "Value": true, "container": true, "uid": true },
                "renameByName": { "job": "cluster" }
              }
            }
          ],
          "fieldConfig": {
            "defaults": {},
            "overrides": [
              {
                "matcher": { "id": "byName", "options": "cluster" },
                "properties": [
                  { "id": "mappings", "value": [ { "type": "value", "options": { "kube-state-metrics": { "text": "rpi5-server" }, "beehive-kube-state-metrics": { "text": "beehive" } } } ] }
                ]
              }
            ]
          },
          "options": { "showHeader": true }
        },
        {
          "id": 4,
          "type": "table",
          "title": "Pod Restarts (last 1h)",
          "gridPos": { "h": 8, "w": 12, "x": 12, "y": 4 },
          "datasource": { "type": "prometheus", "uid": "prometheus" },
          "targets": [
            { "refId": "A", "instant": true, "format": "table", "expr": "increase(kube_pod_container_status_restarts_total{job=~\"kube-state-metrics|beehive-kube-state-metrics\"}[1h]) > 0" }
          ],
          "transformations": [
            {
              "id": "organize",
              "options": {
                "excludeByName": { "Time": true, "__name__": true, "uid": true },
                "renameByName": { "job": "cluster", "Value": "restarts (1h)" }
              }
            }
          ],
          "fieldConfig": {
            "defaults": {},
            "overrides": [
              {
                "matcher": { "id": "byName", "options": "cluster" },
                "properties": [
                  { "id": "mappings", "value": [ { "type": "value", "options": { "kube-state-metrics": { "text": "rpi5-server" }, "beehive-kube-state-metrics": { "text": "beehive" } } } ] }
                ]
              }
            ]
          },
          "options": { "showHeader": true }
        },
        {
          "id": 5,
          "type": "stat",
          "title": "Cold Storage",
          "gridPos": { "h": 4, "w": 6, "x": 0, "y": 12 },
          "datasource": { "type": "prometheus", "uid": "prometheus" },
          "targets": [ { "refId": "A", "instant": true, "expr": "sum(ALERTS{alertname=\"GarageDown\", alertstate=\"firing\"}) or vector(0)" } ],
          "fieldConfig": {
            "defaults": {
              "mappings": [ { "type": "value", "options": { "0": { "text": "OK" }, "1": { "text": "DOWN" } } } ],
              "thresholds": { "mode": "absolute", "steps": [ { "color": "green", "value": null }, { "color": "red", "value": 1 } ] },
              "color": { "mode": "thresholds" }
            },
            "overrides": []
          },
          "options": { "reduceOptions": { "calcs": ["lastNotNull"], "fields": "", "values": false }, "textMode": "value_and_name", "colorMode": "background", "graphMode": "none", "justifyMode": "auto", "orientation": "auto" }
        },
        {
          "id": 6,
          "type": "stat",
          "title": "Archiver Stale",
          "gridPos": { "h": 4, "w": 6, "x": 6, "y": 12 },
          "datasource": { "type": "prometheus", "uid": "prometheus" },
          "targets": [ { "refId": "A", "instant": true, "expr": "sum(ALERTS{alertname=\"ArchiverStale\", alertstate=\"firing\"}) or vector(0)" } ],
          "fieldConfig": {
            "defaults": {
              "mappings": [ { "type": "value", "options": { "0": { "text": "OK" }, "1": { "text": "STALE" } } } ],
              "thresholds": { "mode": "absolute", "steps": [ { "color": "green", "value": null }, { "color": "red", "value": 1 } ] },
              "color": { "mode": "thresholds" }
            },
            "overrides": []
          },
          "options": { "reduceOptions": { "calcs": ["lastNotNull"], "fields": "", "values": false }, "textMode": "value_and_name", "colorMode": "background", "graphMode": "none", "justifyMode": "auto", "orientation": "auto" }
        },
        {
          "id": 7,
          "type": "stat",
          "title": "Archiver Run Failed",
          "gridPos": { "h": 4, "w": 6, "x": 12, "y": 12 },
          "datasource": { "type": "prometheus", "uid": "prometheus" },
          "targets": [ { "refId": "A", "instant": true, "expr": "sum(ALERTS{alertname=\"ArchiverRunFailed\", alertstate=\"firing\"}) or vector(0)" } ],
          "fieldConfig": {
            "defaults": {
              "mappings": [ { "type": "value", "options": { "0": { "text": "OK" }, "1": { "text": "FAILED" } } } ],
              "thresholds": { "mode": "absolute", "steps": [ { "color": "green", "value": null }, { "color": "red", "value": 1 } ] },
              "color": { "mode": "thresholds" }
            },
            "overrides": []
          },
          "options": { "reduceOptions": { "calcs": ["lastNotNull"], "fields": "", "values": false }, "textMode": "value_and_name", "colorMode": "background", "graphMode": "none", "justifyMode": "auto", "orientation": "auto" }
        },
        {
          "id": 8,
          "type": "stat",
          "title": "Fibaro Bridge Stale",
          "gridPos": { "h": 4, "w": 6, "x": 18, "y": 12 },
          "datasource": { "type": "prometheus", "uid": "prometheus" },
          "targets": [ { "refId": "A", "instant": true, "expr": "sum(ALERTS{alertname=\"FibaroBridgeStale\", alertstate=\"firing\"}) or vector(0)" } ],
          "fieldConfig": {
            "defaults": {
              "mappings": [ { "type": "value", "options": { "0": { "text": "OK" }, "1": { "text": "STALE" } } } ],
              "thresholds": { "mode": "absolute", "steps": [ { "color": "green", "value": null }, { "color": "red", "value": 1 } ] },
              "color": { "mode": "thresholds" }
            },
            "overrides": []
          },
          "options": { "reduceOptions": { "calcs": ["lastNotNull"], "fields": "", "values": false }, "textMode": "value_and_name", "colorMode": "background", "graphMode": "none", "justifyMode": "auto", "orientation": "auto" }
        }
      ],
      "refresh": "30s",
      "schemaVersion": 39,
      "tags": ["kiosk"],
      "templating": { "list": [] },
      "time": { "from": "now-15m", "to": "now" },
      "timepicker": {},
      "timezone": "browser",
      "title": "Kiosk Overview",
      "uid": "kiosk-overview",
      "version": 1
    }
```

- [ ] **Step 3: Validate the JSON before applying**

```bash
python3 -c "import yaml,json; d=yaml.safe_load(open('k8s/grafana-dashboards.yaml')); json.loads(d['data']['kiosk-overview.json']); print('valid')"
```
Expected: `valid` (catches YAML indentation or JSON syntax mistakes before they hit the sidecar).

- [ ] **Step 4: Apply and let the sidecar pick it up**

```bash
kubectl apply -f k8s/grafana-dashboards.yaml
kubectl -n monitoring logs deploy/monitoring-grafana -c grafana-sc-dashboard --tail=20
```
Expected: a log line showing the sidecar wrote `kiosk-overview.json`.

- [ ] **Step 5: Verify the dashboard renders with real data**

```bash
curl -s http://192.168.0.219:30807/api/dashboards/uid/kiosk-overview | python3 -m json.tool | head -20
```
Expected: `200` with the dashboard JSON (title `"Kiosk Overview"`), not a 404.

Then open `http://192.168.0.219:30807/d/kiosk-overview/kiosk-overview` in a browser and confirm: both node stat tiles show real Ready/Down state, the pod tables are empty (healthy) or show real unhealthy pods, and the four alert tiles show `OK` (assuming the platform is currently healthy — cross-check one against `kubectl -n iot get pods` for a service you know is up).

- [ ] **Step 6: Document the dashboard in `k8s/MONITORING.md`**

Add a new section after "## Recommended Dashboards":

```markdown
## Kiosk Overview Dashboard

`k8s/grafana-dashboards.yaml` provisions a compact dashboard (`kiosk-overview`, sized
for an 800×480 touch panel) combining both clusters' node/pod health with the existing
platform alerts. It is not hand-imported like the dashboards above — it's a ConfigMap
picked up by the same `sidecar.dashboards.enabled` sidecar. See
`docs/superpowers/specs/2026-08-06-monitoring-kiosk-design.md` and
`pi3-kiosk/README.md` for the wall-display device this feeds.
```

- [ ] **Step 7: Stage for commit**

```bash
git status
git add k8s/grafana-dashboards.yaml k8s/MONITORING.md
```
Leave the commit itself to the user.

---

### Task 5: Pi 3 kiosk display — runbook + config files

**Files:**
- Create: `pi3-kiosk/kiosk.service`
- Create: `pi3-kiosk/xinitrc`
- Create: `pi3-kiosk/README.md`

**Interfaces:**
- Consumes: the dashboard URL from Task 4 (`http://192.168.0.219:30807/d/kiosk-overview/kiosk-overview`), which requires Task 3 (anonymous access) to be live before the kiosk can load it with no login.

- [ ] **Step 1: Create `pi3-kiosk/xinitrc`**

```sh
#!/bin/sh
# Runs as the `kiosk` user's ~/.xinitrc, launched by kiosk.service via `startx`.
xset s off
xset s noblank
xset -dpms
unclutter -idle 0.5 -root &
openbox-session &
exec chromium-browser \
  --kiosk \
  --noerrdialogs \
  --disable-infobars \
  --no-first-run \
  --disable-session-crashed-bubble \
  --overscroll-history-navigation=0 \
  --check-for-update-interval=31536000 \
  http://192.168.0.219:30807/d/kiosk-overview/kiosk-overview
```

- [ ] **Step 2: Create `pi3-kiosk/kiosk.service`**

```ini
[Unit]
Description=Grafana kiosk display
After=network-online.target
Wants=network-online.target

[Service]
User=kiosk
Group=kiosk
PAMName=login
TTYPath=/dev/tty1
StandardInput=tty
StandardOutput=journal
StandardError=journal
Restart=always
RestartSec=3
ExecStart=/usr/bin/startx -- -nocursor

[Install]
WantedBy=multi-user.target
```

- [ ] **Step 3: Create `pi3-kiosk/README.md`** (the runbook)

```markdown
# Pi 3 Monitoring Kiosk

A dedicated Raspberry Pi 3 Model B v2 + 7" touchscreen, running nothing but a
full-screen Chromium pointed at the "Kiosk Overview" Grafana dashboard
(`http://192.168.0.219:30807/d/kiosk-overview/kiosk-overview`). See
`docs/superpowers/specs/2026-08-06-monitoring-kiosk-design.md` for the full
design and rationale.

**Prerequisite:** Tasks 1-4 of `docs/superpowers/plans/2026-08-06-monitoring-kiosk.md`
must be deployed first (beehive exporters, Prometheus scrape config, Grafana
anonymous access, the dashboard itself) — this device only consumes them.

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

If `chromium-browser` is not found, use `chromium` instead — the package name
has varied across Raspberry Pi OS releases; check with
`apt-cache search chromium`.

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

## 5. Install the xinitrc and systemd service

From your machine, copy this repo's files onto the Pi (replace `kiosk.local`
with the Pi's actual hostname/IP):

```bash
scp pi3-kiosk/xinitrc kiosk@kiosk.local:/home/kiosk/.xinitrc
scp pi3-kiosk/kiosk.service kiosk@kiosk.local:/tmp/kiosk.service
```

Then on the Pi:

```bash
chmod +x /home/kiosk/.xinitrc
sudo mv /tmp/kiosk.service /etc/systemd/system/kiosk.service
sudo systemctl daemon-reload
sudo systemctl enable --now kiosk.service
```

## 6. Verify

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

See `pi3-kiosk/kiosk-reboot.service` / `pi3-kiosk/kiosk-reboot.timer` and the
"Nightly reboot" section below — added in a separate pass, install
instructions there.
```

- [ ] **Step 4: Stage for commit**

```bash
git status
git add pi3-kiosk/kiosk.service pi3-kiosk/xinitrc pi3-kiosk/README.md
```
Leave the commit itself to the user.

---

### Task 6: Nightly reboot inside the NAS power-off window

**Files:**
- Create: `pi3-kiosk/kiosk-reboot.service`
- Create: `pi3-kiosk/kiosk-reboot.timer`
- Modify: `pi3-kiosk/README.md` (fill in the "Nightly reboot" section from Task 5)

**Interfaces:**
- Consumes: nothing from earlier tasks (independent of the kiosk display itself — this is Pi-level maintenance).

- [ ] **Step 1: Create `pi3-kiosk/kiosk-reboot.service`**

```ini
[Unit]
Description=Reboot the kiosk (nightly maintenance)

[Service]
Type=oneshot
ExecStart=/usr/sbin/reboot
```

- [ ] **Step 2: Create `pi3-kiosk/kiosk-reboot.timer`**

```ini
[Unit]
Description=Nightly kiosk reboot, timed inside the NAS's existing 00:30-08:45 local power-off window

[Timer]
OnCalendar=*-*-* 02:00:00
Persistent=true

[Install]
WantedBy=timers.target
```

`OnCalendar` uses the system's local timezone, which is why Task 5, Step 1
sets the Pi's timezone during imaging — 02:00 must mean 02:00 local, not UTC,
to land inside the window documented in
`docs/superpowers/specs/2026-08-06-monitoring-kiosk-design.md`.

- [ ] **Step 3: Replace the "Nightly reboot" section in `pi3-kiosk/README.md`**

Replace the placeholder paragraph added in Task 5 with:

```markdown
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
```

- [ ] **Step 4: Stage for commit**

```bash
git status
git add pi3-kiosk/kiosk-reboot.service pi3-kiosk/kiosk-reboot.timer pi3-kiosk/README.md
```
Leave the commit itself to the user.

---

## After all tasks: overnight check

Once Task 6 is deployed and running for at least one full night, confirm (per
the spec's testing plan): the beehive panels correctly show down during
00:30–08:45 local (expected), the 02:00 reboot happened
(`journalctl -u kiosk-reboot.service --since -1d` shows one run), and the
kiosk dashboard is back on screen unattended afterward.
