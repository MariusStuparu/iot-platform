"""Add wind_direction_hourly continuous aggregate with circular (vector) mean

Wind direction is a circular quantity (0°/360° wrap). A plain AVG(value_num) is
wrong near North — e.g. avg(350°, 10°) = 180° (due South) instead of ~0°. This
aggregate computes the per-hour circular mean via atan2(avg(sin), avg(cos)).

Additive: leaves exterior_sensors (and its ~4 months of history) untouched.

Revision ID: 009
Revises: 008
Create Date: 2026-07-21

"""
from typing import Sequence, Union

from alembic import op
from sqlalchemy import text

revision: str = "009"
down_revision: Union[str, None] = "008"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    conn = op.get_bind()
    exists = conn.execute(
        text("SELECT 1 FROM timescaledb_information.continuous_aggregates WHERE view_name = 'wind_direction_hourly'")
    ).scalar()
    if not exists:
        op.execute("""
            CREATE MATERIALIZED VIEW wind_direction_hourly
                WITH (timescaledb.continuous, timescaledb.materialized_only = false)
            AS
            SELECT time_bucket('1 hour', sen.time) AS hour,
                   sen.device_id,
                   dev.device_name,
                   dev.room_name,
                   -- circular mean of the bearing, normalized to [0, 360)
                   (degrees(atan2(AVG(sind(sen.value_num)), AVG(cosd(sen.value_num))))::numeric + 360) % 360
                                               AS avg_direction,
                   COUNT(*)                    AS sample_count
            FROM sensor_readings sen
                     JOIN devices dev ON sen.device_id = dev.device_id
            WHERE dev.device_name LIKE '%Wind Direction%'
            GROUP BY hour, sen.device_id, dev.device_name, dev.room_name
            WITH NO DATA
        """)
    op.execute("""
        SELECT add_continuous_aggregate_policy('wind_direction_hourly',
                                               start_offset => INTERVAL '3 hours',
                                               end_offset => INTERVAL '1 hour',
                                               schedule_interval => INTERVAL '1 hour',
                                               if_not_exists => TRUE)
    """)


def downgrade() -> None:
    op.execute("SELECT remove_continuous_aggregate_policy('wind_direction_hourly')")
    op.execute("DROP MATERIALIZED VIEW IF EXISTS wind_direction_hourly")
