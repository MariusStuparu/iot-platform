# Weather Bridge

MQTT-to-HTTP bridge for the Ecowitt WS90 weather station. Subscribes to a Zigbee2MQTT topic, caches the latest sensor payload in memory, and serves it over HTTP for HC3 polling.

## Why This Exists

HC3's QuickApp MQTT library only supports **publishing**, not subscribing. The WS90 is paired to Zigbee2MQTT (not HC3's built-in Zigbee), so HC3 can't read its data directly. This service bridges the gap: it listens to Z2M's MQTT output and exposes a simple HTTP endpoint that the `FibaroWeatherBridge` QuickApp polls.

## Architecture

```
WS90 ──Zigbee──> Zigbee2MQTT (RPi 5)
                      |
                      └──MQTT──> Mosquitto (rpi5-server k3s)
                                     |
                      ┌──────────────┼──────────────┐
                      v              v               v
                 Ingester      Weather Bridge    (other services)
                 (z2m sub)     (z2m sub + HTTP)
                      |              |
                      v              v  HTTP poll
                 TimescaleDB    HC3 QuickApp
                                     |
                                     ├──> Virtual devices (wind, UV, temp...)
                                     └──> HC3 automations / scenes / triggers
```

Two parallel data paths:

1. **Platform path**: Z2M -> MQTT -> Ingester -> TimescaleDB (time-series storage, fact engine, aggregates)
2. **HC3 path**: Z2M -> MQTT -> Weather Bridge -> HTTP -> HC3 QuickApp -> virtual devices -> automations

## API

### `GET /api/weather/latest`

Returns the most recent cached weather data. Returns `503` if no data has been received yet.

```json
{
  "status": "ok",
  "updated_at": "2026-03-07T15:30:45+00:00",
  "temperature": 22.5,
  "humidity": 65,
  "illuminance_lux": 12500,
  "pressure": 1013.25,
  "wind_speed": 3.2,
  "wind_direction": 180,
  "uv_index": 5,
  "battery": 85
}
```

### `GET /health`

Returns `200` with `{"status": "ok"}` when data is flowing, `503` when waiting for the first MQTT message. Used by the Kubernetes liveness probe.

## Configuration

| Env Var           | Default     | Description                                                      |
|-------------------|-------------|------------------------------------------------------------------|
| `MQTT_BROKER`     | `mosquitto` | MQTT broker hostname                                             |
| `MQTT_PORT`       | `1883`      | MQTT broker port (internal, no auth)                             |
| `HTTP_PORT`       | `8090`      | HTTP server port                                                 |

The WS90 Z2M topic (`zigbee2mqtt/ws90_weather_station`) is hardcoded in `src/config.py`.

## Deployment

Deployed as a Kubernetes pod on the Raspberry Pi 5 alongside the other platform services.

```bash
just build-deploy weather-bridge
```

The service is exposed via NodePort `30806`:

```bash
curl http://<QNAP_IP>:30806/api/weather/latest
```

K8s manifest: `k8s/weather-bridge.yaml`

## Local Development

```bash
# From the repo root
uv sync --package weather-bridge

# Run locally (needs a reachable MQTT broker)
MQTT_BROKER=localhost MQTT_PORT=1883 uv run --package weather-bridge python -m src.main
```

---

## Zigbee2MQTT Setup on RPi 5

The WS90 weather station uses Zigbee for communication. HC3's built-in Zigbee adapter only discovers 4 of 7 sensors (temperature, humidity, luminosity, pressure) because wind speed, wind direction, and UV index use non-standard ZCL clusters that HC3 can't interpret. Zigbee2MQTT has broader device support and exposes all 7 sensors.

### Hardware

- **Raspberry Pi 5** (any model with USB)
- **USB Zigbee coordinator**: SONOFF ZBDongle-E (uses `ember` adapter and `/dev/ttyACM0`)
- **Ecowitt WS90** weather station

### 1. Install Zigbee2MQTT on the RPi 5

