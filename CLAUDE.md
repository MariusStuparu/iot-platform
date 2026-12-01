# CLAUDE.md — IoT Sensor Platform

## What This Project Is

A containerized IoT sensor platform deployed via k3s across **two separate single-node clusters** — a Raspberry Pi 5 (`rpi5-server`, running most services) and a QNAP TS-453B NAS (`beehive`, cold
storage + DB DR). It collects sensor data from a Fibaro HC3 smart home hub via MQTT (the sole live path; a daily HC3 REST poll backfills battery levels only), bridges an Ecowitt WS90 weather station
(via Zigbee2MQTT) to HC3, ingests a Tuya Zigbee smoke sensor's battery level straight from Zigbee2MQTT (no HC3 bridge — see Key Design Decisions), controls Midea air conditioning units over LAN, stores time-series data in TimescaleDB (hot, 30 days), archives older data to Garage as Parquet
(cold), exposes a FastAPI query/processing API with a rule-based fact engine, and runs on-cluster LLM analysis over the stored data.

### ⚠️ Two clusters, not two nodes

This is the single easiest thing to get wrong. They are independent k3s installs with independent API servers, **not** a server + worker pair:

| Cluster  | `kubectl` context                | API server                   | Node                  | k3s     | NodePort range                 |
|----------|----------------------------------|------------------------------|-----------------------|---------|--------------------------------|
| Pi 5     | `rpi5-server` (current by default) | `https://192.168.0.219:6443` | `rpi5-server`         | v1.34.5 | stock `30000–32767` (308xx used) |
| QNAP NAS | `default`                        | `https://192.168.0.150:6443` | `qnap-k3s-q186b09436` | v1.21.1 | extended (`61xxx` used)        |

Both have an `iot` namespace, and several service names (`api`, `timescaledb`, `mosquitto`, `midea-bridge`, `tado-local`) exist in **both** at different NodePorts — so an apply aimed at the wrong
cluster looks plausible until a port or a secret fails. **Always pass `--context default` for NAS/cold-storage work**; the current context is `rpi5-server`. A NodePort in the 61xxx range is invalid
on the Pi cluster and will be rejected. The two `iot-secrets` have also drifted (the NAS copy holds `HC3_*` keys the local `k8s/secrets.yaml` does not), so patch that Secret key-by-key — never
`kubectl apply -f k8s/secrets.yaml` against the NAS. See `docs/garage-migration.md`.

## Architecture

```
Fibaro HC3 (Lua QuickApp) ──MQTT:1884──▶ Mosquitto ──:1883──▶ Ingester ──▶ TimescaleDB ◀── FastAPI API
                                                                      │     (hot: 30d)         │
                                                                      │                    fact engine
                                                                      ▼
                                                                  Archiver ──▶ Garage (QNAP cluster)
                                                              (daily export)   (cold: Parquet)

Zigbee2MQTT (RPi 5) ──MQTT──▶ Mosquitto ──▶ Weather Bridge ──HTTP──▶ HC3 (FibaroWeatherBridge QuickApp)
                                  │              └──▶ Ingester (direct Z2M path)
                                  │
                                  ├─▶ Smoke Sensor (Z2M) ──▶ Ingester (battery only, direct Z2M path — no HC3 involvement)
                                  │
                                  └─▶ Sonoff Smart Plugs (Z2M) ──▶ Ingester (direct Z2M path, on each plug's existing HC3 device ids)

Midea AC units ◀──LAN (TCP 6444)──▶ Midea Bridge ◀──HTTP──▶ HC3 (QuickApp)
                                          └──▶ TimescaleDB (facts: ac_started / ac_stopped / ac_settings_changed)

TimescaleDB ──▶ LLM Analyst (Qwen3-4B via llama.cpp, on-CPU) ──▶ facts + llm_ab_runs
                      └──▶ Claude API (Haiku 4.5, shadow A/B) ──▶ llm_ab_runs only [DISABLED 2026-09-09]
TimescaleDB ──▶ ML Analyst (anomaly models, energy + battery forecasts, room thermal) ──▶ facts
tado-local ──HTTP /zones──▶ Ingester (heating / setpoint / open-window, change-only)

facts + plug_power_hourly ──▶ Mailer ──SMTP──▶ inbox (daily digest, monthly energy report)
```

### Data Lifecycle

| Stage      | Storage     | Retention             | Format                             |
|------------|-------------|-----------------------|------------------------------------|
| Live       | TimescaleDB | 0–7 days              | Uncompressed rows                  |
| Warm       | TimescaleDB | 7–30 days             | Compressed chunks                  |
| Cold       | Garage      | 25 days+ (indefinite) | Parquet (zstd)                     |
| Aggregated | TimescaleDB | Indefinite            | sensor_hourly continuous aggregate |

The archiver runs daily (code default 01:00 UTC; deployed at 07:00 UTC via `ARCHIVE_SCHEDULE_HOUR`), exporting data older than 25 days to Garage. TimescaleDB's retention policy drops data at 30 days. The 5-day overlap is a safety buffer.

### MQTT Topics

FibaroMQTTBridge publishes sensor data and system-state topics:

| Topic Pattern                       | QoS | Retained | Handler                                                                |
|-------------------------------------|-----|----------|------------------------------------------------------------------------|
| `fibaro/{deviceId}/{property}`      | 0   | No       | Sensor reading ingestion                                               |
| `fibaro/system/profile`             | 1   | Yes      | Active profile upsert                                                  |
| `fibaro/system/variables/{name}`    | 0   | No       | Global variable upsert                                                 |
| `zigbee2mqtt/ws90_weather_station`  | 0   | No       | Weather Bridge (MQTT→HTTP cache)                                       |
| `zigbee2mqtt/{smoke_friendly_name}` | 0   | No       | Smoke sensor battery: Ingester (direct Z2M, no HC3 involvement)        |
| `zigbee2mqtt/{plug_friendly_name}`  | 0   | No       | Smart plug power/energy/state + current + voltage: Ingester (direct Z2M) |

### Kubernetes Services

Namespace `iot` on both clusters. Everything runs on the Pi cluster except Garage and the DB DR replica, which live on the QNAP cluster. `README.md` carries the same table with a Cluster column —
keep the two in sync.

| Service        | Image                                                  | Ports                        | Cluster     | Depends On             |
|----------------|--------------------------------------------------------|------------------------------|-------------|------------------------|
| mosquitto      | mariusstuparu/iot-platform_mosquitto:latest            | 1883 (anon), 1884 (password) | rpi5-server | —                      |
| timescaledb    | mariusstuparu/iot-platform_db:latest (pg17 + init.sql) | 5432                         | rpi5-server | —                      |
| garage         | dxflrs/garage:v2.3.0                                   | 3900 (S3 API), 3903 (admin)  | beehive     | —                      |
| ingester       | mariusstuparu/iot-platform_ingester:latest             | 9100 (metrics)               | rpi5-server | mosquitto, timescaledb |
| api            | mariusstuparu/iot-platform_api:latest                  | 8000                         | rpi5-server | timescaledb            |
| archiver       | mariusstuparu/iot-platform_archiver:latest             | 9100 (metrics)               | rpi5-server | timescaledb, garage    |
| weather-bridge | mariusstuparu/iot-platform_weather-bridge:latest       | 8090                         | rpi5-server | mosquitto              |
| midea-bridge   | mariusstuparu/iot-platform_midea-bridge:latest         | 8001 (hostNetwork)           | rpi5-server | timescaledb            |
| llm-analyst    | mariusstuparu/iot-platform_llm-analyst:latest          | 9100 (metrics)               | rpi5-server | timescaledb            |
| ml-analyst     | mariusstuparu/iot-platform_ml-analyst:latest           | —                            | rpi5-server | timescaledb, garage    |
| tado-local     | mariusstuparu/iot-platform_tado-local:latest           | 4407 (hostNetwork)           | rpi5-server | —                      |
| mailer         | mariusstuparu/iot-platform_mailer:latest               | 9100 (metrics)               | rpi5-server | timescaledb            |
| dashboard      | mariusstuparu/iot-platform_dashboard:latest            | 80                           | rpi5-server | api                    |

