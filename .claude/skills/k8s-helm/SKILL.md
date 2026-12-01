---
name: k8s-helm
description: Use when working with Kubernetes or Helm for the iot-sensor-platform project - deploying or debugging pods/services, checking logs/status, picking a kubectl context, looking up a NodePort or ClusterIP, or doing anything involving the Pi 5 cluster, the QNAP/NAS cluster, `just` deploy recipes, or cross-cluster (Garage/DB-DR) operations. Also use when the user says "the cluster", "the pod is crashlooping", "what port is X on", or names any service (api, ingester, archiver, mosquitto, timescaledb, midea-bridge, weather-bridge, tado-local, llm-analyst, ml-analyst, dashboard, garage, monitoring, grafana, prometheus).
---

# Kubernetes & Helm — iot-sensor-platform

## The one rule that beats any static reference

**Two separate k3s clusters, not a server+worker pair.** Independent API servers, independent `iot` namespaces, and several *same-named* services (`api`, `timescaledb`, `mosquitto`, `midea-bridge`,
`tado-local`) exist on **both** clusters at **different** NodePorts. The current `kubectl` context is `rpi5-server` by default — an apply or query aimed at the wrong cluster looks plausible right up
until a port or secret fails. **Always pass `--context default` for NAS/cold-storage/DR work.** Verify live state with `kubectl config get-contexts` / `kubectl get svc -A` rather than trusting a stale
mental model — this file is a snapshot as of 2026-08-05 and drifts as services are added.

## Cluster reference

|                   | Pi 5 (`rpi5-server`)                                  | QNAP NAS (`default`)                                       |
|-------------------|-------------------------------------------------------|------------------------------------------------------------|
| `kubectl` context | `rpi5-server` **(current by default)**                | `default`                                                  |
| API server        | `https://192.168.0.219:6443`                          | `https://192.168.0.150:6443`                               |
| Node name         | `rpi5-server`                                         | `qnap-k3s-q186b09436`                                      |
| k3s version       | v1.34.5                                               | v1.21.1                                                    |
| NodePort range    | stock `30000–32767` (308xx used)                      | extended (`61xxx` used)                                    |
| Role              | runs almost everything                                | cold storage (Garage) + TimescaleDB DR replica             |
| Helm releases     | `monitoring` (kube-prometheus-stack, ns `monitoring`) | `traefik`, `traefik-crd` (ns `kube-system`, k3s built-ins) |

A NodePort in the 61xxx range is invalid on the Pi cluster and will be rejected; a 308xx-style port has no special meaning on the NAS, it's just convention. If a command targeting `192.168.0.150`
returns a connection error, check `garage-migration.md` for the "endpoint outlived the server" gotcha before assuming the pod is down.

## Namespaces

Both clusters have an `iot` namespace — that's where this project's services live. Beyond that they diverge:

| Namespace              | Cluster          | Contents                                                                                    |
|------------------------|------------------|---------------------------------------------------------------------------------------------|
| `iot`                  | both             | project services (see tables below)                                                         |
| `monitoring`           | rpi5-server only | kube-prometheus-stack: Grafana, Prometheus, Alertmanager, kube-state-metrics, node-exporter |
| `kubernetes-dashboard` | NAS only         | QNAP's own dashboard UI, unrelated to this project                                          |
| `kube-system`          | both             | k3s system pods; NAS also runs Traefik here (ingress, mostly unused by this project)        |

## Pods & services — Pi 5 (`rpi5-server`, ns `iot`)

| Service               | Internal port (ClusterIP)    | External (NodePort) | Type      | Notes                                                                    |
|-----------------------|------------------------------|---------------------|-----------|--------------------------------------------------------------------------|
| `api`                 | 8000                         | 30800               | NodePort  | FastAPI query API                                                        |
| `dashboard`           | 80                           | 30880               | NodePort  | SolidJS UI                                                               |
| `midea-bridge`        | 8001                         | 30804               | NodePort  | `hostNetwork: true` pod — LAN access to A/C units                        |
| `mosquitto`           | 1883 (anon), 1884 (password) | 30802, 30803        | NodePort  | MQTT broker                                                              |
| `tado-local`          | 4407                         | 30805               | NodePort  | `hostNetwork: true` pod — local HomeKit bridge                           |
| `timescaledb`         | 5432                         | 30801               | NodePort  | primary DB (StatefulSet)                                                 |
| `weather-bridge`      | 8090                         | 30806               | NodePort  | Z2M→HTTP cache for HC3                                                   |
| `timescaledb-dr`      | 5432                         | —                   | ClusterIP | replication target-side svc, not the DR itself (DR replica lives on NAS) |
| `archiver-metrics`    | 9100                         | —                   | ClusterIP | Prometheus scrape only                                                   |
| `ingester-metrics`    | 9100                         | —                   | ClusterIP | Prometheus scrape only                                                   |
| `llm-analyst-metrics` | 9100                         | —                   | ClusterIP | Prometheus scrape only                                                   |
| `ml-analyst-metrics`  | 9100                         | —                   | ClusterIP | Prometheus scrape only                                                   |

