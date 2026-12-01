# Migrating cold storage from MinIO to Garage

> ## ✅ Completed — historical record
>
> This migration finished on **2026-07-31**. The MinIO StatefulSet and its PVC
> are gone, Garage owns NodePort `61900`, and every service reads from it. The
> steps below are kept for provenance and for the rollback/rationale notes; they
> are **not runnable** any more (`k8s/minio.yaml` no longer exists).
>
> **The environment variables have since been renamed.** On **2026-08-02** every
> `MINIO_*` name was replaced with a backend-agnostic `STORAGE_*` one. Steps 1–7
> below still show the old names because that is what they were at the time —
> translate with this table before reusing any command:
>
> | Old name (in the steps below) | Current name |
> |-------------------------------|--------------|
> | `MINIO_ROOT_USER`             | `STORAGE_ACCESS_KEY` |
> | `MINIO_ROOT_PASSWORD`         | `STORAGE_SECRET_KEY` |
> | `MINIO_ACCESS_KEY`            | `STORAGE_ACCESS_KEY` (Secret key and container env name are now identical) |
> | `MINIO_SECRET_KEY`            | `STORAGE_SECRET_KEY` |
> | `MINIO_ENDPOINT`              | `STORAGE_ENDPOINT` |
> | `MINIO_BUCKET`                | `STORAGE_BUCKET` |
> | `MINIO_SECURE`                | `STORAGE_SECURE` |
> | `MINIO_REGION`                | `STORAGE_REGION` |
>
> Two things this runbook got wrong, both fixed on 2026-08-02 — read them before
> trusting the "no application code changes" claim below:
> 1. It set `region = garage` on the *rclone* remote but not on the three
>    application S3 clients, so every archive run failed with
>    `AuthorizationHeaderMalformed` from 2026-08-01 until the fix.
> 2. Step 6 patched only the credentials; the working key pair had to be
>    re-patched afterwards.