Because the clusters are separate, `archiver` and `ml-analyst` reach Garage over the **LAN via node IP + NodePort** (`192.168.0.150:61900`), not via a ClusterIP — which is why the cold-storage
Service carries a NodePort at all. Same for cross-cluster Prometheus scraping Garage's admin port.

## Key Design Decisions

- **No shared library** between ingester, API, and archiver. Duplicated models is intentional — simpler than shared packaging.
- **Ingester uses raw asyncpg** (write-only, lightweight). API uses SQLAlchemy 2.0 async (query flexibility). Archiver uses raw asyncpg.
- **Ingester builds DSN** from individual `POSTGRES_*` env vars. API uses a single `DATABASE_URL` with `postgresql+asyncpg://` scheme. Archiver uses individual `POSTGRES_*` vars like ingester.
- **init.sql owns the schema**; Alembic owns evolution. First migration (`001_initial_stamp.py`) is empty.
- **Fact engine rules** live in YAML (`api/app/rules.yml`) with hot-reload via file mtime check every cycle.
- **SensorHourly** uses a separate `DeclarativeBase` (`_ViewBase`) to stay out of Alembic's metadata.
- **`sensor_readings` has no real PK** — SQLAlchemy uses composite `primary_key=True` on (time, device_id, property) as a mapper workaround.
- **`facts` hypertable** uses composite PK `(time, id)` as required by TimescaleDB.
- **`property`** is a Python reserved word — always use `Column("property", Text, ...)` in SQLAlchemy models.
- **`metadata`** column on facts — ORM attribute is `metadata_` (with `Column("metadata", JSONB, ...)`), Pydantic schema uses `validation_alias="metadata_"`.
- **Health endpoint** returns HTTP 503 when degraded so Kubernetes liveness/readiness probes detect failures.
- **Mosquitto entrypoint.sh** auto-generates passwd file from env vars on startup.
- **Hot/cold split**: TimescaleDB is hot storage (30 days). Garage is cold storage (Parquet, indefinite). Archiver bridges the two with a 5-day safety overlap.
- **Archiver is idempotent** — checks cold storage for existing objects before uploading; safe to re-run.
- **Cold-storage config is backend-agnostic (`STORAGE_*`), the client library is not (`minio`).** The backend is Garage (S3-compatible, AGPLv3); it replaced MinIO, whose community repo was archived.
  Every env var and settings field is named `STORAGE_*` / `storage_*` so the name survives the next backend swap — read `STORAGE_ENDPOINT` as "cold-storage endpoint", not "MinIO endpoint". The pip
  dependency and import are still `minio` because that package is a *generic* S3 client, not a MinIO-only one; swapping it out would be a real code change for no benefit. Renamed 2026-08-02 (the
  vars kept their old names through the July migration). Migration runbook: `docs/garage-migration.md`.
