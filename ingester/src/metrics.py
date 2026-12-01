from __future__ import annotations

from prometheus_client import Counter, Gauge, Histogram

mqtt_messages_total = Counter(
    "ingester_mqtt_messages_total",
    "MQTT messages received by source category",
    ["source"],  # "sensor", "z2m", "profile", "variable", "heartbeat"
)
mqtt_reconnects_total = Counter(
    "ingester_mqtt_reconnects_total",
    "MQTT reconnection attempts",
)
mqtt_connected = Gauge(
    "ingester_mqtt_connected",
    "1 if currently connected to MQTT broker",
)
readings_ingested_total = Counter(
    "ingester_readings_ingested_total",
    "Sensor readings written to DB",
)
db_errors_total = Counter(
    "ingester_db_errors_total",
    "Database errors encountered",
)
battery_polls_total = Counter(
    "ingester_battery_polls_total",
    "Battery poll cycles completed",
)
battery_poll_duration_seconds = Histogram(
    "ingester_battery_poll_duration_seconds",
    "Wall time for a battery poll cycle",
)
last_fibaro_update_timestamp_seconds = Gauge(
    "ingester_last_fibaro_update_timestamp_seconds",
    "Unix timestamp of the last successfully ingested Fibaro HC3 sensor reading (fibaro/# MQTT bridge)",
)
last_weather_station_update_timestamp_seconds = Gauge(
    "ingester_last_weather_station_update_timestamp_seconds",
    "Unix timestamp of the last successfully ingested WS90 weather station message",
)
last_smoke_sensor_update_timestamp_seconds = Gauge(
    "ingester_last_smoke_sensor_update_timestamp_seconds",
    "Unix timestamp of the last successfully ingested Zigbee2MQTT smoke sensor message",
)
last_plug_update_timestamp_seconds = Gauge(
    "ingester_last_plug_update_timestamp_seconds",
    "Unix timestamp of the last successfully ingested Zigbee2MQTT smart plug message",
    ["plug"],  # PlugConfig.name, e.g. "fridge"
)
last_tado_update_timestamp_seconds = Gauge(
    "ingester_last_tado_update_timestamp_seconds",
    "Unix timestamp of the last successful tado-local /zones poll (set even when nothing changed)",
)
tado_poll_errors_total = Counter(
    "ingester_tado_poll_errors_total",
    "Failed tado-local /zones polls",
)
tado_poll_duration_seconds = Histogram(
    "ingester_tado_poll_duration_seconds",
    "Wall time for a tado-local poll",
)
