"""Add humid_hourly continuous aggregate

Mirrors temp_hour_avg but for HUMID devices. Exterior humidity (90002) is
already covered by exterior_sensors, so it's excluded here the same way
temp_hour_avg excludes exterior temperature.

Additive: leaves existing aggregates untouched.

Revision ID: 010
Revises: 009
Create Date: 2026-08-12

"""
from typing import Sequence, Union

from alembic import op
from sqlalchemy import text

revision: str = "010"
down_revision: Union[str, None] = "009"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    conn = op.get_bind()

    if not conn.execute(
        text("SELECT 1 FROM timescaledb_information.continuous_aggregates WHERE view_name = 'humid_hourly'")
    ).scalar():
        op.execute("""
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
            WITH NO DATA
        """)
    op.execute("""
        SELECT add_continuous_aggregate_policy('humid_hourly',
                                               start_offset => INTERVAL '3 hours',
                                               end_offset => INTERVAL '1 hour',
                                               schedule_interval => INTERVAL '1 hour',
                                               if_not_exists => TRUE)
    """)


def downgrade() -> None:
    op.execute("SELECT remove_continuous_aggregate_policy('humid_hourly')")
    op.execute("DROP MATERIALIZED VIEW IF EXISTS humid_hourly")