- **The S3 client must pass `region="garage"` — the SDK default is wrong for Garage.** SigV4 binds the region into the signed credential scope (`<date>/<region>/s3/aws4_request`), so it is not
  routing metadata the server can ignore. Unset, the `minio` SDK signs with `us-east-1` (MinIO's old default, which MinIO accepted); Garage's `s3_region = "garage"` rejects that with
  `AuthorizationHeaderMalformed`. All three call sites (`archiver/src/storage.py`, `ml-analyst/src/model_store.py`, `ml/ml/upload.py`) read `settings.storage_region` (env `STORAGE_REGION`, default
  `garage`). The migration runbook set `region = garage` on the *rclone* remote but the application clients were missed, which broke every archive run from 2026-08-01 until the fix.
- **The cold-storage endpoint outlived the server behind it.** NodePort `61900` was inherited by the `garage` Service from the deleted MinIO Service, so the archiver kept pointing at
  `192.168.0.150:61900` while the backend silently changed underneath it. When cold-storage auth breaks, check *which* server answers that NodePort before suspecting the address.
- **`k8s/secrets.yaml` is gitignored and drifts from the live Secret — treat the cluster as the source of truth.** It still held the pre-migration MinIO credentials a day after the cutover, so a
  `just bootstrap` would have silently re-broken cold storage. Before applying it, diff it against the live Secret. The NAS copy of `iot-secrets` has drifted further still (it carries `HC3_*` keys
  the local file lacks), so that one must only ever be patched key-by-key — never `apply -f`.
- **Claude never reads the real secrets files — only their `.example` templates.** `k8s/secrets.yaml` → read `k8s/secrets.yaml.example`; `k8s/monitoring-secrets.yaml` → read
  `k8s/monitoring-secrets.yaml.example`. This covers every route: Read, `cat`, `grep`, `diff` and the rest. The rule is enforced by `deny` rules in `.claude/settings.local.json`. For the pre-apply
  drift check above, ask the user to run `just check-secrets` (`! just check-secrets` in the prompt) rather than diffing the file yourself. For live values, go to the cluster with
  `kubectl get secret`, and only when the task genuinely needs one.
- **Renaming an env var a running pod reads is a 5-step ordering problem, not an edit.** The manifest's `secretKeyRef` resolves at pod start, so a manifest referencing a key that does not exist yet
  yields `CreateContainerConfigError` — and with the Recreate strategy in use here, that means downtime rather than a stalled rollout. Order: (1) patch the Secret **additively** so old and new keys
  coexist, (2) build + push the image carrying the code that reads the new names, (3) apply the manifest, (4) verify the new names resolved from pod logs, (5) only then `--type json` / `op: remove`
  the old keys. Skipping step 2 is the subtle one: renaming a `pydantic-settings` field changes which env var it binds, so old images silently read empty values rather than failing loudly.
- **Garage runs `--single-node`** (v2.3.0), which auto-creates the cluster layout on first start — no manual `garage layout assign`/`apply`. Admin ops go through the `garage` CLI over RPC; the HTTP
  admin management API is left disabled (no `GARAGE_ADMIN_TOKEN`), so the exposed admin port serves only `/health` plus token-gated `/metrics`.
- **The 50Gi Garage PVC is not a real quota** — local-path provisions a hostPath bind, so `garage status` reports the whole NAS filesystem (~5 TiB) as capacity and nothing stops cold storage from
  filling it. A real ceiling has to come from `garage layout assign -c <size>` or a QNAP-side quota.
- **`ensure_tables()` resilience guard** — system-state tables (profiles, global_variables) are created in both `init.sql` (primary) and idempotently by the ingester at startup via
  `CREATE TABLE IF NOT EXISTS`.
- **Weather Bridge exists because HC3's MQTT library can only publish**, not subscribe. The bridge subscribes to Zigbee2MQTT, caches the latest payload in memory, and serves it via HTTP for HC3
  QuickApp polling.
- **Smoke sensor is battery-tracking only, with no HC3 presence at all.** Unlike WS90, it has no Weather Bridge cache, no HC3 QuickApp/child device, and no HC3-side automation (no push
  notifications, no alarm-partition integration). The ingester subscribes directly to its Z2M topic and stores only the `battery` field to `sensor_readings` (`Z2M_SMOKE_MAP` in
  `ingester/src/models.py`); the `smoke`/`battery_low` fields it publishes are read off the wire but never persisted or acted on. This was a deliberate scope-down (2026-08-14) from an earlier
  design that also bridged smoke-alarm state to HC3 via `FibaroSmokeBridge`/`FibaroSmokeAlert` QuickApp+scene — those files were removed.
- **A Sonoff plug migrated from HC3 to Zigbee2MQTT keeps its HC3 device ids.** HC3 registers each of these plugs as *three* devices — the plug plus an `AMP meter` and a `VOLT meter` child on
  adjacent ids (181/182/183 fridge, 185/186/187 computers, 189/190/191 dryer+ac, 193/194/195 washing, 206/207/208 midea; the older FGWP102 `PLUG dishes` (61) has no meter children). The washing
  machine's triplet was a *Z-Wave* plug, replaced in-place by a Sonoff on 2026-09-09 — the ids were reused anyway, so the per-program energy baselines stay resolvable, but note it is a different
  physical device across that boundary, not a re-paired one. `Z2M_PLUGS` maps
  one Z2M `friendly_name` onto that same id triplet, and `Z2M_PLUG_MAP` reproduces the HC3 property vocabulary exactly — `power` (W) and `energy` (kWh) on the plug, a bare `value` in `A` / `V` on the
  meters. A fresh id would start a new series and orphan every reading written before the cutover, breaking the fridge duty-cycle and washing-machine energy analyses that depend on continuity. The
  one addition is `state` (`"on"`/`"off"`, text), which HC3 never published — it separates "switched off" from "drawing 0 W". Config is validated eagerly at startup (unknown/missing keys, duplicate
  `friendly_name`, duplicate device id); the duplicate-id check matters most, since two plugs sharing an id interleave two appliances into one series that cannot be separated afterwards. While a plug
  is briefly paired to *both* HC3 and Z2M, both paths write the same ids — duplicate rows, no gap, no corruption.
- **Z2M plug readings are ingested on change only, and plug liveness lives in the metric, not in the rows.** Zigbee2MQTT reports on a timer (~10s) whether or not anything happened; HC3's
  `FibaroMQTTBridge` published a plug property only when it changed (its `lastValues` diff). Unfiltered that is ~43k rows/day *per plug*, against ~29k/day for the entire platform pre-migration, so
  `changed_readings()` in `mqtt_client.py` replicates the Lua diff — a reading equal to the last one written for that `(device_id, property)` is dropped. The first value after a pod restart *is*
  written (unlike the Lua, which swallows it as a baseline), or a restarted ingester would hold no record of current state until something changed. The consequence: a plug idling at a steady 0 W
  writes nothing, so row recency can no longer distinguish "quiet" from "offline" — `ingester_last_plug_update_timestamp_seconds{plug}` is therefore set on every parsed message, not just the ones
  that wrote, and is what any staleness alert must watch.
- **Migrating a plug to Z2M resets device-side state — reporting intervals *and* the energy counter.** Pairing clears `configured_reportings`, so a freshly migrated plug reverts to Z2M's ~10s
  defaults (the ~43k rows/day case) until the intervals are re-applied; the per-attribute targets are in `ingester/README.md` § Migrating a plug. `genOnOff.onOff` carries `max_report_interval: 900s`
  on purpose — a guaranteed 15-minute report that the change filter drops (zero rows) but that keeps `ingester_last_plug_update_timestamp_seconds` fresh, so liveness does not depend on the device's
  incidental chattiness. Re-pairing also zeroes the plug's cumulative `energy` counter while the pre-migration series ends wherever it had reached (device 210: 12.22 kWh on 2026-08-29) — the reused
  device id makes the series look continuous, so any diff-based kWh analysis spanning a cutover must read a negative delta as a counter reset, not consumption.
- **Plugs need their own normalizer, not `Z2M_WEATHER_MAP`'s shape.** `normalize_z2m()` fans a payload out to one synthetic device per field (`base_id + offset`), which suits the WS90's 18
  single-value children. A plug instead writes several properties onto a few *real* device ids, so it goes through `normalize_z2m_plug()` and a separate `Z2M_PLUGS` registry in `mqtt_client.py`.
- **Midea Bridge uses `hostNetwork: true`** — Midea LAN protocol requires direct L2/L3 access to AC units on the local network. Per-device async locks prevent race conditions during concurrent state
  queries and commands.
- **Midea Bridge writes `ac_started`/`ac_stopped` facts directly via asyncpg, bypassing the API's fact engine** — the fact engine's cooldown + lookback model fits threshold rules over the latest
  reading, not state-transition events: with a cooldown, two transitions inside the window silently drop the second; with `cooldown_seconds: 0`, the same transition re-fires every cycle. The bridge
  detects transitions itself (poll loop + command handler feed one `SessionTracker`) and writes the resulting fact once.
- **Midea Bridge registers its own HC3 device (109) in `devices`, retrying every poll cycle** — the ingester only registers devices that publish over MQTT, and the Midea QuickApp parent never does.
  `facts.device_id` has an FK to `devices`, so the bridge upserts device 109 itself at the top of the poll loop before any fact can reference it. Registration is *not* one-shot at startup: a single
  failed attempt would make every later fact insert violate the FK for the life of the pod, and there is no "fall back to `device_id` NULL" path — the mapping comes from `MIDEA_DEVICES`, which is
  found whether or not the upsert landed. Until registration succeeds, a mapped device's facts are logged-and-dropped, not queued.
- **Midea Bridge trusts `device.online`, not exceptions, to detect an unreachable unit** — msmart's `BaseDevice._send_command()` catches `ProtocolError`/`TimeoutError` and returns `[]`, so
  `AirConditioner.refresh()` and `.apply()` never raise on a network failure; they no-op and leave every state property at its previous value. `get_state()` and `send_command()` therefore check
  `device.online` after each exchange and return `None` when it is false. Without that, a command to an offline unit would echo back the values just assigned locally and write a fact (e.g.
  `ac_stopped`) for a transition that never happened. An unacknowledged command answers HC3 with HTTP 502, never `success: true`.
- **LLM Analyst A/B is shadow-mode, and is currently switched off (`CLAUDE_ENABLED=0`, 2026-09-09).** The local model always authors the stored `facts` row; when the arm is on, Claude (Haiku 4.5)
  runs the same prompt in parallel and its output lands only in `llm_ab_runs`, paired by `run_id` — it never blocks or replaces the local path. The flag gates both ends (the `claude_consumer`
  task in `main.py` and the enqueue in `runner.py`), so disabling it is an env flip, not a code change; the code and the `llm_ab_runs` history stay in place. Local runs are still logged to
  `llm_ab_runs` with `provider = 'local'`, so latency/NO_INSIGHT tracking survives the shutoff — only the `claude` rows stop.
- **LLM Analyst tuning is bounded by the pod's cgroup, not the model** — `MODEL_THREADS` must leave headroom under `limits.cpu` (llama.cpp spin-waits at a barrier between tensor ops, so exceeding the
  quota stalls *every* thread), and `limits.memory` must exceed anonymous memory (weights + KV cache) *plus* page cache for the mmap'd GGUF, or the cgroup evicts model pages mid-inference. Both
  failure modes are silent — no OOM, no error, just slow. Diagnose with `/sys/fs/cgroup/cpu.stat` (`throttled_usec` ÷ `usage_usec`) and `/sys/fs/cgroup/memory.events` (a rising `max` with
  `oom_kill 0`). See `llm-analyst/README.md`.
- **Prompt caching is instrumented on both arms, and dormant on Claude by design** — the Claude system block carries a `cache_control` breakpoint, but `claude-haiku-4-5` has a **4096-token minimum
  cacheable prefix** and prompts here peak near 2.6k, so the API silently declines to cache (zeros, no error). Making it fire needs both a lower-floor model *and* a bigger prefix, which would give
  Claude more context than the local arm and invalidate `llm_ab_runs` as a model comparison. The local arm needs no configuration: llama.cpp always reuses the resident KV prefix. Both are measured via
  `cache_read_tokens`/`cache_write_tokens` and the `llm_prompt_tokens_{cached,uncached}_total` counters. **The two providers count prompt tokens in opposite directions** — Claude's `input_tokens`
  excludes cache reads, llama.cpp's includes the reused prefix; use `prompt_token_split()` rather than summing raw columns. See `llm-analyst/README.md` § Prompt Caching.
- **KV cache can outweigh the model weights** — attention shape matters more than parameter count when sizing a pod. Qwen3-4B uses grouped-query attention (8 KV heads) for ~144 KiB/token; the previous
  Phi-3.5 Mini used full MHA (32 KV heads) for ~384 KiB/token, so its cache alone exceeded its own weights.
