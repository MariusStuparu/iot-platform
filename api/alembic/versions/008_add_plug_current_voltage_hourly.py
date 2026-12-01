"""Add plug_current_hourly and plug_voltage_hourly continuous aggregates

Revision ID: 008
Revises: 007
Create Date: 2026-04-24

"""
from typing import Sequence, Union

from alembic import op
from sqlalchemy import text

revision: str = "008"
down_revision: Union[str, None] = "007"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    conn = op.get_bind()

    if not conn.execute(
        text("SELECT 1 FROM timescaledb_information.continuous_aggregates WHERE view_name = 'plug_current_hourly'")
    ).scalar():
        op.execute("""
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
            WITH NO DATA
        """)
    op.execute("""
        SELECT add_continuous_aggregate_policy('plug_current_hourly',
                                               start_offset => INTERVAL '3 hours',
                                               end_offset => INTERVAL '1 hour',
                                               schedule_interval => INTERVAL '1 hour',
                                               if_not_exists => TRUE)
    """)

    if not conn.execute(
        text("SELECT 1 FROM timescaledb_information.continuous_aggregates WHERE view_name = 'plug_voltage_hourly'")
    ).scalar():
        op.execute("""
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
            WITH NO DATA
        """)
    op.execute("""
        SELECT add_continuous_aggregate_policy('plug_voltage_hourly',
                                               start_offset => INTERVAL '3 hours',
                                               end_offset => INTERVAL '1 hour',
                                               schedule_interval => INTERVAL '1 hour',
                                               if_not_exists => TRUE)
    """)


def downgrade() -> None:
    op.execute("SELECT remove_continuous_aggregate_policy('plug_current_hourly')")
    op.execute("DROP MATERIALIZED VIEW IF EXISTS plug_current_hourly")
    op.execute("SELECT remove_continuous_aggregate_policy('plug_voltage_hourly')")
    op.execute("DROP MATERIALIZED VIEW IF EXISTS plug_voltage_hourly")