"""Add plug_energy_hourly continuous aggregate for correct monthly energy totals

`plug_power_hourly` cannot answer "how many kWh did this plug use" because plug
readings are ingested ON CHANGE ONLY (see CLAUDE.md § Z2M plug readings): an hour
with no row means "power unchanged since the last reading", not "no data" and not
"zero watts". Summing its `avg_power` therefore silently drops every idle hour and
under-counts anything with a standing baseline.

This aggregate adds `last_power` — the last reported wattage in the bucket — which
is the value that must be carried forward into the empty hours. It also drops
`device_name` / `room_name`: a continuous aggregate snapshots those per bucket, so
a renamed device splits into two rows forever (devices 189 and 210 each carry two
names today). Names are joined from `devices` at query time instead.

Revision ID: 011
Revises: 010
Create Date: 2026-09-25

"""
from typing import Sequence, Union

from alembic import op
from sqlalchemy import text

revision: str = "011"
down_revision: Union[str, None] = "010"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    conn = op.get_bind()
    exists = conn.execute(
        text(
            "SELECT 1 FROM timescaledb_information.continuous_aggregates "
            "WHERE view_name = 'plug_energy_hourly'"
        )
    ).scalar()
    if not exists:
        op.execute("""
            CREATE MATERIALIZED VIEW plug_energy_hourly
                WITH (timescaledb.continuous, timescaledb.materialized_only = false)
            AS
            SELECT time_bucket('1 hour', sen.time)   AS hour,
                   sen.device_id,
                   AVG(sen.value_num)                AS avg_power,
                   LAST(sen.value_num, sen.time)     AS last_power,
                   COUNT(*)                          AS sample_count
            FROM sensor_readings sen
                     JOIN devices dev ON sen.device_id = dev.device_id
            WHERE dev.device_type = 'PLUG'
              AND sen.property = 'power'
            GROUP BY hour, sen.device_id
            WITH NO DATA
        """)
    op.execute("""
        SELECT add_continuous_aggregate_policy('plug_energy_hourly',
                                               start_offset => INTERVAL '3 hours',
                                               end_offset => INTERVAL '1 hour',
                                               schedule_interval => INTERVAL '1 hour',
                                               if_not_exists => TRUE)
    """)


def downgrade() -> None:
    op.execute("SELECT remove_continuous_aggregate_policy('plug_energy_hourly')")
    op.execute("DROP MATERIALIZED VIEW IF EXISTS plug_energy_hourly")