- **A whole-house power loss blocks the platform on DNS, not on k3s.** `k3s` and the `zigbee2mqtt` systemd unit (Pi-native, not a pod — it bridges the Zigbee dongle to `mosquitto`) are both correctly
  `enabled` with working restart policies (`Restart=always` / `on-failure`) and come back on their own after a reboot — that part was never broken. The actual gap: the Pi runs its own DNS
  (Pi-hole + Unbound, `/etc/resolv.conf` points at `192.168.0.219` — itself), and after a full power outage the router/WAN can take much longer than the Pi to come back, so external DNS (`registry-1.docker.io`) can
  stay unresolvable for ~20 minutes after the node is otherwise up. Every pod on a `:latest` tag defaulted to `imagePullPolicy: Always`, so kubelet refused to start them from the already-cached local
  image and sat in `ImagePullBackOff` for that whole window — `zigbee2mqtt` got caught in the blast radius only because its first action on start is an MQTT connect to `mosquitto`, which was itself
  stuck pulling. Main-container images now use `imagePullPolicy: IfNotPresent` so a cold boot with no DNS still starts from cache; `db.yaml`/`db-dr.yaml`/`db-dr-sync.yaml` are the deliberate exception
  (multi-arch `buildx --push` doesn't yield a local image to pin a digest from — see below — and an unattended stale-code restart on the primary DB is worse than a slow one).
  **The blast radius extends past the platform**: the ASUS router uses the Pi's Pi-hole as its DNS server with no fallback, so whenever the Pi is down, every device on the LAN loses internet
  access too — not just cluster image pulls. Confirmed 2026-08-30 when a Sonoff smart plug (device 210) powering both the Pi5 and the HC3 hub cut out for 31 hours; see the plug incident below.
- **Never power the Pi5 (or anything the monitoring stack depends on, including HC3) from a smart plug the platform is also trying to monitor.** Device 210, a Sonoff S60ZBTPG, powered both the
  Pi5 and HC3 and cut out twice in one week — including a 31-hour outage (2026-08-29 09:01 UTC → 2026-08-30 16:03 UTC) — with **zero trace in either TimescaleDB or HC3's own debug log**, because
  both would-be witnesses lose power in the same instant as the thing they'd be logging. Root cause was never established (flat 17-20W draw ruled out overload protection; the timing didn't match
  the Sonoff "inching" firmware bug some units exhibit, whose own timeout register is a 16-bit half-second counter and physically cannot represent a multi-hour outage; HC3's Zigbee integration
  exposes no raw-command path to that setting either way — `api.get` on the Zigbee node and coordinator devices returns empty `actions`/`properties`). Device 210 was removed from the circuit
  2026-08-30. `pi5-watchdog/` (repo root) is a standalone script for an external machine (not the Pi5) to log exact outage timestamps if a similar single point of failure recurs.
- **`IfNotPresent` on a mutable `:latest` tag needs something else to force freshness, or deploys silently go stale.** `just push` now greps the pushed digest out of `docker push`'s own output
  (`sha256:...`) into `.just-cache/<app>.digest`; `just deploy` reads it back and runs `kubectl set image deployment/<app> <app>=...@sha256:...`, which pulls exactly that content regardless of pull
  policy. `kubectl apply` alone would not have done this — it reapplies the same `:latest` string every time, so under `IfNotPresent` a `rollout restart` after `just build-deploy` could have kept
  running the old cached bits. No digest cached (fresh clone, deploy without a preceding push) falls back to the old apply + bounce.
- **The mailer is a pure formatter, and its startup catch-up needs a dedupe guard the other schedulers do not.** It derives nothing: every sentence in a daily email is an existing `facts.description`
  (llm-analyst prose, ml-analyst detections, fact-engine events). The pattern it *cannot* copy from the archiver is "run once on startup to catch up" — re-uploading a Parquet file is idempotent,
  re-sending an email is not, so every pod restart, image push and node reboot would mail again. Two guards: the self-created `mailer_sent_reports` table (`PRIMARY KEY (report_type, period_key)`,
  claimed with `INSERT ... ON CONFLICT DO NOTHING RETURNING` **before** sending, so the failure mode is at-most-once), and `MAIL_MAX_CATCHUP_HOURS` (12) which drops anything more overdue than that.
  `release_report` carries `AND sent_at IS NULL`: without it a crash after `mark_report_sent` would un-claim a *delivered* email and the next tick would re-send it. `mailer_last_run_timestamp` is set
  on every completed tick, including ones where dedupe skipped, or `MailerStale` would fire on every quiet day.
- **A plain `SUM` over `plug_power_hourly` is NOT energy, because plug readings are change-only.** An hour with no row means "power unchanged since the last reading" — not zero, not missing. Summing
  `avg_power` therefore silently drops every idle hour: the fridge measures 44 kWh that way against ~54 kWh computed correctly. LOCF-ing the hourly *average* is equally wrong in the other direction —
  it carries a run-hour average into idle hours and scored the washing machine at 63.7 kWh/month, an order of magnitude high. The fix is `plug_energy_hourly` (added 2026-09-25, migration `011`), a
  second aggregate carrying `LAST(value_num, time)` so each empty hour can be gap-filled with the last *reported wattage*. It is a separate aggregate because a continuous aggregate's select list
  cannot be altered and `plug_power_hourly` is still read by the API (ml-analyst and `ml/` moved to `plug_energy_hourly` on 2026-09-30). Three guards make it honest: the carry is **capped at 24h** (past that the plug is assumed offline and the hours
  are counted unmeasured, or device 210 — removed from the circuit 2026-08-30 — would "consume" its last wattage forever); a **partly-recorded previous month suppresses the month-over-month delta**
  (the aggregate can only backfill from raw, which is dropped at 30 days, so the month before it existed is partial and an unguarded delta announces a ~200% jump that never happened); and the trend
  chart drops months more than 10% unmeasured. Gaps are reported, never extrapolated — scaling `kwh / coverage` to "correct" for them manufactures energy. The email says "metered appliances", never
  "total power" — seven plugs are not the house.
- **Plug ML trains and scores on the same gap-filled series, duplicated in two places.** `ml/ml/energy.py` (training) and `ml-analyst/src/energy.py` (inference) each implement the mailer's carry-forward
  with one addition — an idle plug (≤ 5 W) keeps carrying past the 24h cap, or the washing machine's idle days read as "offline". Change both or neither: a model scored on a different series
  definition than it was trained on mis-scores silently. Training extends `plug_energy_hourly` backwards from the Garage Parquet archive. Cycle appliances (active < 10% of hours: washing machine,
  dishwasher) get no hourly anomaly model — on idle-dominated data every wash looks anomalous; their cycles are classified instead, against programs k-means learns from each appliance's own
  history (`ml/ml/programs.py`, named from the benchmark table in `train.py`). Cycle extraction (`cycles.py`, carry-forward energy) is the same kind of duplicated pair as `energy.py`, and the old
  integrator it replaced under-reported every `wash_cycle_summary` before 2026-09-30 by 27–43%. Daily kWh forecasts (`ml_forecast_energy`) are backtest-selected baselines, not a learned regressor, which
  lost on every plug. See `ml/README.md`.
- **Room thermal performance is computed by ml-analyst, not judged by the LLM.** The old llm-analyst `room_thermal`
  prompt got one 24h avg/min/max per sensor and was asked how closely rooms track outdoors and whether door events
  correlate — unanswerable from that input (no time series, no events, heating ignored). It returned NO_INSIGHT 396/401
  times and the 5 stored insights reasoned backwards ("warmer than outdoors → poor insulation"). Now
  `ml-analyst/src/thermal.py` fits a per-room overnight Newton-cooling rate on steps with no heating, A/C or opening,
  compares it with the room's own 14-night baseline, and lists openings-while-heating / Tado open-window / A/C-vs-radiator
  events, as one `ml_thermal_room` fact per room per day; llm-analyst only narrates rooms that carry a flag or event and
  makes **no LLM call** for the rest. Three gates came from a 30-night backtest against real data: a flag needs a measured
  drop ≥ 0.5°C (a quiet night here falls 2–3 sensor quanta, so k alone is noise), a flag in ≥ half the rooms the same
  night is weather (`house_wide`), and a long opening only counts at ≤ 10°C outdoors. Series are change-only, so they are
  sampled by LOCF on a time grid — never averaged by row (the fridge 95%-duty mistake). See `ml-analyst/README.md`.