MinIO's free/community repository was archived, so the cold-storage backend
moved to [Garage](https://garagehq.deuxfleurs.fr/) — a lightweight,
S3-compatible object store (AGPLv3) built for self-hosted, multi-node homelabs.

**No application code changes were expected.** The `archiver`, `ml`, and
`ml-analyst` services use the `minio` Python SDK, which is a generic S3 client.
It talks to Garage's S3 API unchanged; only endpoint + credentials change — with
the one exception of the SigV4 signing region, which this runbook missed (see
the banner above).

Garage runs on the **beehive (QNAP)** cluster, replacing the MinIO StatefulSet,
and is reached at `192.168.0.150:61900` — the same address the services already
used for MinIO. (During the MinIO overlap it was temporarily on `61902`; see
step 5.)

---

## ⚠️ Which cluster — read this first

There are **two separate single-node k3s clusters**, not one 2-node cluster:

| Cluster  | `kubectl` context | API server                  | NodePort range          |
|----------|-------------------|-----------------------------|-------------------------|
| Pi 5     | `rpi5-server` ← **default current context** | `https://192.168.0.219:6443` | stock `30000–32767`     |
| QNAP NAS | `default`         | `https://192.168.0.150:6443` | extended, `61xxx` in use |

**Every command in this runbook targets the QNAP cluster and passes
`--context default` explicitly.** Do not rely on the current context: it is
`rpi5-server`, and both clusters have an `iot` namespace with overlapping
service names, so a misdirected apply looks plausible until something fails.

The characteristic symptom of getting this wrong:

```
The Service "garage" is invalid: spec.ports[0].nodePort: Invalid value: 61900:
provided port is not in the valid range. The range of valid ports is 30000-32767
```

That is the **Pi** cluster rejecting a NAS NodePort. Note that `kubectl apply`
is not transactional — the ConfigMap and StatefulSet will have been created on
the wrong cluster even though the Service failed. Clean up before retrying:

```bash
kubectl --context rpi5-server -n iot delete statefulset garage --ignore-not-found
kubectl --context rpi5-server -n iot delete configmap garage-config --ignore-not-found
kubectl --context rpi5-server -n iot delete pvc data-garage-0 --ignore-not-found
```

---

## Garage version notes (v2.x)

We deploy **Garage v2.3.0**. Relative to v1:

- **`replication_mode` was removed** — use `replication_factor` (this config
  uses `replication_factor = 1`). Already handled in `k8s/garage.yaml`.
- **The HTTP admin API was reworked**: `/v1/` endpoints are replaced by `/v2/`.
  This runbook uses the `garage` **CLI** (over RPC), not the HTTP admin API, so
  it is unaffected — but if you script bucket/key creation over HTTP, use `/v2/`
  paths. The unversioned `/health` liveness endpoint (used by the probe) is
  unchanged.
- **Fresh PVC + rclone** means no on-disk format migration concern.

---

## Prerequisites

- `rclone` (or `mc`) installed on a host that can reach **both** the old MinIO
  endpoint and the new Garage endpoint during the cutover.
- The `default` kubectl context, pointing at the **beehive** cluster (see the
  cluster table above). Verify with
  `kubectl --context default get nodes` → `qnap-k3s-q186b09436`.
- Old MinIO access key/secret (current `MINIO_ROOT_USER` / `MINIO_ROOT_PASSWORD`).

---

## 1. Generate secrets

```bash
openssl rand -hex 32   # GARAGE_RPC_SECRET
openssl rand -hex 32   # GARAGE_METRICS_TOKEN
```

Add these to `k8s/secrets.yaml` as `GARAGE_RPC_SECRET` and `GARAGE_METRICS_TOKEN`
(see `k8s/secrets.yaml.example`), then push **only those two keys** to the NAS
cluster:

```bash
kubectl --context default -n iot patch secret iot-secrets --type merge -p "$(
  python3 - <<'PY'
import json, re
src = open('k8s/secrets.yaml').read()
keys = ('GARAGE_RPC_SECRET', 'GARAGE_METRICS_TOKEN')
print(json.dumps({'stringData': {
    k: re.search(rf'^\s*{k}:\s*"?([^"\s#]+)"?\s*$', src, re.M).group(1) for k in keys
}}))
PY
)"
```

> ### 🚫 Never `kubectl apply -f k8s/secrets.yaml` against the NAS cluster
>
> The two `iot-secrets` have **drifted**. The NAS copy holds `HC3_HOST`,
> `HC3_USER` and `HC3_PASSWORD`, which are *not* in the local `secrets.yaml` but
> *are* recorded in that Secret's `kubectl.kubernetes.io/last-applied-configuration`.
> `apply` uses that annotation as its diff base, so keys present in the previous
> apply and absent from the new one are **pruned** — a full apply silently
> deletes the HC3 credentials and breaks the battery poller. Shared keys would
> also be overwritten with the Pi cluster's values. Always use a targeted merge
> patch, as above.
>
> Audit drift before touching that Secret:
> ```bash
> diff <(grep -oE '^  [A-Z_]+:' k8s/secrets.yaml | tr -d ' :' | sort) \
>      <(kubectl --context default -n iot get secret iot-secrets \
>          -o go-template='{{range $k,$v := .data}}{{$k}}{{"\n"}}{{end}}' | sort)
> ```

Leave the MinIO StatefulSet running for now — do **not** repoint `MINIO_*` yet.

> **No `GARAGE_ADMIN_TOKEN`**: the HTTP admin management API is left disabled —
> every admin operation below uses the `garage` CLI over RPC. The admin port
> (NodePort `61903`) is exposed only so Prometheus in the separate rpi5-server
> cluster can probe `/health`; it serves health + token-gated `/metrics` only.
> Recommended hardening: restrict inbound `61903` on the QNAP host firewall to
> the rpi5-server node IP.

## 2. Deploy Garage alongside MinIO

```bash
kubectl --context default apply -f k8s/garage.yaml
kubectl --context default -n iot rollout status statefulset/garage
```

The pod's liveness/readiness probes hit `/health` on the admin port, so a
successful `rollout status` confirms `/health` is served (no admin_token needed).
If the pod never becomes Ready, check
`kubectl --context default -n iot logs statefulset/garage`.

Confirm it landed on the NAS node, not the Pi:

```bash
kubectl --context default -n iot get pod -l app=garage -o wide   # NODE: qnap-k3s-q186b09436
```

> `Error: couldn't find key GARAGE_RPC_SECRET in Secret iot/iot-secrets`
> (pod stuck in `CreateContainerConfigError`) means step 1 was skipped on this
> cluster — generating the values into `k8s/secrets.yaml` is not enough, they
> have to be patched into the live Secret.

## 3. Verify the cluster layout

`k8s/garage.yaml` runs `garage server --single-node` (v2.3.0), which
auto-creates the layout on first start — no manual assignment needed. Confirm
the node is up and the layout is applied:

```bash
kubectl --context default -n iot exec statefulset/garage -- /garage status
```

Expect a single entry under `==== HEALTHY NODES ====` with a zone (`dc1`) and a
capacity already assigned — that is `--single-node` having done the layout for
you. A node listed without a zone means the layout was *not* applied; fall back
to the manual block below.

> **Capacity is advisory, not enforced.** The `50Gi` in the
> `volumeClaimTemplates` is a local-path hostPath bind, so `garage status`
> reports the whole NAS filesystem (~5 TiB) as available and nothing stops cold
> storage from filling it. If you want a real ceiling, set it via
> `garage layout assign -c <size>` or a QNAP-side quota.

<details>
<summary>Manual layout (only if not using <code>--single-node</code>)</summary>

```bash
kubectl --context default -n iot exec statefulset/garage -- /garage status   # note the node ID
kubectl --context default -n iot exec statefulset/garage -- \
  /garage layout assign -z dc1 -c 50G <node-id>
kubectl --context default -n iot exec statefulset/garage -- /garage layout apply --version 1
```
</details>

## 4. Create the bucket and an S3 access key

```bash
# Buckets: cold storage (archiver) + ML model store (ml / ml-analyst).
kubectl --context default -n iot exec statefulset/garage -- \
  /garage bucket create iot-cold-storage

# Create an application key — note the printed Key ID + Secret key.
# The secret is shown ONCE and is not recoverable afterwards; capture it now.
kubectl --context default -n iot exec statefulset/garage -- /garage key create iot-app

# Grant the key read+write on the bucket:
kubectl --context default -n iot exec statefulset/garage -- \
  /garage bucket allow --read --write iot-cold-storage --key iot-app
```

> If `ml` / `ml-analyst` use a **separate** bucket (check their
> `MINIO_BUCKET`/`models_prefix`), repeat `bucket create` + `bucket allow` for it.

Put the printed **Key ID** into `MINIO_ROOT_USER` and **Secret key** into
`MINIO_ROOT_PASSWORD` in the Secret (do not apply to the running services yet).

## 5. Copy data from MinIO to Garage

Configure two `rclone` remotes (`~/.config/rclone/rclone.conf`).

> **⚠️ No inline `#` comments.** rclone's INI parser does **not** strip trailing
> comments — it takes the rest of the line as part of the value, and you get:
>
> ```
> resolve endpoint: endpoint rule error, Custom endpoint
> `http://192.168.0.150:61900   # old MinIO` was not a valid URI
> ```
>
> Comments must be on their own line. Every `<placeholder>` below must also be
> substituted with a real value — left as-is they reach the server and come back
> as `InvalidAccessKeyId` (MinIO) or `No such key: <new Garage Key ID>` (Garage).

```ini
# MinIO — the migration source, until step 7
[minio]
type = s3
provider = Minio
access_key_id = <old MINIO_ROOT_USER>
secret_access_key = <old MINIO_ROOT_PASSWORD>
endpoint = http://192.168.0.150:61900
region = us-east-1

# Garage — temp port 61902 during the overlap, 61900 after step 7
[garage]
type = s3
provider = Other
access_key_id = <Key ID from `garage key create iot-app`>
secret_access_key = <Secret key from the same command>
endpoint = http://192.168.0.150:61902
region = garage
```

Pull the real values rather than retyping them. The MinIO pair is in the live
Secret; the Garage secret key can be re-read if you lost the `key create`
output:

```bash
# Old MinIO credentials:
kubectl --context default -n iot get secret iot-secrets \
  -o jsonpath='{.data.MINIO_ROOT_USER}' | base64 -d; echo
kubectl --context default -n iot get secret iot-secrets \
  -o jsonpath='{.data.MINIO_ROOT_PASSWORD}' | base64 -d; echo

# Garage key (also confirms it has RW on iot-cold-storage):
kubectl --context default -n iot exec statefulset/garage -- \
  /garage key info iot-app --show-secret
```

Confirm both remotes authenticate before syncing — this should list
`iot-cold-storage` on each side:

```bash
rclone lsd minio:
rclone lsd garage:
```

> Two Services cannot share a NodePort, and MinIO owns `61900` until step 7.
> `k8s/garage.yaml` therefore ships with the s3-api `nodePort` set to **`61902`**
> — that is the address to use for the copy. Step 7 switches it back to `61900`,
> which is what `MINIO_ENDPOINT` already points at, so no consumer config
> changes.
>
> Sanity-check both endpoints before copying — an unsigned request should be
> rejected, which proves the S3 API is live:
> ```bash
> curl -s -o /dev/null -w 'garage %{http_code}\n' http://192.168.0.150:61902/   # 403
> curl -s -o /dev/null -w 'minio  %{http_code}\n' http://192.168.0.150:61900/   # 403
> ```

```bash
rclone sync minio:iot-cold-storage garage:iot-cold-storage --progress
# repeat for any ML model bucket

# Verify object counts match:
rclone size minio:iot-cold-storage
rclone size garage:iot-cold-storage

# Stronger: compare content, not just counts.
rclone check minio:iot-cold-storage garage:iot-cold-storage
```

`check` may report "N hashes could not be checked" — those are multipart
uploads, whose S3 ETag is not a plain MD5, so there is nothing to compare
against. Sizes are still verified. For a definitive answer on a dataset this
small (~260 MiB), re-read both sides and compare bytes:

```bash
rclone check minio:iot-cold-storage garage:iot-cold-storage --download
```

> **Re-run the sync immediately before step 6.** The archiver keeps writing to
> MinIO until the cutover, and it runs daily at `ARCHIVE_SCHEDULE_HOUR` (03:00
> UTC). Any run between this copy and the cutover lands objects in MinIO that
> Garage never receives, and step 7 then deletes them with the PVC. `rclone
> sync` is incremental, so a second pass is cheap — make it the last thing you
> do before patching the credentials.

## 6. Cut over

Point the services at Garage by patching **only** the credential keys — the same
pruning hazard as step 1 applies here, so still no `apply -f k8s/secrets.yaml`:

```bash
kubectl --context default -n iot patch secret iot-secrets --type merge \
  -p '{"stringData":{"MINIO_ROOT_USER":"<Garage Key ID>","MINIO_ROOT_PASSWORD":"<Garage Secret key>"}}'
```

`MINIO_ENDPOINT` stays as-is *provided* step 7 has moved Garage onto `61900`. If
you are cutting over while Garage is still on the temporary `61902`, patch
`MINIO_ENDPOINT` too — and remember to change it back.

```bash
# Restart consumers to pick up new endpoint/keys:
kubectl --context default -n iot rollout restart deployment/archiver
kubectl --context default -n iot rollout restart deployment/ml-analyst   # if deployed
```

Confirm the archiver's next run uploads to Garage (`just logs archiver`) and that
`/aggregates` / ML model loads still work.

## 7. Decommission MinIO

After a successful archive run and verified data parity:

```bash
kubectl --context default delete -f k8s/minio.yaml
kubectl --context default -n iot delete pvc data-minio-0     # frees the old volume
```

Then hand NodePort `61900` to Garage: edit the `s3-api` port in
`k8s/garage.yaml` from the temporary `61902` back to `61900` (drop the TEMPORARY
comment above it) and re-apply:

```bash
kubectl --context default apply -f k8s/garage.yaml
kubectl --context default -n iot get svc garage   # 3900:61900, 3903:61903
```

Only then does `MINIO_ENDPOINT` resolve to Garage without further edits.

---

## Rollback

Until step 7, MinIO is untouched and still holds all data. To roll back, revert
the `MINIO_*` values in the Secret to the MinIO credentials/endpoint (merge
patch, not apply) and restart the consumers. Garage can be left running (idle)
or removed with `kubectl --context default delete -f k8s/garage.yaml`.

## Useful Garage commands

All against the NAS cluster — `export KUBECONFIG` won't help, the context is the
thing that matters:

```bash
kubectl --context default -n iot exec statefulset/garage -- /garage status
kubectl --context default -n iot exec statefulset/garage -- /garage bucket list
kubectl --context default -n iot exec statefulset/garage -- /garage bucket info iot-cold-storage
kubectl --context default -n iot exec statefulset/garage -- /garage key list

# Health without exec (also what cross-cluster Prometheus probes):
curl -s http://192.168.0.150:61903/health
```

Garage has no built-in web console. Browse objects with
`rclone ls garage:iot-cold-storage`, `mc`, or `aws s3 ls`.
