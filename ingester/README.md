# Ingester

MQTT subscriber and scheduled battery poller that writes sensor data from a Fibaro HC3 hub into TimescaleDB. Also exposes Prometheus metrics on port 9100.

## How It Fits

```
Fibaro HC3 ──MQTT:1884──▶ Mosquitto ──:1883──▶ Ingester ──▶ TimescaleDB
             ◀──REST (HC3 battery API)──────────┘   └──▶ Prometheus (:9100)
```

The ingester subscribes to `fibaro/#` and Zigbee2MQTT topics on Mosquitto and routes messages by topic. A scheduled battery poller hits the HC3 REST API once daily to collect battery levels and dead-battery status across all devices.

## MQTT Topics

| Topic Pattern                       | QoS | Retained | Action                                           |
|-------------------------------------|-----|----------|--------------------------------------------------|
| `fibaro/{deviceId}/{property}`      | 0   | No       | Sensor reading ingestion                         |
| `fibaro/system/profile`             | 1   | Yes      | Active profile upsert                            |
| `fibaro/system/variables/{name}`    | 0   | No       | Global variable upsert                           |
| `zigbee2mqtt/{smoke_friendly_name}` | 0   | No       | Smoke sensor battery-only ingestion (direct Z2M path) |
| `zigbee2mqtt/{plug_friendly_name}`  | 0   | No       | Smart plug: power/energy/state + current + voltage, onto the plug's HC3 device ids |

## Source Structure

```
ingester/
├── Dockerfile
├── pyproject.toml
├── tests/                 # pytest — run from this directory: `python -m pytest tests/`
├── tools/
│   └── configure_plug.sh  # Applies the Zigbee reporting intervals to a plug (`just configure-plug`)
└── src/
    ├── config.py          # pydantic-settings, builds postgres_dsn from individual env vars;
    │                      #   PlugConfig + eager Z2M_PLUGS validation
    ├── models.py          # MQTTSensorMessage, MQTTProfileMessage, MQTTVariableMessage,
    │                      #   NormalizedReading, normalize_mqtt(), Z2M_WEATHER_MAP, Z2M_SMOKE_MAP,
    │                      #   Z2M_PLUG_MAP, PlugRole, normalize_z2m_plug()
    ├── db.py              # asyncpg pool, ensure_tables, upsert_device, upsert_profile,
    │                      #   upsert_variable, insert_reading, log_error
    ├── mqtt_client.py     # Subscribe fibaro/#, route system topics, parse, normalize, ingest
    ├── battery_poller.py  # BatteryPoller — polls HC3 REST API for battery/dead status (daily at 16:10 UTC)
    ├── tado_poller.py     # TadoPoller — tado-local /zones every 60s: heating, target_temp, mode, window_open
    ├── metrics.py         # Prometheus counters and gauges (exposed on :9100)
    └── main.py            # Async main: pool → APScheduler (battery_poller) → MQTT loop with reconnect
```

## Configuration

| Env Var             | Description                                                  |
|---------------------|--------------------------------------------------------------|
| `POSTGRES_USER`     | TimescaleDB username                                         |
| `POSTGRES_PASSWORD` | TimescaleDB password                                         |
| `POSTGRES_DB`       | TimescaleDB database name                                    |
| `MQTT_BROKER`       | Mosquitto hostname                                           |
| `MQTT_PORT`         | Mosquitto internal port                                      |
| `HC3_HOST`          | Fibaro HC3 IP/hostname (battery poller)                      |
| `HC3_USER`          | Fibaro HC3 username                                          |
| `HC3_PASSWORD`      | Fibaro HC3 password                                          |
| `SMOKE_Z2M_DEVICE`  | Zigbee2MQTT smoke sensor friendly name (e.g. `smoke_sensor`) — battery-only ingestion, see CLAUDE.md |
| `Z2M_PLUGS`         | JSON array of Zigbee2MQTT smart plugs (see *Smart Plugs* below). Empty/absent = no plugs |
| `TADO_LOCAL_URL`    | tado-local base URL for the Tado poller (empty = disabled). Plain env in `k8s/ingester.yaml` |
| `TADO_ZONES`        | JSON array mapping Tado zones to HC3 device ids (see *Tado Zones* below). Plain env |
| `TADO_POLL_INTERVAL_SECONDS` | Tado poll interval (default 60) |

