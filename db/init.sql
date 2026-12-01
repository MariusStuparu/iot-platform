-- IoT Sensor Platform — Initial Schema
-- Runs once on first TimescaleDB container start

SET timezone = 'Europe/Bucharest';

CREATE EXTENSION IF NOT EXISTS timescaledb;

-- Core device registry (upserted on first message)
CREATE TABLE devices
(
    device_id   INTEGER PRIMARY KEY,
    device_name TEXT NOT NULL,
    device_type TEXT NOT NULL,
    room_id     INTEGER,
    room_name   TEXT,
    first_seen  TIMESTAMPTZ DEFAULT NOW(),
    last_seen   TIMESTAMPTZ DEFAULT NOW()
);

-- Time-series sensor readings (hypertable)
CREATE TABLE sensor_readings
(
    time       TIMESTAMPTZ NOT NULL,
    device_id  INTEGER     NOT NULL REFERENCES devices (device_id),
    property   TEXT        NOT NULL,
    value_num  DOUBLE PRECISION,
    value_text TEXT,
    unit       TEXT
);

-- HC3 active profile (upserted on each change)
CREATE TABLE profiles
(
    profile_id   INTEGER PRIMARY KEY,
    profile_name TEXT    NOT NULL,
    active       BOOLEAN NOT NULL DEFAULT FALSE,
    last_seen    TIMESTAMPTZ      DEFAULT NOW()
);

-- HC3 global variables (upserted on each change)
CREATE TABLE global_variables
(
    name      TEXT PRIMARY KEY,
    value     TEXT,
    read_only BOOLEAN NOT NULL DEFAULT FALSE,
    last_seen TIMESTAMPTZ      DEFAULT NOW()
);

-- Ingestion error log
CREATE TABLE ingestion_errors
(
    id          BIGSERIAL PRIMARY KEY,
    time        TIMESTAMPTZ DEFAULT NOW(),
    source      TEXT NOT NULL,
    raw_payload TEXT,
    error       TEXT NOT NULL
);

SELECT create_hypertable('sensor_readings', 'time');

CREATE INDEX idx_readings_device_time ON sensor_readings (device_id, time DESC);
CREATE INDEX idx_readings_property ON sensor_readings (property, time DESC);

