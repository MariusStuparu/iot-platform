# Midea Bridge

FastAPI bridge for Midea air conditioning units, exposing a REST API for Fibaro HC3 integration.

## How It Fits

```
Midea AC Units (LAN) ◀──▶ Midea Bridge (:8001) ◀── Fibaro HC3 (Lua QuickApp)
                           msmart-ng protocol
```

The bridge connects to Midea AC units over the local network using the `msmart-ng` library (reverse-engineered Midea protocol). It authenticates at startup and provides REST endpoints for state queries and command execution. It also polls each unit's state, detects power/mode transitions, and writes them to TimescaleDB as `facts` — see [A/C Session Facts](#ac-session-facts) below.

## Endpoints

| Method | Path                           | Description                                                     |
|--------|--------------------------------|-----------------------------------------------------------------|
| GET    | `/health`                      | Health check for K8s probes                                     |
| GET    | `/devices`                     | List all initialized device IDs                                 |
| GET    | `/devices/{device_id}/state`   | Get current AC state (power, mode, temps, fan, swing, humidity) |
| POST   | `/devices/{device_id}/command` | Send command (power, mode, temp, fan, swing); 502 if the unit does not acknowledge |

OpenAPI docs at `/docs` when the service is running.

## Source Structure

```
midea-bridge/
├── Dockerfile
├── pyproject.toml
└── src/
    ├── config.py          # pydantic-settings, parses MIDEA_DEVICES JSON array, Postgres settings
    ├── models.py          # AcState, CommandRequest, CommandResponse
    ├── device_manager.py  # msmart-ng AirConditioner connections, per-device async locks,
    │                      #   device init, state queries, command execution
    ├── db.py              # asyncpg pool, ensure_device (HC3 devices FK), insert_fact
    ├── session_tracker.py  # SessionTracker: detects start/stop transitions from state snapshots
    ├── facts.py            # fact_type / describe / build_metadata for AcEvent
    ├── poller.py           # register_devices, record (tracker → fact write), poll_loop
    └── main.py             # FastAPI app, route definitions, lifespan (device init + poll loop), uvicorn
```

## Configuration

| Env Var               | Default        | Description                                                        |
|------------------------|----------------|--------------------------------------------------------------------|
| `MIDEA_DEVICES`        | `[]`           | JSON array of device objects (see below)                           |
| `MIDEA_POLL_INTERVAL`  | `30`           | Poll interval in seconds — live: sets session-fact detection granularity (see below), not just a reserved knob |
| `HOST`                 | `0.0.0.0`      | Bind address                                                        |
| `PORT`                 | `8001`         | Bind port                                                           |
| `POSTGRES_HOST`        | `timescaledb`  | TimescaleDB host, for writing session facts                        |
| `POSTGRES_PORT`        | `5432`         | TimescaleDB port                                                    |
| `POSTGRES_USER`        | `postgres`     | TimescaleDB user                                                    |
| `POSTGRES_PASSWORD`    | `""`           | TimescaleDB password                                                |
| `POSTGRES_DB`          | `iot_sensors`  | TimescaleDB database name                                           |

### `MIDEA_DEVICES` format

```json
[
  {
    "id": 1234567890,
    "ip": "192.168.1.100",
    "port": 6444,
    "token": "hex_token_string",
    "key": "hex_key_string",
    "hc3_device_id": 109,
    "hc3_room_id": 219,
    "hc3_room_name": "Living Room"
  }
]
```

Token and key are hex strings obtained from device pairing. Port defaults to 6444.