All configured as Kubernetes Secrets (`k8s/secrets.yaml`), except the `TADO_*` values, which are not sensitive.

## Tado Zones

HC3's Tado QuickApp writes heating state onto `com.fibaro.temperatureSensor` children, which have no
`thermostatOperatingState` property, so it never reached the database. The ingester now polls tado-local's `GET /zones`
directly and writes, change-only (`changed_readings()`, the plug filter), onto each zone's existing HC3
`THERMO <name> setpoint` child id:

| Property      | Value                     | Source field     |
|---------------|---------------------------|------------------|
| `heating`     | 0 / 1                     | `cur_heating`    |
| `target_temp` | °C (5 = zone off)         | `target_temp_c`  |
| `mode`        | 0 / 1                     | `mode`           |
| `window_open` | `"true"` / `"false"` text | `window_open` (valve open-window detection, via tado-local's Tado cloud poll) |

```json
[{"zone_id": 1, "device_id": 215, "name": "living", "room_id": 219, "room_name": "Sufragerie"}]
```

Validated eagerly like `Z2M_PLUGS` (unknown/missing keys, duplicate zone ids, duplicate device ids). `room_name` must be
the HC3 room name — ml-analyst ties the zone to a room's temperature sensors by it. tado-local is reached at the node IP
+ NodePort (`http://192.168.0.219:30805`): the `tado-local` ClusterIP refused connections from pods when this was built.
Liveness is `ingester_last_tado_update_timestamp_seconds` (set on every successful poll, Grafana rule *Tado Poller Stale*),
because change-only rows go quiet whenever nothing changes.

## Smart Plugs

`Z2M_PLUGS` is a JSON array, one entry per plug, hand-edited in the `iot-secrets` Secret and validated eagerly at startup:

```json
[
  {"friendly_name": "plug_fridge", "name": "fridge", "plug_device_id": 181,
   "amp_device_id": 182, "volt_device_id": 183, "room_id": 220, "room_name": "Bucatarie"}
]
```

| Key                            | Required | Meaning                                                        |
|--------------------------------|----------|----------------------------------------------------------------|
| `friendly_name`                | yes      | The Zigbee2MQTT friendly name — i.e. the topic under `zigbee2mqtt/` |
| `name`                         | yes      | Label used to build the device names (`PLUG fridge`, `AMP meter fridge`, ...) |
| `plug_device_id`               | yes      | Device id for `power` / `energy` / `state`                     |
| `amp_device_id`                | no       | Device id for `current`; omit for a plug with no meter children |
| `volt_device_id`               | no       | Device id for `voltage`; omit likewise                          |
| `room_id` / `room_name`        | no       | Written to `devices` on every upsert                            |

**Reuse the plug's existing HC3 device ids.** An HC3-paired Sonoff plug is registered as three devices — the plug plus an `AMP meter` and a `VOLT meter` child on adjacent ids (181/182/183 for the
fridge, 193/194/195 for the washing machine). Carrying those ids across to Zigbee2MQTT keeps `sensor_readings` history, fact rules and the appliance analyses continuous through the migration; a
fresh id starts a new series and orphans everything written before the cutover. The property names and units are matched to the HC3 vocabulary for the same reason: `power` (W) and `energy` (kWh) on
the plug, a bare `value` in `A` / `V` on the meters.

The validator rejects unknown/missing keys, a repeated `friendly_name`, and a device id used twice — the last is the dangerous one, since two plugs sharing an id interleave two appliances into one
series that nothing downstream can separate afterwards.

`state` (`"on"` / `"off"`, text) is new — the HC3 bridge never published relay state for these plugs. It distinguishes "switched off" from "drawing 0 W", which is exactly the distinction that was
missing during the device 210 outage.

