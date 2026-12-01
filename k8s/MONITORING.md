# Lightweight Prometheus + Grafana on RPi 5

Monitoring stack for the k3s cluster running on Raspberry Pi 5 (ARM64, 4–8 GB RAM).
Uses the `kube-prometheus-stack` Helm chart with aggressive resource tuning — disables
alertmanager, pushgateway, and most exporters to keep footprint minimal.

## NodePort Assignments

| Service    | NodePort |
|------------|----------|
| Grafana    | 30807    |
| Prometheus | 30808    |

(Existing services use 30800–30806 and 61900–61901.)

---

## Prerequisites

- k3s running on RPi 5 (ARM64)
- `kubectl` configured and pointing at the cluster
- Helm 3 installed (see below if not)

### Install Helm (if not present)

```bash
curl https://raw.githubusercontent.com/helm/helm/main/scripts/get-helm-3 | bash
```

---

## Installation

### 1. Add Helm repos

```bash
helm repo add prometheus-community https://prometheus-community.github.io/helm-charts
helm repo update
```

### 2. Create the monitoring namespace

```bash
kubectl create namespace monitoring
```

### 3. Create the values file

Save the following as `k8s/monitoring-values.yaml`:

```yaml
# ------------------------------------------------------------------
# kube-prometheus-stack — lightweight config for RPi 5 (ARM64)
# ------------------------------------------------------------------

# --- Disable components we don't need ---
alertmanager:
  enabled: false

grafana:
  enabled: true
  resources:
    requests:
      cpu: 50m
      memory: 128Mi
    limits:
      cpu: 200m
      memory: 256Mi
  service:
    type: NodePort
    nodePort: 30807
  adminPassword: "admin"          # change after first login
  persistence:
    enabled: true
    size: 1Gi
  sidecar:
    dashboards:
      enabled: true
    datasources:
      enabled: true

prometheus:
  prometheusSpec:
    retention: 7d
    retentionSize: "2GB"
    resources:
      requests:
        cpu: 100m
        memory: 256Mi
      limits:
        cpu: 500m
        memory: 512Mi
    storageSpec:
      volumeClaimTemplate:
        spec:
          accessModes: ["ReadWriteOnce"]
          resources:
            requests:
              storage: 5Gi
    # Scrape less frequently to save CPU
    scrapeInterval: 60s
    evaluationInterval: 60s
  service:
    type: NodePort
    nodePort: 30808

# --- Lightweight exporters ---
kubeStateMetrics:
  enabled: true

kube-state-metrics:
  resources:
    requests:
      cpu: 10m
      memory: 32Mi
    limits:
      cpu: 50m
      memory: 64Mi

prometheus-node-exporter:
  resources:
    requests:
      cpu: 10m
      memory: 16Mi
    limits:
      cpu: 50m
      memory: 32Mi

prometheusOperator:
  resources:
    requests:
      cpu: 50m
      memory: 64Mi
    limits:
      cpu: 100m
      memory: 128Mi
  # Disable admission webhooks to reduce resource usage
  admissionWebhooks:
    enabled: false

# --- Disable built-in Grafana dashboards we don't need ---
defaultRules:
  create: true
  rules:
    alertmanager: false
    etcd: false
    kubeProxy: false

# --- Disable etcd and kube-proxy monitoring (not exposed in k3s by default) ---
kubeEtcd:
  enabled: false
kubeProxy:
  enabled: false
kubeControllerManager:
  enabled: false
kubeScheduler:
  enabled: false
```

### 4. Install the stack

```bash
helm install monitoring prometheus-community/kube-prometheus-stack \
  --namespace monitoring \
  --values k8s/monitoring-values.yaml
```

Wait for pods to be ready:

```bash
kubectl -n monitoring get pods -w
```

---

## Accessing the UIs

### Grafana

```
http://<rpi-ip>:30807
```

Default credentials: `admin` / `admin` (change on first login).

### Prometheus

```
http://<rpi-ip>:30808
```

---

## Recommended Dashboards

