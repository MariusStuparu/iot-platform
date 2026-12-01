"""Enable real-time aggregation on all continuous aggregate views

Revision ID: 005
Revises: 004
Create Date: 2026-03-16

"""
from typing import Sequence, Union

from alembic import op

revision: str = "005"
down_revision: Union[str, None] = "004"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute("ALTER MATERIALIZED VIEW temp_hour_avg     SET (timescaledb.materialized_only = false)")
    op.execute("ALTER MATERIALIZED VIEW exterior_sensors  SET (timescaledb.materialized_only = false)")
    op.execute("ALTER MATERIALIZED VIEW motion_hourly     SET (timescaledb.materialized_only = false)")
    op.execute("ALTER MATERIALIZED VIEW hue_lights_hourly SET (timescaledb.materialized_only = false)")
    op.execute("ALTER MATERIALIZED VIEW batteries_drain   SET (timescaledb.materialized_only = false)")


def downgrade() -> None:
    op.execute("ALTER MATERIALIZED VIEW temp_hour_avg     SET (timescaledb.materialized_only = true)")
    op.execute("ALTER MATERIALIZED VIEW exterior_sensors  SET (timescaledb.materialized_only = true)")
    op.execute("ALTER MATERIALIZED VIEW motion_hourly     SET (timescaledb.materialized_only = true)")
    op.execute("ALTER MATERIALIZED VIEW hue_lights_hourly SET (timescaledb.materialized_only = true)")
    op.execute("ALTER MATERIALIZED VIEW batteries_drain   SET (timescaledb.materialized_only = true)")