### Change-only ingestion

Zigbee2MQTT reports on a timer (~10s for the S60ZBTPG) regardless of whether anything happened, where `FibaroMQTTBridge` published a plug property only when its value actually changed. Ingesting
every report unfiltered costs ~43k rows/day *per plug* — more than the whole platform wrote before the migration. `changed_readings()` in `mqtt_client.py` replicates the Lua bridge's `lastValues`
diff: a reading whose `(value_num, value_text)` matches the last one written for that `(device_id, property)` is dropped. The cache is per-process, so a pod restart writes one fresh row per property.

One deliberate difference from the Lua: the *first* value seen for a property is written, not swallowed as a baseline. HC3 skips it because its startup poll walks every device at once; here it is a
handful of rows per plug and skipping them would leave a restarted ingester with no record of current state until something changes.

Because a steady plug is now silent in the database, `ingester_last_plug_update_timestamp_seconds{plug="dell_charger"}` is set on **every** parsed message, not only the ones that wrote a row — it is
what separates "nothing changed" from "the plug fell off the network". Alert on that gauge, not on row recency.

The filter and the Zigbee reporting intervals compose: Z2M republishes the whole state object every ~2s because `last_seen` and `linkquality` change on every received frame, but those fields are not
in `Z2M_PLUG_MAP`, so they cost zero rows while still keeping the gauge under a minute old. Measured on device 210 with the intervals below: **~1,200 rows/day**, against ~43k unfiltered and ~6,760/day
for the HC3-paired equivalent (plug 185/186/187).

### Migrating a plug from HC3 to Zigbee2MQTT

Re-pairing resets device-side state, so each plug needs the same three steps. Nothing here is automated — it is per-device Zigbee configuration plus one Secret edit.

1. **Unpair from HC3, pair to Zigbee2MQTT**, then rename the device to a stable `friendly_name` (the MQTT topic). Avoid spaces — they work, but quote awkwardly in logs and CLI.
2. **Re-apply the reporting intervals.** Pairing clears `configured_reportings` and the device comes up on Z2M's defaults (~10s), which is the ~43k rows/day case. Targets, as set on device 210:

   | Attribute                                     | min   | max     | reportable change |
   |-----------------------------------------------|-------|---------|-------------------|
   | `customClusterEwelink.acCurrentPowerValue`    | 150s  | 65000s  | 0                 |
   | `customClusterEwelink.acCurrentCurrentValue`  | 150s  | 65000s  | 2                 |
   | `seMetering.currentSummDelivered`             | 150s  | 3600s   | 257               |
   | `customClusterEwelink.energyToday`            | 300s  | 3600s   | 50                |
   | `customClusterEwelink.energyMonth`/`Yesterday`| 600s  | 3600s   | 50                |
   | `genOnOff.onOff`                              | 0s    | **900s**| —                 |

   `just configure-plug` does all of that — one attribute at a time, read back from `bridge/devices`, up to 3 attempts with a 45s pause, printing `VERIFIED` / `MISMATCH` / `FAILED` per attribute
   and exiting non-zero if any gave up.

   `onOff`'s 900s `max_report_interval` is the deliberate one: it guarantees a report every 15 minutes even when nothing changes, so the staleness gauge cannot go stale on a healthy plug. Because the
   value is unchanged, the change filter drops it — the heartbeat costs zero rows. Leaving it at the 65000s (~18h) default makes liveness depend on the device's incidental chattiness instead, which is
   precisely the blind spot the device 210 outage exposed.
   ```bash
   just configure-plug <z2m_friendly_name>       # ingester/tools/configure_plug.sh
   ```

   Apply them **one attribute at a time and verify each against `bridge/devices`** — `configure_reporting` fails transiently on this hardware and Z2M's `status: ok` is not proof the config stuck.
   Applying all seven in a batch on device 181 returned seven `ok` responses and left every value at the converter defaults. Two of the seven then needed retries when sent individually: a
   `Bind ... failed (Delivery failed)` on one, and a bind failure plus a 10s `ZCL command ... timed out` on another, which only succeeded after a ~45s pause. Send, read back, then move on.

   **Apply them after the OTA finishes, not before.** A newly paired plug may start a firmware update immediately (Z2M auto-OTA), and the post-flash reboot resets `configured_reportings` to the
   converter defaults — silently discarding anything applied while the update was in flight. Wait for `update.state` to leave `updating` *and* give the device ~a minute to come back before configuring.