- **Tado heating state comes from tado-local directly, not via HC3.** The HC3 Tado QuickApp writes
  `thermostatOperatingState` onto `com.fibaro.temperatureSensor` children, which have no such property, so heating state
  was silently dropped. The ingester's `TadoPoller` reads `GET /zones` every 60s and writes `heating`, `target_temp`,
  `mode`, `window_open` change-only onto each zone's existing HC3 `THERMO <name> setpoint` child id (`TADO_ZONES`, the
  `Z2M_PLUGS` id-reuse idea). `window_open` is the valves' open-window detection, which tado-local gets from the Tado
  cloud API. tado-local is reached at `192.168.0.219:30805` (NodePort): the ClusterIP refused pod connections.
- **`devices.device_type` is the first word of the device name, on every write path** (`device_type_from_name()`). The
  battery poller passed HC3's type string, which fell back to `MISC`, so every battery device (doors, motion, …) flipped
  to MISC at 16:10 UTC daily until its next MQTT message — invisible to any query filtering on `device_type`. Name new
  window sensors `WINDOW <room>`; `WINDOW` and `THERMO` are `DeviceType`s.
- **Batteries get a replacement forecast, never an anomaly.** HC3 batteries are polled once a day and report in coarse
  2–4 point steps, so `batteries_drain.daily_drain` (MAX − MIN *within* a day) is 0 on most days and a whole step on the
  rest. Averaging only its non-zero days (the old llm-analyst/mailer `days_remaining`) overstated drain several times,
  and the IsolationForest on it flagged flat batteries as `ml_anomaly_battery` every hour — both removed 2026-10-04.
  ml-analyst's `src/battery.py` now fits each battery's level series (current battery only, recency-weighted trend +
  a 14-day fit for the discharge knee, target 10%) and writes one `ml_forecast_battery` fact per device per day; the
  llm-analyst battery prompt, room digests, the mailer and the dashboard's battery cards read those facts and compute
  nothing. Do not reintroduce a rate from `daily_drain`.
- **A continuous aggregate snapshots `device_name`/`room_name` per bucket, so a rename splits one device into two rows forever.** `plug_power_hourly` carries both names for device 189 (`PLUG dryer` →
  `PLUG dryer+ac`) and device 210 (`PLUG tv` → `PLUG dell_charger`), which showed up as duplicate appliances in the first energy report. `plug_energy_hourly` deliberately omits both columns; join
  `devices` at query time, which is the authority anyway (the ingester upserts it on every message).
- **`sensor_hourly` does not exist.** It is referenced in this file, `README.md` and `ARTCHITECTURE.md` as a continuous aggregate, but is in neither `db/init.sql` nor any Alembic migration. The real
  rollups are `temp_hour_avg`, `humid_hourly`, `motion_hourly`, `hue_lights_hourly`, `batteries_drain`, `exterior_sensors`, `wind_direction_hourly`, `plug_power_hourly`, `plug_current_hourly` and
  `plug_voltage_hourly`. Do not write a query against `sensor_hourly`.
- **`llm-analyst` and `archiver` do not use APScheduler**, despite the tree above listing it for llm-analyst. Both hand-roll `_seconds_until(...)` + `await asyncio.sleep(...)` in UTC; only `ingester`
  uses `AsyncIOScheduler`. `mailer` follows the sleep-loop pattern. Use llm-analyst's parameterised `_seconds_until(hour, minute=0, now=None)` — the injected clock is what makes it unit-testable.

## Project Structure

