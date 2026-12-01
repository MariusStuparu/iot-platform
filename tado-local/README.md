# TadoLocal

Local HomeKit bridge for Tado thermostats, replacing the Tado Cloud API. Uses [AmpScm/TadoLocal](https://github.com/AmpScm/TadoLocal) to talk HomeKit protocol directly to the Tado Internet Bridge on the LAN.

## Network Overview

```
HC3 QuickApp ──HTTP──▶ TadoLocal (:4407) ──HomeKit──▶ Tado Internet Bridge
                       (K8s pod, hostNetwork)          (on your LAN)
```

Two IPs matter:

- **`BRIDGE_IP`** — The LAN IP of your **Tado Internet Bridge** (the small white box plugged into your router). Find it in your router's DHCP lease table or the Tado app under Settings > Internet Bridge. Example: `192.168.0.54`.

- **`node-ip`** — The LAN IP of the **Kubernetes node** (QNAP NAS) running the tado-local pod. Since the pod uses `hostNetwork: true`, TadoLocal binds directly to this IP on port 4407. This is the IP the HC3 QuickApp connects to. Example: `192.168.0.100`.

## Build & Deploy

```bash
just build-deploy tado-local
```

## Pairing

TadoLocal needs to pair with the Tado Internet Bridge via HomeKit. This is a one-time operation — pairing credentials are persisted in the `/data` PVC.

Before pairing, reset the bridge's HomeKit: hold the button on the back of the Tado Internet Bridge for **10+ seconds** until the LED flashes. The PIN is printed on the bridge itself (format: `XXX-XX-XXX`), or shown in the Tado app during setup.

### Option A — Automatic pairing

Add the bridge IP and PIN to your cluster secrets:

```yaml
# k8s/secrets.yaml
TADO_LOCAL_BRIDGE: <base64-encoded bridge IP>
TADO_LOCAL_PIN: <base64-encoded PIN>
```

Apply secrets and deploy. The pod will pair automatically on first start:

```bash
kubectl apply -f k8s/secrets.yaml
just build-deploy tado-local
```

Check logs to confirm pairing succeeded:

```bash
just logs tado-local
```

### Option B — Manual pairing

Deploy without the secret keys (or with `optional: true`, which is the default). The pod enters wait mode — it stays running but is not ready:

```bash
just build-deploy tado-local
just logs tado-local
# Logs will show "WAITING FOR PAIRING" with instructions
```

Exec into the pod and pair:

```bash
kubectl -n iot exec -it deploy/tado-local -- \
  tado-local --state /data/tado-local.db --bridge-ip <BRIDGE_IP> --pin <PIN>
```

The entrypoint detects the state file within 10 seconds and starts the server automatically. No pod restart needed.

## Verify

Test the API from any machine on the LAN:

```bash
# Replace <node-ip> with your K8s node's LAN IP
curl http://<node-ip>:4407/zones
```

Expected response:

```json
{
  "zones": [
    {
      "name": "Living Room",
      "state": {
        "cur_temp_c": 21.5,
        "target_temp_c": 22.0,
        "hum_perc": 45,
        "cur_heating": 1
      }
    }
  ]
}
```

## HC3 QuickApp Configuration

Set the `tadoLocalUrl` QuickApp variable to `http://<node-ip>:4407` — this is the `TADO_LOCAL_URL` from `k8s/secrets.yaml`.

## Troubleshooting

| Symptom | Cause | Fix |
|---------|-------|-----|
| Pod in CrashLoopBackOff | Entrypoint error or pairing failed with bad credentials | Check `just logs tado-local` for error details |
| Pod Running but 0/1 READY | Not yet paired (expected during wait mode) | Complete pairing via Option A or B above |
| `/zones` returns empty | Pairing not completed or bridge disconnected | Re-pair; check bridge LED is solid green |
| Connection refused on :4407 | Pod not running or hostNetwork issue | Check `just logs tado-local` and pod status |
| Zones show stale data | Bridge lost connection | Restart the pod; check bridge LED is solid green |
| QuickApp can't reach TadoLocal | Wrong `tadoLocalUrl` | Verify `<node-ip>:4407` is reachable from HC3 |
| Automatic pairing fails | Wrong BRIDGE_IP or PIN in secrets | Verify values, re-apply secrets, delete pod |