Import these from [grafana.com/dashboards](https://grafana.com/grafana/dashboards/) via
**Dashboards → New → Import** and entering the dashboard ID:

| Dashboard                            | ID    | Description                       |
|--------------------------------------|-------|-----------------------------------|
| Kubernetes cluster monitoring        | 315   | Cluster-wide CPU, memory, network |
| Node Exporter Full                   | 1860  | Detailed RPi 5 host metrics       |
| K8s Deployment Statefulset DaemonSet | 8588  | Per-workload resource usage       |
| CoreDNS                              | 15038 | DNS metrics (k3s uses CoreDNS)    |

---

## Kiosk Overview Dashboard

`k8s/grafana-dashboards.yaml` provisions a compact dashboard (`kiosk-overview`, sized
for an 800×480 touch panel) combining both clusters' node/pod health with the existing
platform alerts. It is not hand-imported like the dashboards above — it's a ConfigMap
picked up by the same `sidecar.dashboards.enabled` sidecar. See
`docs/superpowers/specs/2026-08-06-monitoring-kiosk-design.md` and
`pi3-kiosk/README.md` for the wall-display device this feeds.

---

## Monitor IoT Services

To scrape custom metrics from IoT services (e.g. the FastAPI `/health` endpoint or
future Prometheus endpoints), create a `ServiceMonitor` file `k8s/service-monitor.yaml`:

```yaml
apiVersion: monitoring.coreos.com/v1
kind: ServiceMonitor
metadata:
  name: iot-api
  namespace: monitoring
  labels:
    release: monitoring    # must match Helm release name
spec:
  namespaceSelector:
    matchNames:
      - iot
  selector:
    matchLabels:
      app: api             # must match the Service label in k8s/api.yaml
  endpoints:
    - port: http           # must match the port name in the Service
      interval: 60s
      path: /metrics       # requires a /metrics endpoint in the API
```

Apply the file with `kubectl apply -f k8s/service-monitor.yaml`

To add a `/metrics` endpoint to the FastAPI service, install
[prometheus-fastapi-instrumentator](https://github.com/trallnag/prometheus-fastapi-instrumentator):

```bash
# In api/requirements.txt, add:
prometheus-fastapi-instrumentator

# In api/app/main.py, add:
from prometheus_fastapi_instrumentator import Instrumentator
# after app creation:
Instrumentator().instrument(app).expose(app)
```

This gives you request count, latency histograms, and in-progress requests out of the box.

---

## Resource Summary

Total resource footprint of the monitoring stack:

| Component              | CPU request | Memory request | CPU limit | Memory limit |
|------------------------|-------------|----------------|-----------|--------------|
| Prometheus             | 100m        | 256Mi          | 500m      | 512Mi        |
| Grafana                | 50m         | 128Mi          | 200m      | 256Mi        |
| Prometheus Operator    | 50m         | 64Mi           | 100m      | 128Mi        |
| kube-state-metrics     | 10m         | 32Mi           | 50m       | 64Mi         |
| node-exporter          | 10m         | 16Mi           | 50m       | 32Mi         |
| **Total**              | **220m**    | **496Mi**      | **900m**  | **992Mi**    |

This fits comfortably on an RPi 5 alongside the existing IoT services.

---

## Upgrading

```bash
helm repo update
helm upgrade monitoring prometheus-community/kube-prometheus-stack \
  --namespace monitoring \
  --values k8s/monitoring-values.yaml
```

---

## Uninstall

```bash
helm uninstall monitoring --namespace monitoring
kubectl delete namespace monitoring

# CRDs are not removed by Helm — delete manually if desired:
kubectl delete crd alertmanagerconfigs.monitoring.coreos.com
kubectl delete crd alertmanagers.monitoring.coreos.com
kubectl delete crd podmonitors.monitoring.coreos.com
kubectl delete crd probes.monitoring.coreos.com
kubectl delete crd prometheusagents.monitoring.coreos.com
kubectl delete crd prometheuses.monitoring.coreos.com
kubectl delete crd prometheusrules.monitoring.coreos.com
kubectl delete crd scrapeconfigs.monitoring.coreos.com
kubectl delete crd servicemonitors.monitoring.coreos.com
kubectl delete crd thanosrulers.monitoring.coreos.com
```

To also clean up the persistent volumes:

```bash
kubectl -n monitoring delete pvc --all
```

---

## Troubleshooting

**Pods stuck in Pending** — Check if the PVCs can be bound. k3s uses the `local-path`
provisioner by default, which should work on the RPi:

```bash
kubectl -n monitoring get pvc
kubectl -n monitoring describe pvc <pvc-name>
```

**Prometheus OOMKilled** — Increase memory limits in the values file. With 7d retention
and a small cluster, 512Mi should be sufficient, but if you add many scrape targets,
bump to 768Mi or 1Gi.

**Grafana not loading dashboards** — Verify the sidecar is running:

```bash
kubectl -n monitoring logs deploy/monitoring-grafana -c grafana-sc-dashboard
```

**ARM64 image issues** — The `kube-prometheus-stack` chart uses multi-arch images by
default. If you encounter image pull errors, verify the image supports `linux/arm64`.