-- Facts / event log (derived by the processing API's fact engine)
CREATE TABLE facts
(
    id          BIGSERIAL,
    time        TIMESTAMPTZ NOT NULL,
    device_id   INTEGER REFERENCES devices (device_id),
    fact_type   TEXT        NOT NULL,
    description TEXT,
    metadata    JSONB DEFAULT '{}'::jsonb,
    PRIMARY KEY (time, id)
);

SELECT create_hypertable('facts', 'time');

-- Speeds up /insights/llm/summary (DISTINCT ON over fact_type + room_name).
CREATE INDEX idx_facts_llm_type_room_time
    ON facts (fact_type, (metadata->>'room_name'), time DESC)
    WHERE fact_type LIKE 'llm_%';

-- Compression and retention policies
-- Hot storage only: 30 days. Cold archiver exports to object storage before retention drops data.
SELECT add_compression_policy('sensor_readings', INTERVAL '7 days');
SELECT add_retention_policy('sensor_readings', INTERVAL '30 days');
SELECT add_retention_policy('facts', INTERVAL '90 days');

-- Continuous aggregate: hourly averages for temperatures
CREATE MATERIALIZED VIEW temp_hour_avg
    WITH (timescaledb.continuous, timescaledb.materialized_only = false)
AS
SELECT time_bucket('1 hour', time) AS hour,
       sen.device_id,
       dev.device_name,
       dev.room_name,
       AVG(sen.value_num)          AS avg_value,
       MIN(sen.value_num)          AS min_value,
       MAX(sen.value_num)          AS max_value,
       COUNT(*)                    AS sample_count
FROM sensor_readings sen
         JOIN devices dev on sen.device_id = dev.device_id
WHERE dev.device_type = 'TEMP'
  and dev.room_name != 'Exterior'
  and sen.property = 'value'
GROUP BY hour, sen.device_id, dev.device_name, dev.room_name
WITH NO DATA;

SELECT add_continuous_aggregate_policy('temp_hour_avg',
                                       start_offset => INTERVAL '3 hours',
                                       end_offset => INTERVAL '1 hour',
                                       schedule_interval => INTERVAL '1 hour');

-- Continuous aggregate: hourly averages for indoor humidity
-- Exterior humidity (WS90) is already covered by exterior_sensors.
CREATE MATERIALIZED VIEW humid_hourly
    WITH (timescaledb.continuous, timescaledb.materialized_only = false)
AS
SELECT time_bucket('1 hour', time) AS hour,
       sen.device_id,
       dev.device_name,
       dev.room_name,
       AVG(sen.value_num)          AS avg_value,
       MIN(sen.value_num)          AS min_value,
       MAX(sen.value_num)          AS max_value,
       COUNT(*)                    AS sample_count
FROM sensor_readings sen
         JOIN devices dev on sen.device_id = dev.device_id
WHERE dev.device_type = 'HUMID'
  and dev.room_name != 'Exterior'
  and sen.property = 'value'
GROUP BY hour, sen.device_id, dev.device_name, dev.room_name
WITH NO DATA;

SELECT add_continuous_aggregate_policy('humid_hourly',
                                       start_offset => INTERVAL '3 hours',
                                       end_offset => INTERVAL '1 hour',
                                       schedule_interval => INTERVAL '1 hour');

-- Continuous aggregate: hourly averages for motion
CREATE MATERIALIZED VIEW motion_hourly
    WITH (timescaledb.continuous, timescaledb.materialized_only = false)
AS
SELECT time_bucket('1 hour', time) AS hour,
       sen.device_id,
       dev.device_name,
       dev.room_name,
       COUNT(*)                    AS sample_count
FROM sensor_readings sen
         JOIN devices dev on sen.device_id = dev.device_id
WHERE dev.device_type = 'MOTION'
  AND sen.value_text = 'true'
GROUP BY hour, sen.device_id, dev.device_name, dev.room_name
WITH NO DATA;

SELECT add_continuous_aggregate_policy('motion_hourly',
                                       start_offset => INTERVAL '3 hours',
                                       end_offset => INTERVAL '1 hour',
                                       schedule_interval => INTERVAL '1 hour');

-- Continuous aggregate: hourly averages for lights
CREATE MATERIALIZED VIEW hue_lights_hourly
    WITH (timescaledb.continuous, timescaledb.materialized_only = false)
AS
SELECT time_bucket('1 hour', time)                                                 AS hour,
       sen.device_id,
       dev.device_name,
       dev.room_name,
       COUNT(*) FILTER (WHERE sen.property = 'state' AND sen.value_text = 'true')  AS on_count,
       COUNT(*) FILTER (WHERE sen.property = 'state' AND sen.value_text = 'false') AS off_count,
       AVG(sen.value_num) FILTER (WHERE sen.property = 'brightness')               AS avg_brightness,
       MAX(sen.value_num) FILTER (WHERE sen.property = 'brightness')               AS max_brightness,
       COUNT(*)                                                                    AS sample_count
FROM sensor_readings sen
         JOIN devices dev on sen.device_id = dev.device_id
WHERE dev.device_type = 'HUE'
  AND sen.property IN ('state', 'brightness', 'value')
GROUP BY hour, sen.device_id, dev.device_name, dev.room_name
WITH NO DATA;

SELECT add_continuous_aggregate_policy('hue_lights_hourly',
                                       start_offset => INTERVAL '3 hours',
                                       end_offset => INTERVAL '1 hour',
                                       schedule_interval => INTERVAL '1 hour');

-- Continuous aggregate: daily battery average and drain
CREATE MATERIALIZED VIEW batteries_drain
    WITH (timescaledb.continuous, timescaledb.materialized_only = false)
AS
SELECT time_bucket('1 day', time)                AS day,
       sen.device_id,
       dev.device_name,
       dev.room_name,
       AVG(sen.value_num)                        AS avg_value,
       (MAX(sen.value_num) - MIN(sen.value_num)) as daily_drain,
       COUNT(*)                                  AS sample_count
FROM sensor_readings sen
         JOIN devices dev on sen.device_id = dev.device_id
WHERE (sen.property = 'batteryLevel' or dev.device_name = 'WEATHER WS90 Battery' or dev.device_name = 'SMOKE SmokeDetectorKitchen Battery') AND dev.room_name NOTNULL
GROUP BY day, sen.device_id, dev.device_name, dev.room_name
WITH NO DATA;

SELECT add_continuous_aggregate_policy('batteries_drain',
                                       start_offset => INTERVAL '3 days',
                                       end_offset => INTERVAL '1 day',
                                       schedule_interval => INTERVAL '1 day');

-- Continuous aggregate: hourly exterior sensor readings (numeric + boolean presence)
CREATE MATERIALIZED VIEW exterior_sensors
    WITH (timescaledb.continuous, timescaledb.materialized_only = false)
AS
SELECT time_bucket('1 hour', time)                              AS hour,
       sen.device_id,
       dev.device_name,
       dev.device_type,
       dev.room_name,
       AVG(sen.value_num)                                       AS avg_value,
       MIN(sen.value_num)                                       AS min_value,
       MAX(sen.value_num)                                       AS max_value,
       COUNT(*)                                                 AS sample_count,
       COUNT(*) FILTER (WHERE sen.value_text = 'true')         AS bool_true_count
FROM sensor_readings sen
         JOIN devices dev ON sen.device_id = dev.device_id
WHERE dev.room_name = 'Exterior'
GROUP BY hour, sen.device_id, dev.device_name, dev.device_type, dev.room_name
WITH NO DATA;

SELECT add_continuous_aggregate_policy('exterior_sensors',
                                       start_offset => INTERVAL '3 hours',
                                       end_offset => INTERVAL '1 hour',
                                       schedule_interval => INTERVAL '1 hour');

-- Continuous aggregate: hourly wind direction using a CIRCULAR (vector) mean.
-- A plain AVG is wrong for a 0°/360° wrap quantity (avg(350°,10°)=180°, due South).
-- The circular mean atan2(avg(sin), avg(cos)) handles the wrap correctly.
CREATE MATERIALIZED VIEW wind_direction_hourly
    WITH (timescaledb.continuous, timescaledb.materialized_only = false)
AS
SELECT time_bucket('1 hour', sen.time)                          AS hour,
       sen.device_id,
       dev.device_name,
       dev.room_name,
       (degrees(atan2(AVG(sind(sen.value_num)), AVG(cosd(sen.value_num))))::numeric + 360) % 360
                                                                AS avg_direction,
       COUNT(*)                                                 AS sample_count
FROM sensor_readings sen
         JOIN devices dev ON sen.device_id = dev.device_id
WHERE dev.device_name LIKE '%Wind Direction%'
GROUP BY hour, sen.device_id, dev.device_name, dev.room_name
WITH NO DATA;

SELECT add_continuous_aggregate_policy('wind_direction_hourly',
                                       start_offset => INTERVAL '3 hours',
                                       end_offset => INTERVAL '1 hour',
                                       schedule_interval => INTERVAL '1 hour');

-- Continuous aggregate: hourly average power per smart plug device
CREATE MATERIALIZED VIEW plug_power_hourly
    WITH (timescaledb.continuous, timescaledb.materialized_only = false)
AS
SELECT time_bucket('1 hour', time) AS hour,
       sen.device_id,
       dev.device_name,
       dev.room_name,
       AVG(sen.value_num)          AS avg_power,
       MIN(sen.value_num)          AS min_power,
       MAX(sen.value_num)          AS max_power,
       COUNT(*)                    AS sample_count
FROM sensor_readings sen
         JOIN devices dev ON sen.device_id = dev.device_id
WHERE dev.device_type = 'PLUG'
  AND sen.property = 'power'
GROUP BY hour, sen.device_id, dev.device_name, dev.room_name
WITH NO DATA;

SELECT add_continuous_aggregate_policy('plug_power_hourly',
                                       start_offset => INTERVAL '3 hours',
                                       end_offset => INTERVAL '1 hour',
                                       schedule_interval => INTERVAL '1 hour');

-- Continuous aggregate: hourly energy inputs per smart plug.
-- Separate from plug_power_hourly because plug readings are ingested ON CHANGE
-- ONLY: an hour with no row means "unchanged since the last reading", not "zero".
-- last_power is the value that must be carried forward (LOCF) into those empty
-- hours to get a correct kWh total. device_name/room_name are deliberately absent
-- -- a continuous aggregate snapshots them per bucket, so a rename splits one
-- device into two rows forever; join `devices` at query time instead.
CREATE MATERIALIZED VIEW plug_energy_hourly
    WITH (timescaledb.continuous, timescaledb.materialized_only = false)
AS
SELECT time_bucket('1 hour', sen.time) AS hour,
       sen.device_id,
       AVG(sen.value_num)              AS avg_power,
       LAST(sen.value_num, sen.time)   AS last_power,
       COUNT(*)                        AS sample_count
FROM sensor_readings sen
         JOIN devices dev ON sen.device_id = dev.device_id
WHERE dev.device_type = 'PLUG'
  AND sen.property = 'power'
GROUP BY hour, sen.device_id
WITH NO DATA;

SELECT add_continuous_aggregate_policy('plug_energy_hourly',
                                       start_offset => INTERVAL '3 hours',
                                       end_offset => INTERVAL '1 hour',
                                       schedule_interval => INTERVAL '1 hour');

-- Continuous aggregate: hourly average current per AMP meter child device
CREATE MATERIALIZED VIEW plug_current_hourly
    WITH (timescaledb.continuous, timescaledb.materialized_only = false)
AS
SELECT time_bucket('1 hour', time) AS hour,
       sen.device_id,
       dev.device_name,
       dev.room_name,
       AVG(sen.value_num)          AS avg_current,
       MIN(sen.value_num)          AS min_current,
       MAX(sen.value_num)          AS max_current,
       COUNT(*)                    AS sample_count
FROM sensor_readings sen
         JOIN devices dev ON sen.device_id = dev.device_id
WHERE dev.device_type = 'AMP'
  AND sen.property = 'value'
GROUP BY hour, sen.device_id, dev.device_name, dev.room_name
WITH NO DATA;

SELECT add_continuous_aggregate_policy('plug_current_hourly',
                                       start_offset => INTERVAL '3 hours',
                                       end_offset => INTERVAL '1 hour',
                                       schedule_interval => INTERVAL '1 hour');

-- Continuous aggregate: hourly average voltage per VOLT meter child device
CREATE MATERIALIZED VIEW plug_voltage_hourly
    WITH (timescaledb.continuous, timescaledb.materialized_only = false)
AS
SELECT time_bucket('1 hour', time) AS hour,
       sen.device_id,
       dev.device_name,
       dev.room_name,
       AVG(sen.value_num)          AS avg_voltage,
       MIN(sen.value_num)          AS min_voltage,
       MAX(sen.value_num)          AS max_voltage,
       COUNT(*)                    AS sample_count
FROM sensor_readings sen
         JOIN devices dev ON sen.device_id = dev.device_id
WHERE dev.device_type = 'VOLT'
  AND sen.property = 'value'
GROUP BY hour, sen.device_id, dev.device_name, dev.room_name
WITH NO DATA;

SELECT add_continuous_aggregate_policy('plug_voltage_hourly',
                                       start_offset => INTERVAL '3 hours',
                                       end_offset => INTERVAL '1 hour',
                                       schedule_interval => INTERVAL '1 hour');
