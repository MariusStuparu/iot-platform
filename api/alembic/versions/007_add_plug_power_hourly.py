"""Add plug_power_hourly continuous aggregate for smart plug energy ML models

Revision ID: 007
Revises: 006
Create Date: 2026-04-23

"""
from typing import Sequence, Union

from alembic import op
from sqlalchemy import text

revision: str = "007"
down_revision: Union[str, None] = "006"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    conn = op.get_bind()
    exists = conn.execute(
        text("SELECT 1 FROM timescaledb_information.continuous_aggregates WHERE view_name = 'plug_power_hourly'")
    ).scalar()
    if not exists:
        op.execute("""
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
            WITH NO DATA
        """)
    op.execute("""
        SELECT add_continuous_aggregate_policy('plug_power_hourly',
                                               start_offset => INTERVAL '3 hours',
                                               end_offset => INTERVAL '1 hour',
                                               schedule_interval => INTERVAL '1 hour',
                                               if_not_exists => TRUE)
    """)


def downgrade() -> None:
    op.execute("SELECT remove_continuous_aggregate_policy('plug_power_hourly')")
    op.execute("DROP MATERIALIZED VIEW IF EXISTS plug_power_hourly")