```
iot-sensor-platform/
├── justfile                             # Build, push, and deploy automation (just CLI)
├── pyproject.toml / uv.lock            # Monorepo dev dependencies (uv)
├── k8s/                                 # Kubernetes manifests (namespace: iot)
│   ├── namespace.yaml
│   ├── secrets.yaml / secrets.yaml.example
│   ├── db.yaml
│   ├── mosquitto.yaml
│   ├── garage.yaml                      # Cold storage (QNAP cluster — apply with `--context default`)
│   ├── ingester.yaml
│   ├── api.yaml
│   ├── archiver.yaml
│   ├── weather-bridge.yaml
│   ├── midea-bridge.yaml
│   ├── service-monitor.yaml             # Prometheus ServiceMonitor for iot services
│   ├── prometheus-rules.yaml            # PrometheusRule CRD: cold-storage down, ArchiverStale, ArchiverRunFailed
│   ├── grafana-alerts.yaml              # Grafana unified alerting: contact points + alert rules (ConfigMap sidecar)
│   └── monitoring-secrets.yaml.example # Template for monitoring secrets (ALERT_EMAIL_TO etc.)
├── db/
│   ├── init.sql                         # Full TimescaleDB schema (source of truth)
│   └── Dockerfile                       # timescale/timescaledb:latest-pg17 + init.sql baked in
├── mosquitto/
│   ├── config/mosquitto.conf            # Dual listener config
│   └── entrypoint.sh                    # Generates passwd from env vars
├── ingester/                            # MQTT subscriber + daily battery poller
│   ├── Dockerfile
│   ├── requirements.txt                 # aiomqtt, asyncpg, httpx, APScheduler, prometheus-client
│   └── src/
│       ├── config.py                    # pydantic-settings, builds postgres_dsn; PlugConfig + eager Z2M_PLUGS validation
│       ├── models.py                    # MQTTSensorMessage, MQTTProfileMessage, MQTTVariableMessage, NormalizedReading, normalize_mqtt(), normalize_z2m(), normalize_z2m_plug()
│       ├── db.py                        # asyncpg pool, ensure_tables, upsert_device, upsert_profile, upsert_variable, insert_reading, log_error
│       ├── mqtt_client.py               # Subscribe fibaro/# + zigbee2mqtt/#, route system topics + Z2M sensors/plugs, parse, normalize, change-filter plugs, ingest, touch health, set staleness gauges
│       ├── battery_poller.py            # BatteryPoller: daily HC3 REST poll for batteryLevel + dead only (no general MQTT fallback)
│       ├── tado_poller.py               # TadoPoller: tado-local /zones every 60s → heating/target_temp/mode/window_open (change-only)
│       ├── metrics.py                   # Prometheus counters/gauges: mqtt msgs, readings, last_{fibaro,weather_station,smoke_sensor}_update_timestamp, last_plug_update_timestamp{plug}
│       └── main.py                      # Async main: pool → APScheduler (battery poll) → MQTT loop with reconnect
├── api/                                 # FastAPI query/processing API
│   ├── Dockerfile                       # Runs: alembic upgrade head && uvicorn
│   ├── requirements.txt                 # fastapi, sqlalchemy[asyncio], alembic, pyyaml
│   ├── alembic.ini
│   ├── alembic/
│   │   ├── env.py                       # Async migrations, filters _timescaledb schemas
│   │   └── versions/
│   │       ├── 001_initial_stamp.py
│   │       ├── 002_add_profiles_variables_scenes.py
│   │       └── 003_drop_scenes.py
│   └── app/
│       ├── config.py                    # Settings: database_url, mqtt_broker, rules_file
│       ├── database.py                  # create_async_engine, async_sessionmaker, get_db dependency
│       ├── main.py                      # FastAPI factory with lifespan (init_db, fact engine task)
│       ├── models/
│       │   ├── __init__.py              # Base declarative, imports Device/SensorReading/Fact
│       │   ├── device.py                # Device ORM
│       │   ├── reading.py               # SensorReading ORM (composite PK workaround)
│       │   ├── fact.py                  # Fact ORM (metadata_ alias, composite PK time+id)
│       │   ├── sensor_hourly.py         # SensorHourly read-only view (_ViewBase)
│       │   ├── profile.py               # Profile ORM
│       │   └── global_variable.py       # GlobalVariable ORM
│       ├── schemas/                     # Pydantic response models (from_attributes=True)
│       ├── routers/
│       │   ├── health.py                # GET /health (DB + MQTT TCP check, 503 on degraded)
│       │   ├── devices.py               # GET /devices, GET /devices/{id}
│       │   ├── readings.py              # GET /readings, GET /readings/latest
│       │   ├── facts.py                 # GET /facts
│       │   └── aggregates.py            # GET /aggregates/hourly
│       ├── services/
│       │   ├── fact_engine.py           # YAML hot-reload, parameterized SQL, per-device cooldown
│       │   └── aggregation.py           # Query sensor_hourly continuous aggregate
│       └── rules.yml                    # Fact engine rules
├── archiver/                            # Cold storage exporter
│   ├── Dockerfile
│   ├── requirements.txt                 # asyncpg, minio, pyarrow, structlog, prometheus-client
│   └── src/
│       ├── config.py                    # pydantic-settings: postgres + STORAGE_* + schedule
│       ├── storage.py                   # S3 client (minio SDK → Garage), bucket init, upload_parquet
│       ├── exporter.py                  # Query DB → Parquet → Garage (per-table, per-day)
│       ├── metrics.py                   # Prometheus counters/gauges: runs, errors, last_run_timestamp
│       └── main.py                      # Scheduler: run on startup + daily at ARCHIVE_SCHEDULE_HOUR; exposes :9100
├── weather-bridge/                      # Zigbee2MQTT → HTTP cache for HC3
│   ├── Dockerfile
│   ├── pyproject.toml                   # aiomqtt, fastapi, pydantic-settings, structlog
│   └── src/
│       ├── config.py                    # pydantic-settings: MQTT_BROKER, MQTT_PORT, HTTP_PORT
│       ├── mqtt_listener.py             # Subscribe Z2M topic, cache latest payload in memory
│       └── main.py                      # FastAPI: /health, /api/weather/latest
├── midea-bridge/                        # Midea AC LAN control bridge for HC3
│   ├── Dockerfile
│   ├── pyproject.toml                   # msmart-ng, fastapi, pydantic-settings, structlog
│   └── src/
│       ├── config.py                    # pydantic-settings: MIDEA_DEVICES (JSON, eagerly validated), HOST, PORT, POSTGRES_*
│       ├── models.py                    # AcState, CommandRequest, CommandResponse, mode/fan-speed names
│       ├── device_manager.py            # msmart-ng connections, per-device async locks, live state (device.online guards)
│       ├── db.py                        # asyncpg pool (lock-guarded singleton), ensure_device, insert_fact
│       ├── session_tracker.py           # SessionTracker: start/stop/mode-change transitions from state snapshots
│       ├── facts.py                     # fact_type / describe / build_metadata for an AcEvent
│       ├── poller.py                    # register_devices (retried per cycle), record, poll_loop
│       └── main.py                      # FastAPI: /health, /devices, /devices/{id}/state, /devices/{id}/command
├── llm-analyst/                         # On-cluster LLM insights (llama.cpp, CPU-only)
│   ├── Dockerfile                       # Builds llama-cpp-python from source for Cortex-A76
│   ├── pyproject.toml                   # llama-cpp-python, asyncpg, anthropic, pydantic-settings
│   ├── knowledge/                       # devices.json, rooms.json — injected as prompt context
│   └── src/
│       ├── config.py                    # MODEL_PATH/CONTEXT_SIZE/THREADS, schedule, Claude A/B caps
│       ├── llm.py                       # Llama() singleton + the four system prompts
│       ├── providers.py                 # LocalProvider / ClaudeProvider behind a Provider protocol
│       ├── claude_worker.py             # Shadow-arm queue consumer
│       ├── throttle.py                  # Rolling-60s RPM/ITPM/OTPM limiter + daily cap
│       ├── analysis.py                  # Digest / anomaly / thermal / battery analyses
│       ├── runner.py                    # Pairs local + shadow runs under one run_id
│       ├── knowledge.py                 # Loads knowledge/*.json
│       ├── db.py                        # asyncpg: facts + llm_ab_runs writes
│       ├── metrics.py                   # Prometheus counters (runs, NO_INSIGHT rate)
│       └── main.py                      # APScheduler: digest 04:00, thermal 05:00, battery 06:00, anomaly :15/:45
├── ml-analyst/                          # Scikit-learn anomaly models, energy + battery replacement forecasts, room thermal (src/thermal.py)
├── mailer/                              # Daily + monthly email digests of existing facts (pure formatter)
│   ├── Dockerfile
│   ├── pyproject.toml
│   └── src/
│       ├── config.py                    # pydantic-settings; splits SMTP_HOST's "host:port", parses MAIL_TO
│       ├── schedule.py                  # pure time math: _seconds_until, local month bounds, due_reports()
│       ├── db.py                        # asyncpg connect + the mailer_sent_reports claim table
│       ├── queries.py                   # read-only fetchers → frozen dataclasses
│       ├── reports.py                   # composes queries into DailyReport / MonthlyReport
│       ├── chart.py                     # pure data → PNG bytes (Pillow)
│       ├── render.py                    # pure report → RenderedEmail(subject, html, text, images)
│       ├── message.py                   # RenderedEmail → EmailMessage (multipart/alternative + related)
│       ├── smtp.py                      # SmtpSender protocol, AioSmtpSender, LoggingSender (dry run)
│       ├── runner.py                    # claim → build → render → send → mark
│       └── main.py                      # sleep loop, :9100 metrics, signal handlers
├── tado-local/                          # Local HomeKit bridge for Tado (replaces Tado Cloud)
├── dashboard/                           # SolidJS + Vite UI served by nginx
└── fibaro/
    ├── FibaroMQTTBridge.lua             # HC3 QuickApp: MQTT publisher (sensor data + system state)
    ├── FibaroWeatherBridge.lua          # HC3 QuickApp: polls Weather Bridge HTTP, creates 7 virtual sensor children
    ├── FibaroTadoThermostatIntegration.lua  # HC3 QuickApp: Tado V3+ thermostat (OAuth2 Device Code Grant, creates child devices)
    ├── FibaroTuyaIntegration.lua        # HC3 QuickApp: Tuya Zigbee Gateway (Tuya Cloud API, HMAC-SHA256 signing)
    ├── FibaroMideaIntegration.lua       # HC3 QuickApp: polls midea-bridge, exposes AC as children, sends commands back
    ├── FibaroLlmInsightsBridge.lua      # HC3 QuickApp: polls the API for LLM insights, mirrors them into global variables
    ├── FibaroAutoCooling.lua            # HC3 Lua scene: duty-cycles the Midea A/C (run window + cooldown, AC_* global variables)
    └── tests/                           # Offline scene harnesses: stubbed fibaro/api + fake clock (`just test-lua`)
        ├── README.md
        └── autocool_harness.lua         # FibaroAutoCooling: window, deadline stop, early stop, override, instance kill
```

## Database Schema

Defined in `db/init.sql`. Tables:

- **devices** — device registry, upserted on first reading
- **sensor_readings** — hypertable, compressed after 7 days, retained 30 days (hot storage)
- **facts** — hypertable with composite PK `(time, id)`, retained 90 days. Includes `ml_forecast_battery` (ml-analyst, daily per battery device;
  `metadata.replace_by`/`days_remaining`/`drain_per_day`). Includes `ml_thermal_room` (ml-analyst, daily per room, `device_id` NULL;
  `metadata.k_per_h`/`k_baseline`/`flags`/`events`/`house_wide` — also the baseline store for the next night). Includes `ac_started`/`ac_stopped`/`ac_settings_changed` (Midea Bridge, written directly via asyncpg on A/C power/mode/settings
  transitions — not via the fact engine)