The `hc3_*` fields are optional and map this Midea unit to its HC3 QuickApp parent device for session facts (see [A/C Session Facts](#ac-session-facts)). Omitting them still writes facts, just with `device_id` NULL.

### Device Discovery

Use [`msmart-ng`](https://github.com/mill1000/msmart-ng) to obtain the `id`, `token`, and `key` for each device:

```bash
# Install msmart-ng
pip install msmart-ng

# Discover devices on the local network — returns id, ip, port
msmart-ng discover

# Retrieve token and key via Midea cloud authentication
msmart-ng discover --account <midea_email> --password <midea_password>
```

- `id` is the Midea cloud device ID (large integer)
- `token` and `key` are hex-encoded strings returned by the cloud auth step
- LAN-only discovery returns id/ip/port but not token/key — you need the `--account` flag
- Ensure your machine is on the same subnet as the Midea devices

## A/C Session Facts

The bridge writes three fact types to TimescaleDB:

- **`ac_started`** — the unit turned on, or switched to a new operational mode.
- **`ac_stopped`** — the unit turned off, or is about to switch mode (paired with an `ac_started` for the new mode).
- **`ac_settings_changed`** — the target temperature and/or fan speed changed mid-session. Does not split the session — the eventual `ac_stopped` still reports the whole run's `duration_seconds`.

A "session" is a contiguous stretch of power=on at a constant mode; setpoint and fan-speed changes alone do not end one. `SessionTracker` (`src/session_tracker.py`) derives four transitions from the stream of state snapshots:

| Transition       | Reason (`metadata.reason`) | Facts emitted                        |
|-------------------|-----------------------------|---------------------------------------|
| Power on          | `power_on`                  | one `ac_started`                      |
| Power off         | `power_off`                 | one `ac_stopped` (with `duration_seconds`) |
| Mode change       | `mode_change`                | `ac_stopped` for the old mode, then `ac_started` for the new one |
| Settings change   | `settings_change`            | one `ac_settings_changed`             |

On the process's first observation of a device, the tracker records a baseline without emitting anything — a bridge restart never fabricates a spurious start for a unit that was already running.

No `ac_settings_changed` is ever emitted for two cases that might look like one: while the unit is off (there is no active session for the change to belong to), and on the same poll as a mode change (the mode change's `ac_stopped`/`ac_started` pair already carries the new setpoint/fan speed, so a same-cycle settings fact would be redundant).

`describe()` renders one of three forms for `ac_settings_changed`, depending on what changed:

- Setpoint only: `"{device} ({room}): setpoint {previous:.1f} → {new:.1f}°C"`
- Fan only: `"{device} ({room}): fan {previous_name} → {new_name}"`
- Both: `"{device} ({room}): setpoint {previous:.1f} → {new:.1f}°C, fan {previous_name} → {new_name}"`

Starts and stops render as:

- `"Midea A/C (Sufragerie): A/C started — cool, setpoint 23.0°C, fan auto"`
- `"Midea A/C (Sufragerie): A/C stopped after 31 min — was cool, setpoint 23.0°C, fan auto"`
- `"Midea A/C (Sufragerie): A/C stopped — was cool, setpoint 23.0°C, fan auto"` (duration unknown, i.e. the session began before the process did)

**The stop duration deliberately sits next to "stopped" rather than trailing the settings.** The earlier trailing form (`…, fan auto, ran 31 min`) was a garden path: in `llm_ab_runs`'s `anomaly_check` on 2026-07-30 17:19Z, Qwen3-4B rendered `ran 3 min` as *"A/C in Sufragerie restarted after a 3-minute stop"* — reading the duration as the length of the stop and inverting the meaning — while Claude read it correctly as *"ran only 3 minutes before stopping"*. These descriptions are prompt input for the LLM analyst, so ambiguity in them is a correctness problem, not a style one.

Every fact's `metadata` carries: `source` (`"midea-bridge"`), `midea_device_id`, `event` (`start`/`stop`/`settings_change`), `reason`, `mode` / `mode_name`, `target_temp`, `fan_speed` / `fan_speed_name`, `indoor_temp`, `outdoor_temp`, and `duration_seconds` (stops only; `null` when the start predates process start). Four more keys are always present too, filled only on `ac_settings_changed` and `null`/empty on start and stop: `changed` (list containing `"target_temp"` and/or `"fan_speed"`), `target_temp_previous`, `fan_speed_previous`, `fan_speed_name_previous`.

Detection happens two ways, both feeding the same `SessionTracker` instance so neither double-emits:

- **Poll loop** (`src/poller.py`) — every `MIDEA_POLL_INTERVAL` seconds, refreshes each device's state and feeds it to the tracker. This is the only path for HC3-external changes (e.g. the unit's own remote, a schedule).
- **Command handler** (`POST /devices/{id}/command`) — after `send_command` applies a change, the resulting state is fed to the tracker immediately, so an HC3-initiated power-on registers at once rather than waiting up to `MIDEA_POLL_INTERVAL` seconds for the next poll.

### Why facts anchor to HC3 device 109, not the Midea LAN id

The Midea cloud device ID (e.g. `20890720939954`) overflows Postgres `integer` and has no row in `devices`. Facts need a valid `device_id` to satisfy the `facts.device_id` foreign key, so each Midea unit is mapped via `hc3_device_id` to its corresponding HC3 QuickApp parent device (see `fibaro/FibaroTuyaIntegration.lua`-style parent/child devices) — a small int already registered in the platform's device model. A unit without a mapping still gets its facts written, just with `device_id` NULL.

### Why the bridge registers device 109 itself

`ingester` only registers rows in `devices` for devices that publish over MQTT (`fibaro/#`). The Midea AC's HC3 QuickApp parent never publishes sensor readings, so it would never appear in `devices` through the normal ingestion path. The bridge upserts it directly (`poller.register_devices()` → `db.ensure_device()`, the same statement as `ingester/src/db.py`'s `upsert_device`) at the top of the poll loop, before any fact can reference it, and retries every cycle until the upsert succeeds.

## Key Design Decisions

- **Per-device async locks** — serializes concurrent requests to the same AC unit, preventing race conditions during state refresh/apply.
- **State re-read after command** — after `device.apply()`, immediately calls `device.refresh()` to return actual device state.
- **No persistence of AC state** — state queries are always live from the device; no caching of stale state. Session facts are the one thing that *is* persisted (to TimescaleDB), and only at session boundaries.
- **`hostNetwork: true`** in K8s — required for LAN access to Midea devices.
- **Device auth at startup** — failed authentications are logged but don't block other devices.
- **Facts bypass the API's fact engine** — `api/app/services/fact_engine.py`'s cooldown/lookback model is built for threshold rules over the latest reading, not for "this is a state-transition event." The bridge writes `ac_started`/`ac_stopped` directly via asyncpg, matching the ingester/archiver pattern of no shared library.
- **HC3 device registration is retried, not one-shot** — `register_devices()` runs inside the poll loop and is re-attempted at the start of every cycle until it succeeds. A DB outage at startup therefore delays fact writing rather than disabling it for the life of the pod: the bridge keeps serving HC3 commands throughout, and once the upsert lands, facts resume. Until it lands, a mapped device's facts are not written at all (the insert would violate `facts.device_id`'s foreign key) — the failure is logged and the event dropped, not queued.
- **A command the unit never acknowledged is reported as a failure** — `msmart`'s `BaseDevice._send_command()` swallows `ProtocolError`/`TimeoutError` and returns `[]`, so `apply()` and `refresh()` never raise on a network failure; they no-op and leave the local object holding whatever was last assigned. The bridge checks `device.online` after both calls and returns `None` when it is false, which surfaces as HTTP 502 to HC3. Without it, an offline unit would echo the optimistically-assigned values back as `success: true` and write a fact for a transition that never happened.
- **Single `asyncpg` pool, lazily created and lock-guarded** — `db.get_pool()` is a module-level singleton created on first use, guarded by an `asyncio.Lock` so the startup registration path and an early inbound command can't each create and leak a separate pool.

## Kubernetes Deployment

- Image: `mariusstuparu/iot-platform_midea-bridge:latest`
- NodePort: 30804
- Resources: 25m–100m CPU, 64Mi–192Mi RAM (steady state after ~2h uptime measures ~65Mi working set via `kubectl top pod`, matching the 64Mi request; the 192Mi limit is sized for the ~103Mi `uv`-build startup peak, not steady state)
- Uses `hostNetwork: true` with `dnsPolicy: ClusterFirstWithHostNet`

## Dependencies

fastapi, msmart-ng, pydantic-settings, structlog, uvicorn, asyncpg

## Build & Deploy

```bash
just build-deploy midea-bridge
just logs midea-bridge
```

Standalone on the LAN control path — no dependency on Mosquitto, the ingester, or the API. It does depend on TimescaleDB for writing session facts (`POSTGRES_*` env vars; see [A/C Session Facts](#ac-session-facts)); a DB outage is logged and does not block AC control.