```bash
# Install Node.js (LTS)
curl -fsSL https://deb.nodesource.com/setup_22.x | sudo -E bash -
sudo apt install -y nodejs

# Install Zigbee2MQTT
sudo mkdir -p /opt/zigbee2mqtt
sudo chown $USER:$USER /opt/zigbee2mqtt
git clone --depth 1 https://github.com/Koenkk/zigbee2mqtt.git /opt/zigbee2mqtt
cd /opt/zigbee2mqtt
npm ci
```

### 2. Configure Zigbee2MQTT

Create `/opt/zigbee2mqtt/data/configuration.yaml`:

```yaml
homeassistant: false

mqtt:
  base_topic: zigbee2mqtt
  server: mqtt://<RPI5_IP>:30803
  user: <MOSQUITTO_USER>
  password: <MOSQUITTO_PASSWORD>

serial:
  port: /dev/ttyACM0    # SONOFF ZBDongle-E uses ttyACM0
  adapter: ember        # use "ember" for ZBDongle-E, "zstack" for ZBDongle-P

advanced:
  channel: 11           # use a different channel from HC3 to avoid interference
  log_level: info
  last_seen: ISO_8601

frontend:
  port: 8080            # optional web UI
```

Replace `<RPI5_IP>`, `<MOSQUITTO_USER>`, and `<MOSQUITTO_PASSWORD>` with your values from `k8s/secrets.yaml`. Port `30803` is the Mosquitto external listener (password-protected).

### 3. Find the Zigbee Coordinator Device Path

```bash
# After plugging in the SONOFF ZBDongle-E
dmesg | grep tty
# Look for: cdc_acm ... ttyACM0: USB ACM device

# Or list serial devices
ls -la /dev/serial/by-id/
# Should show something like: usb-Nabu_Casa_SkyConnect_v1.0_...-if00 -> ../../ttyACM0
```

### 4. Set Up as a Systemd Service

Create `/etc/systemd/system/zigbee2mqtt.service`:

```ini
[Unit]
Description=Zigbee2MQTT
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=$USER    # replace with your actual username (check with: whoami)
WorkingDirectory=/opt/zigbee2mqtt
ExecStart=/usr/bin/npm start
Restart=on-failure
RestartSec=10

[Install]
WantedBy=multi-user.target
```

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now zigbee2mqtt
sudo journalctl -fu zigbee2mqtt   # watch logs
```

### 5. Unpair WS90 from HC3

Before pairing to Z2M, remove the WS90 from HC3's Zigbee network:

1. HC3 web UI -> Settings -> Z-Wave and Zigbee -> Zigbee Devices
2. Find the WS90 device(s), click Remove
3. Factory reset the WS90 if needed (refer to Ecowitt manual)

### 6. Pair WS90 to Zigbee2MQTT

1. Enable Z2M pairing: set `permit_join: true` in the config (or use the web frontend at `http://<rpi-ip>:8080`)
2. Put the WS90 into pairing mode (hold the reset button)
3. Watch Z2M logs for the pairing event
4. Once paired, disable `permit_join`

### 7. Verify MQTT Output

```bash
# Subscribe to the WS90 topic from any machine that can reach the broker
mosquitto_sub -h <RPI5_IP> -p 30803 -u <MOSQUITTO_USER> -P <MOSQUITTO_PASSWORD> \
  -t 'zigbee2mqtt/ws90_weather_station'
```

You should see JSON payloads with all 7 sensor fields:

```json
{
  "temperature": 22.5,
  "humidity": 65,
  "illuminance_lux": 12500,
  "pressure": 1013.25,
  "wind_speed": 3.2,
  "wind_direction": 180,
  "uv_index": 5,
  "battery": 85,
  "linkquality": 120
}
```

### 8. Custom Converter (If Needed)

If Z2M doesn't have a built-in converter for the WS90, you'll need an external converter. Create `/opt/zigbee2mqtt/data/external_converters/ws90.js` and add to the Z2M config:

```yaml
external_converters:
  - ws90.js
```

Refer to the [Zigbee2MQTT external converters documentation](https://www.zigbee2mqtt.io/advanced/support-new-devices/01_support_new_devices.html) for writing custom converters.

### 9. Adjust Field Names

The `Z2M_SENSOR_MAP` in `ingester/src/models.py` and `WEATHER_FIELDS` in `weather-bridge/src/mqtt_listener.py` assume specific Z2M field names. After the first successful pairing, check the actual MQTT payload and update the field names if they differ (e.g. `illuminance` vs `illuminance_lux`, `wind_speed` vs `windSpeed`).

## Migrating from ConBee II to SONOFF ZBDongle-E

If you previously set up Z2M with a ConBee II coordinator, follow these steps to switch.

### 1. Stop Z2M and Clean Up ConBee II State

```bash
sudo systemctl stop zigbee2mqtt

# Remove the old database and state (coordinator is changing, devices must re-pair)
rm /opt/zigbee2mqtt/data/database.db
rm -f /opt/zigbee2mqtt/data/state.json
rm -f /opt/zigbee2mqtt/data/coordinator_backup.json  # must remove when switching adapter types
```

### 2. Remove deCONZ Dependencies

The ConBee II required deCONZ packages that are no longer needed:

```bash
# Remove deCONZ and its GCFFlasher tool
sudo apt remove --purge -y deconz
sudo apt autoremove -y

# Remove the deCONZ apt repository
sudo rm -f /etc/apt/sources.list.d/deconz.list
sudo rm -f /etc/apt/trusted.gpg.d/deconz*.gpg
sudo apt update
```

### 3. Swap the USB Dongle

1. Unplug the ConBee II
2. Plug in the SONOFF ZBDongle-E
3. Verify it's detected:

```bash
dmesg | grep tty
# Expected: cdc_acm ... ttyACM0: USB ACM device

ls -la /dev/serial/by-id/
# Expected: usb-Nabu_Casa_SkyConnect_v1.0_...-if00 -> ../../ttyACM0
```

### 4. Update Z2M Configuration

Edit `/opt/zigbee2mqtt/data/configuration.yaml`:

```yaml
serial:
  port: /dev/ttyACM0    # was /dev/ttyACM0 for ConBee II (same path, different chip)
  adapter: ember         # was "deconz" for ConBee II
```

### 5. Start Z2M and Re-pair Devices

```bash
sudo systemctl start zigbee2mqtt
sudo journalctl -fu zigbee2mqtt

# Verify the new coordinator is detected in the logs:
# Look for: zh:adapter:discovery: Matched adapter: ... => ember
```

Factory reset the WS90 and pair it again (see step 6 above). All devices need to be re-paired since the coordinator changed.

## Troubleshooting

| Symptom                           | Cause                                      | Fix                                                                                                          |
|-----------------------------------|--------------------------------------------|--------------------------------------------------------------------------------------------------------------|
| Weather Bridge returns 503        | No MQTT messages received                  | Check Z2M is running, WS90 is paired, MQTT broker is reachable                                               |
| Only 4/7 fields in payload        | Z2M converter doesn't support all clusters | Write a custom external converter                                                                            |
| HC3 virtual devices not updating  | QuickApp can't reach Weather Bridge        | Check `weatherBridgeUrl` QuickApp variable, verify NodePort `30806` is accessible                            |
| Duplicate readings in TimescaleDB | MQTT Bridge not excluding WS90 devices     | Verify `EXCLUDED_DEVICE_PREFIXES` in `FibaroMQTTBridge.lua`                                                  |
| Z2M can't find coordinator        | Wrong serial port or adapter type          | Check `dmesg`, verify device path is `/dev/ttyACM0`, confirm `adapter: ember` in config                      |
| Zigbee interference with HC3      | Same channel                               | Set Z2M to a different channel (e.g. 15 if HC3 uses 11)                                                      |