- **plug_energy_hourly** — continuous aggregate (hourly `avg_power` + `LAST(value_num, time)` per PLUG device, indefinite). The `last_power` column is what makes a correct kWh total possible over
  change-only ingestion; see Key Design Decisions. Added by migration `011`. No `device_name`/`room_name` on purpose.
- **profiles** — HC3 active profile tracking (profile_id, profile_name, active, last_seen). Regular table, no retention policy.
- **global_variables** — HC3 global variable values (name PK, value, read_only, last_seen). Regular table, no retention policy.
- **ingestion_errors** — error log for debugging
- **llm_ab_runs** — LLM A/B log (`run_id` pairs the `local` and `claude` rows for one analysis; `analysis_type`, `model`, `output`, `is_no_insight`, `input_tokens`, `output_tokens`, `latency_ms`,
  `cache_read_tokens`, `cache_write_tokens`).
  Regular table. This is the source of truth when comparing model quality or latency — query it before changing models or prompts.

## Cold Storage Layout (Garage)

Bucket: `iot-cold-storage` (configurable via `STORAGE_BUCKET` — see the naming note under Key Design Decisions)

```
iot-cold-storage/
├── sensor_readings/
│   └── YYYY/MM/DD/data.parquet       # One Parquet file per day
└── facts/
    └── YYYY/MM/DD/data.parquet
```

Parquet files use zstd compression. Schema matches the DB columns. JSONB (`metadata`) is stored as a JSON text column in Parquet.

Garage has no web console. Browse objects with `rclone ls garage:iot-cold-storage`, `mc`, or `aws s3 ls`, or inspect via
`kubectl --context default -n iot exec statefulset/garage -- /garage bucket info iot-cold-storage`.

## API Endpoints

| Method | Path                 | Description                                                    |
|--------|----------------------|----------------------------------------------------------------|
| GET    | `/health`            | DB + MQTT check (200 or 503)                                   |
| GET    | `/devices`           | List all devices                                               |
| GET    | `/devices/{id}`      | Device detail + latest readings (DISTINCT ON property)         |
| GET    | `/readings`          | Query readings (filters: device_id, property, from, to, limit) |
| GET    | `/readings/latest`   | Latest reading per device (DISTINCT ON device_id)              |
| GET    | `/facts`             | Query facts (filters: device_id, fact_type, from, to, limit)   |
| GET    | `/aggregates/hourly` | Query sensor_hourly view                                       |

OpenAPI docs: accessible via NodePort or `kubectl -n iot port-forward svc/api 8000:8000`, then `http://localhost:8000/docs`.

## Supported Device Types

Z-Wave sensors, Fibaro motion/door/window/flood sensors, Fibaro smart sockets/wall plugs (FGWP102), Philips Hue lights (via HC3 bridge plugin), Sonos players, Tado thermostats (via HC3
QuickApp), Danfoss thermostats, Tuya Zigbee gateway sub-devices, generic HVAC devices, Ecowitt WS90 weather station (via Zigbee2MQTT + Weather Bridge), Tuya Zigbee smoke sensor battery level (via
Zigbee2MQTT, direct DB ingestion only — no HC3 involvement), and Midea air conditioning units (via LAN + Midea Bridge). Full list in `SUPPORTED_TYPES` (Lua). On the Python side, MQTT ingestion is type-agnostic — any device
the QuickApp publishes is normalized and stored.

## Code Conventions

- **Python 3.14**, async throughout, no blocking I/O
- **Type hints** on all function signatures
- **Relative imports** within packages: `from .config import settings`
- **structlog** for structured logging with contextual fields
- **pydantic-settings** for config (module-level `settings = Settings()` singleton)
- **Constants** in UPPERCASE: `SUPPORTED_TYPES` (Lua), `Z2M_WEATHER_MAP`, `Z2M_SMOKE_MAP`
- **Private helpers** prefixed with `_`: `_load_rules`, `_check_tcp`
- **Bool before int** in isinstance checks (bool is subclass of int in Python)
- **Parameterized queries** everywhere — no string interpolation in SQL
- **Column name aliases** for Python reserved words: `Column("property", Text, ...)`

## Common Tasks

```bash
# Bootstrap (first time) — apply namespace + secrets
just bootstrap

# Build, push, and deploy a single service (e.g. api)
just build-deploy api

# Deploy all services in dependency order
just deploy-all

# View logs
just logs ingester
just logs api
just logs archiver
just logs weather-bridge
just logs midea-bridge
just logs llm-analyst
just logs mailer

# Check LLM Analyst cgroup pressure (both failure modes are silent — see Key Design Decisions)
kubectl -n iot exec deploy/llm-analyst -- cat /sys/fs/cgroup/cpu.stat
kubectl -n iot exec deploy/llm-analyst -- cat /sys/fs/cgroup/memory.events

# Compare local vs Claude output quality and latency
kubectl -n iot exec statefulset/timescaledb -- psql -U iot_admin -d iot_sensors -c \
  "SELECT provider, model, analysis_type, count(*), round(avg(latency_ms)) avg_ms, \
   sum(is_no_insight::int) no_insight, sum(cache_read_tokens) from_cache FROM llm_ab_runs \
   WHERE ts > now() - interval '7 days' GROUP BY 1,2,3 ORDER BY 3,1;"

# Run the offline HC3 scene harnesses (needs a local `lua`)
just test-lua

# Show pod/svc/pvc status
just status

# Connect to database
kubectl -n iot exec -it statefulset/timescaledb -- psql -U iot_admin -d iot_sensors

# Test MQTT (from inside cluster or via NodePort)
mosquitto_pub -h <node-ip> -p 61883 -t fibaro/test -m '{"test": true}'

# Create new Alembic migration
cd api && alembic revision --autogenerate -m "description"

# Build and push db image for both arm64 (primary on rpi5-server) and amd64 (DR on QNAP)
just build-push-db-multiarch

# Trigger manual archive run
kubectl -n iot rollout restart deployment/archiver

# List archived files
kubectl --context default -n iot exec statefulset/garage -- /garage bucket info iot-cold-storage
rclone ls garage:iot-cold-storage/sensor_readings/

# Garage admin (NAS cluster — the --context is required, not optional)
kubectl --context default -n iot exec statefulset/garage -- /garage status
curl -s http://192.168.0.150:61903/health

# Diff local secret files against the live Secret, side by side (report-only)
just check-secrets            # vs rpi5-server
just check-secrets default    # vs the NAS cluster

# Patch a Secret key without applying the whole (drift-prone) file
kubectl -n iot patch secret iot-secrets --type merge -p '{"stringData":{"KEY":"value"}}'

# Read a live Secret value / list its keys
kubectl -n iot get secret iot-secrets -o jsonpath='{.data.STORAGE_ACCESS_KEY}' | base64 -d; echo
kubectl -n iot get secret iot-secrets -o go-template='{{range $k,$v := .data}}{{$k}}{{"\n"}}{{end}}' | sort

# Remove a stale Secret key (merge patch cannot delete)
kubectl -n iot patch secret iot-secrets --type json -p '[{"op":"remove","path":"/data/OLD_KEY"}]'
```

Run `just --list` to see all available commands.

## Adding a New Device Type

1. Add type string to `SUPPORTED_TYPES` in `fibaro/FibaroMQTTBridge.lua`
2. Add any new properties to `TRACKED_PROPERTIES` in the same file
3. Add unit mapping in `onDevicePropertyUpdated` if applicable
4. Ingestion is driven entirely by MQTT (`fibaro/#`); no per-type registration is needed on the Python side — `normalize_mqtt()` handles any device the QuickApp publishes
5. Optionally add a fact rule in `api/app/rules.yml`

## Adding a New Fact Rule

Edit `api/app/rules.yml`. Changes take effect within the next engine cycle (no restart needed). Structure:

```yaml
- name: rule_name
  fact_type: fact_type_string
  description: "{device_name}: {property} = {value}"
  cooldown_seconds: 300
  condition:
    property: sensor_property_name
    device_type: com.fibaro.xxx    # optional
    operator: gt|lt|eq|neq|any
    threshold: 30.0                # not needed for "any"
    value_field: value_num|value_text
```