Pods with no Service (metrics-only or fire-and-forget, scraped via pod IP or none at all): `archiver`, `ingester`, `llm-analyst`, `ml-analyst` all run as Deployments with 1 replica.

`monitoring` namespace (kube-prometheus-stack): `monitoring-grafana` NodePort 80:30807, `monitoring-kube-prometheus-prometheus` NodePort 9090:30808 (+8080:30244), plus ClusterIP-only operator /
kube-state-metrics / node-exporter.

## Pods & services — QNAP NAS (`default` context, ns `iot`)

| Service          | Internal port (ClusterIP) | External (NodePort) | Type      | Notes                                                                      |
|------------------|---------------------------|---------------------|-----------|----------------------------------------------------------------------------|
| `garage`         | 3900 (S3), 3903 (admin)   | 61900, 61903        | NodePort  | cold storage — reached cross-cluster via node IP + NodePort, not ClusterIP |
| `api`            | 8000                      | 61800               | NodePort  | same image, standby/DR copy                                                |
| `mosquitto`      | 1883, 1884                | 61883, 61884        | NodePort  | standby copy                                                               |
| `midea-bridge`   | 8001                      | 61801               | NodePort  | standby copy                                                               |
| `tado-local`     | 4407                      | 61407               | NodePort  | standby copy                                                               |
| `timescaledb`    | 5432                      | 61432               | NodePort  | standby copy                                                               |
| `timescaledb-dr` | 5432                      | —                   | ClusterIP | the actual DR replica DB (StatefulSet `timescaledb-dr-0`)                  |

`db-dr-sync` is a CronJob (schedule `0 7 * * *`) that syncs the Pi 5 primary into `timescaledb-dr-0`; completed run pods (`db-dr-sync-<job-id>-*`) are expected and self-clean per k8s CronJob
history limits — don't mistake a stack of `Completed` pods for a problem.

`monitoring` namespace on QNAP (`default` context): `kube-state-metrics` NodePort 61081, `node-exporter` NodePort 61100 — scraped cross-cluster by rpi5-server's Prometheus (see
`additionalScrapeConfigs` in `k8s/monitoring-values.yaml`). No local Prometheus/Grafana on this cluster; both report `up == 0` during the 00:30–08:45 local NAS power-off window, which is expected.

**NodePorts on this cluster are not limited to the `iot` namespace** — `kubernetes-dashboard` (a k3s built-in, not part of this platform) already holds `61080`, and `kube-system/traefik` holds
`61690` and `61952`. `kube-state-metrics` was originally planned for `61080` and had to move to `61081` after a live `helm install` collided with `kubernetes-dashboard`. Always check NodePorts
cluster-wide (`kubectl --context default get svc -A -o jsonpath=...`), not just `-n iot`, before picking one.

**The schedule runs in UTC, not local time** — k3s v1.21.1 on the NAS predates `spec.timeZone` on CronJob (added upstream in 1.24+), and that field is absent from the live object
(`kubectl --context default -n iot get cronjob db-dr-sync -o jsonpath='{.spec.timeZone}'` returns empty). `0 7 * * *` UTC = 10:00 EEST. The NAS is on a power schedule that wakes it at 8:30 EEST
(05:30 UTC), so the job already runs comfortably after power-on with a ~1.5h margin — verified 2026-08-06 by checking `kubectl --context default -n iot get jobs` (three consecutive daily runs, each
`1/1` complete) and the latest pod's logs ending in `Sync complete.` with no errors. If the NAS's power-on time ever moves later than ~09:00 EEST, re-check this margin before assuming the schedule
still works.

## Generic kubectl commands