3. **Add the plug to `Z2M_PLUGS`** with its *existing HC3 device ids* (see the table above), patch the Secret and restart the ingester:

   ```bash
   kubectl -n iot patch secret iot-secrets --type merge -p '{"stringData":{"Z2M_PLUGS":"[...]"}}'
   kubectl -n iot rollout restart deployment/ingester
   ```

   The manifest marks the key `optional`, so a missing or empty `Z2M_PLUGS` is not a startup failure — but a malformed one is, deliberately.

**Remove the plug from HC3 before adding it to `Z2M_PLUGS`.** HC3 keeps publishing plausible-looking values for a device that is no longer on its network (device 181 was still emitting 117 W and
234 V for ~25 minutes after the plug had joined Z2M). Those rows land on the same device ids the Z2M path is about to write, so the two sources interleave — and unlike the brief dual-pairing case
below, HC3's numbers are *wrong*, not merely redundant. Confirm HC3 has gone quiet (`SELECT max(time) FROM sensor_readings WHERE device_id IN (...)`) before patching the Secret.

**The cumulative `energy` counter does not survive the move.** Re-pairing resets the plug's own counter to 0 while the pre-migration series ends wherever it had reached (device 210: 12.22 kWh on
2026-08-29). Reusing the device id makes the series *look* continuous, which is what makes this easy to miss: `power`, `current` and `voltage` are instantaneous and carry over cleanly, only `energy`
steps backwards. Any diff-based kWh analysis spanning a plug's cutover date must treat a negative delta as a counter reset rather than real consumption.

While a plug is briefly paired to *both* HC3 and Z2M, both paths write the same device ids — duplicate rows, no gap, no corruption.

## Key Design Decisions

- **`devices.device_type` is always the first word of the name** (`device_type_from_name()`), on every write path. The
  battery poller used to pass HC3's own type (`com.fibaro.doorSensor`), which is not a `DeviceType` and fell back to
  `MISC` — every battery device flipped to MISC at 16:10 UTC until its next MQTT message, and dropped out of every
  query filtering on `device_type` in between (found 2026-10-14: DOOR main was MISC).

- **Raw asyncpg** (no ORM) — write-only workload, lightweight.
- **DSN built from individual `POSTGRES_*` env vars**, not a single `DATABASE_URL`.
- **`ensure_tables()` resilience guard** — system-state tables (profiles, global_variables) are created idempotently at startup via `CREATE TABLE IF NOT EXISTS`, in addition to `init.sql`.
- **Battery poller** runs via APScheduler (daily cron at 16:10 UTC), polling the HC3 REST API for battery levels and dead-battery flags across all devices.
- **Prometheus metrics** exposed on port 9100 (messages ingested, MQTT reconnect count, connection status).
- **Bool before int** in `isinstance` checks (bool is a subclass of int in Python).
- **Plugs get their own normalizer.** `normalize_z2m()` fans a payload out to one synthetic device per field (`base_id + offset`), which is right for the WS90. A plug instead writes several
  properties onto a few *real* HC3 device ids, so it goes through `normalize_z2m_plug()` and a separate `Z2M_PLUGS` registry in `mqtt_client.py`.
- **Plug readings are change-filtered, and plug liveness lives in the metric.** See *Change-only ingestion* above — the DB holds transitions, the Prometheus gauge holds the heartbeat.

## Dependencies

aiomqtt, asyncpg, httpx, APScheduler, prometheus-client, pydantic-settings, structlog

## Build & Deploy

```bash
just build-deploy ingester
just logs ingester
```

Depends on: **mosquitto**, **timescaledb**