## Adding a New API Endpoint

1. Create or edit a router in `api/app/routers/`
2. Add Pydantic response schema in `api/app/schemas/` if needed
3. Register the router in `api/app/main.py` via `app.include_router()`
4. Use `db: AsyncSession = Depends(get_db)` for database access

## Environment Variables

Configured as Kubernetes Secrets in `k8s/secrets.yaml` (template in `secrets.yaml.example`). Key vars:

- `POSTGRES_USER/PASSWORD/DB` — TimescaleDB credentials (used by ingester, archiver)
- `DATABASE_URL` — full asyncpg DSN (used by API only)
- `HC3_HOST/USER/PASSWORD` — Fibaro HC3 for the daily battery poller (REST)
- `MQTT_BROKER/PORT` — broker hostname and internal port
- `MOSQUITTO_USER/PASSWORD` — external listener auth (auto-generates passwd file)
- `FACT_ENGINE_INTERVAL` — seconds between fact engine cycles (default 30)
- `RULES_FILE` — path to rules YAML inside container
- `STORAGE_ACCESS_KEY/SECRET_KEY` — cold-storage (Garage) S3 Key ID / Secret key, from `garage key create`. Same key names in the Secret and in the container env (used by archiver, ml-analyst, ml)
- `STORAGE_ENDPOINT` — cold-storage endpoint (used by archiver). Cross-cluster, so node IP + NodePort: `192.168.0.150:61900`
- `STORAGE_SECURE` — whether to use TLS for the cold-storage connection (default false)
- `STORAGE_REGION` — SigV4 signing region; must match Garage's `s3_region` (default `garage`). Not optional — see Key Design Decisions
- `STORAGE_BUCKET` — cold storage bucket name (default `iot-cold-storage`)
- `GARAGE_RPC_SECRET` — Garage inter-node RPC secret (32-byte hex; required even single-node, or the pod won't start)
- `GARAGE_METRICS_TOKEN` — bearer token gating Garage's `/metrics` on the admin port. `GARAGE_ADMIN_TOKEN` is intentionally unset — that disables the HTTP admin management API.
- `ARCHIVE_AFTER_DAYS` — archive data older than N days (default 25, must be < 30 day retention)
- `ARCHIVE_SCHEDULE_HOUR` — UTC hour for daily archive run (code default 1, deployed at 7). Always set in the Secret, so the code default effectively never applies
- `MQTT_BROKER` — broker hostname (used by weather-bridge, default `mosquitto`)
- `MQTT_PORT` — broker port (used by weather-bridge, default 1883)
- `HTTP_PORT` — weather-bridge listen port (default 8090)
- `SMOKE_Z2M_DEVICE` — Zigbee2MQTT smoke sensor friendly name (used by ingester, e.g. `smoke_sensor`) — battery-only ingestion, no HC3 involvement
- `TADO_LOCAL_URL` — tado-local base URL for the ingester's Tado poller (plain env in `k8s/ingester.yaml`, `http://192.168.0.219:30805`; empty = disabled)
- `TADO_ZONES` — JSON array mapping Tado zones onto HC3 setpoint-child ids (ingester, plain env): `zone_id`, `device_id`, `name`, optional `room_id` / `room_name` (must be the HC3 room name). `TADO_POLL_INTERVAL_SECONDS` defaults to 60
- `THERMAL_HOUR_UTC` / `THERMAL_TZ` / `THERMAL_OUTDOOR_DEVICE_ID` / `THERMAL_EXCLUDE_DEVICE_IDS` — ml-analyst thermal assessment (defaults 4 / `Europe/Bucharest` / 90001 / `[110]`)
- `Z2M_PLUGS` — JSON array of Zigbee2MQTT smart plugs (used by ingester): `friendly_name`, `name`, `plug_device_id`, plus optional `amp_device_id` / `volt_device_id` / `room_id` / `room_name`. The device ids are the plug's *existing HC3* ids — see Key Design Decisions. Empty/absent = no plugs
- `MIDEA_DEVICES` — JSON array of Midea AC device configs (id, ip, port, token, key, plus optional hc3_device_id/hc3_room_id/hc3_room_name mapping to the HC3 QuickApp parent for session facts)
- `MIDEA_POLL_INTERVAL` — seconds between polls (midea-bridge, default 30, deployed at 60). Live: sets session-fact detection granularity, not reserved.
- `HOST` / `PORT` — midea-bridge listen address (default `0.0.0.0:8001`)
- `POSTGRES_HOST/PORT/USER/PASSWORD/DB` — TimescaleDB credentials (used by midea-bridge to write `ac_started`/`ac_stopped` facts; same vars as ingester/archiver)
- `MODEL_PATH` — GGUF path on the `llm-models-pvc` volume (llm-analyst, default `/models/qwen3-4b-instruct-2507-Q4_K_M.gguf`)
- `MODEL_CONTEXT_SIZE` / `MODEL_THREADS` / `MODEL_MAX_TOKENS` — llama.cpp tuning (llm-analyst, defaults 3584 / 3 / 256). `MODEL_THREADS` must leave headroom under the pod's `limits.cpu`.
- `CLAUDE_ENABLED` — enable the Claude shadow A/B arm (llm-analyst, `0` or `1`). Deployed at `0` since 2026-09-09; the remaining `CLAUDE_*` vars below are inert while it is off
- `CLAUDE_MODEL` — shadow-arm model (llm-analyst, default `claude-haiku-4-5`)
- `ANTHROPIC_API_KEY` — Claude API key for the shadow arm (llm-analyst)
- `CLAUDE_DAILY_REQUEST_CAP` / `CLAUDE_RPM` / `CLAUDE_ITPM` / `CLAUDE_OTPM` / `CLAUDE_QUEUE_MAXSIZE` — shadow-arm usage caps (llm-analyst, defaults 50 / 5 / 10000 / 4000 / 64)
- `SMTP_HOST` / `SMTP_USER` / `SMTP_PASSWORD` / `SMTP_FROM` — mailer SMTP credentials. The **same values Grafana uses**, duplicated from `monitoring-secrets` (ns `monitoring`) into `iot-secrets` (ns `iot`)
  because a Secret cannot be read across namespaces — change both or neither. `SMTP_HOST` carries **host:port** in one value, as grafana.ini consumes it
- `MAIL_TO` — mailer recipient(s), comma-separated
- `SMTP_PORT` / `SMTP_TLS_MODE` / `SMTP_TIMEOUT_SECONDS` — mailer transport (defaults 465 / `implicit` / 30). `implicit` matches port 465 + Grafana's `startTLS_policy: NoStartTLS`
- `MAIL_TZ` — timezone for the monthly report's calendar boundaries (mailer, default `Europe/Bucharest`)
- `MAIL_DAILY_HOUR` / `MAIL_DAILY_MINUTE` — daily send time, **local wall-clock in `MAIL_TZ`** (mailer, default 10:00 local = 07:00 UTC summer / 08:00 UTC winter, after llm-analyst's 06:00 UTC battery run). Was `MAIL_DAILY_HOUR_UTC` until 2026-11-03; a fixed UTC hour made the email arrive an hour early every winter
- `MAIL_MONTHLY_HOUR` / `MAIL_MONTHLY_MINUTE` / `MAIL_MONTHLY_DAY` — monthly send time, local in `MAIL_TZ` (mailer, defaults 10:30 local on day 1)
- `MAIL_MAX_CATCHUP_HOURS` — a report more overdue than this is dropped rather than sent late (mailer, default 12). Bounds the startup catch-up
- `MAIL_DRY_RUN` / `MAIL_SUBJECT_PREFIX` / `MAIL_ANOMALY_LIMIT` / `MAIL_CHART_ENABLED` — mailer content knobs (defaults 0 / `[Home]` / 15 / 1)
- `MAIL_PLUG_DEVICE_IDS` — mailer escape hatch; unset means every PLUG device in `plug_power_hourly`