```bash
# Which context am I on, and what else is configured
kubectl config get-contexts
kubectl config current-context

# Status across everything this project owns (Pi 5)
kubectl -n iot get pods,svc,pvc
just status                                    # same, via justfile

# Same, on the NAS — --context is not optional here
kubectl --context default -n iot get pods,svc,pvc

# Logs (Pi 5 default; add --context default for NAS-side pods)
kubectl -n iot logs -f -l app=<service>
just logs <service>                            # wraps the above

# Describe / events for a crashlooping or pending pod
kubectl -n iot describe pod <pod-name>
kubectl -n iot get events --sort-by=.lastTimestamp | tail -30

# Shell into a pod
kubectl -n iot exec -it <pod-name> -- /bin/sh

# Port-forward for local access (e.g. DB, Grafana)
kubectl -n iot port-forward svc/timescaledb 5432:5432
kubectl -n monitoring port-forward svc/monitoring-grafana 3000:80

# Restart a Deployment (picks up new image/config; Recreate strategy is used
# throughout this project because rolling updates are broken on this k3s setup)
kubectl -n iot rollout restart deployment/<service>
kubectl -n iot rollout status deployment/<service>

# Apply a single manifest / delete a pod to force a fresh pull
kubectl apply -f k8s/<service>.yaml
kubectl -n iot delete pod -l app=<service> --ignore-not-found

# Read/list a Secret without dumping it into a chat log
kubectl -n iot get secret iot-secrets -o go-template='{{range $k,$v := .data}}{{$k}}{{"\n"}}{{end}}' | sort
kubectl -n iot get secret iot-secrets -o jsonpath='{.data.SOME_KEY}' | base64 -d; echo

# Patch one Secret key (never `apply -f k8s/secrets.yaml` — it drifts, see CLAUDE.md)
kubectl -n iot patch secret iot-secrets --type merge -p '{"stringData":{"KEY":"value"}}'
kubectl -n iot patch secret iot-secrets --type json -p '[{"op":"remove","path":"/data/OLD_KEY"}]'

# Cross-cluster exec, e.g. Garage admin CLI on the NAS
kubectl --context default -n iot exec statefulset/garage -- /garage status
kubectl --context default -n iot exec statefulset/garage -- /garage bucket info iot-cold-storage
```

## Helm commands

Helm is only used for `kube-prometheus-stack` (monitoring, Pi 5) and k3s's own bundled Traefik (NAS, don't touch it — it's a k3s system component, not this project's).

```bash
# List releases (per cluster — Helm has no cross-cluster view)
helm list -A
helm --kube-context default list -A

# Inspect / change the monitoring stack
helm -n monitoring get values monitoring
helm -n monitoring upgrade monitoring prometheus-community/kube-prometheus-stack -f <values-file>
helm -n monitoring status monitoring
helm -n monitoring history monitoring

# Roll back a bad upgrade
helm -n monitoring rollback monitoring <revision>
```

The release is named `monitoring`, **not** `kube-prometheus-stack` — that's the chart name, not the release name (`helm list` shows the distinction). See
`docs/` and `k8s/prometheus-rules.yaml` / `k8s/grafana-alerts.yaml` for how this project's alerts hook into it.

## `just` recipes that wrap the above

```bash
just bootstrap                # namespace + secrets, first-time only
just build-deploy <service>   # build image, push, apply manifest, restart
just deploy-all                # apply every k8s/*.yaml in dependency order (Pi 5 only)
just status                   # kubectl -n iot get pods,svc,pvc
just logs <service>
just check-secrets             # diff k8s/secrets.yaml vs the live Pi 5 Secret (report-only)
just check-secrets default     # same, vs the NAS Secret
just build-push-db-multiarch   # db image for both arm64 (Pi 5 primary) and amd64 (NAS DR)
```

`just --list` shows the full set, including the Garage-specific and DR-specific recipes (`kubectl --context default apply -f k8s/garage.yaml`, `k8s/db-dr.yaml`, `k8s/db-dr-sync.yaml`).

## Common mistakes

- **Running a bare `kubectl` command and assuming it hit the NAS.** It hit `rpi5-server` — that's the default context. If the target is Garage, DR, or anything cold-storage, add `--context default`.
- **`kubectl apply -f k8s/secrets.yaml` against either cluster.** The file is gitignored and drifts from the live Secret (the NAS copy additionally carries `HC3_*` keys the file doesn't have). Patch
  keys individually instead; see the `kubectl patch secret` commands above.
- **Expecting a rolling update.** This project's Deployments use the `Recreate` strategy because rolling updates are broken on this k3s setup — a `rollout restart` causes a brief outage, not a gradual
  swap. Don't wait for old+new pods to coexist; there's a gap where the service is down.
- **Treating a 61xxx NodePort as valid on the Pi cluster, or a 308xx one as meaningful on the NAS.** They're independent allocations in different ranges; a copy-pasted port from the wrong cluster's
  table will connect to nothing or the wrong service.
- **Assuming `helm list` without `--kube-context` covers both clusters.** It only shows the current context's releases — check both explicitly if you're not sure where a chart lives.
