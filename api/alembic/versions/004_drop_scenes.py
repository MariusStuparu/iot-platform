"""Drop scenes table

Revision ID: 004
Revises: 003
Create Date: 2026-03-12

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision: str = "004"
down_revision: Union[str, None] = "003"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.drop_table("scenes")


def downgrade() -> None:
    op.create_table(
        "scenes",
        sa.Column("scene_id", sa.Integer, primary_key=True),
        sa.Column("scene_name", sa.Text, nullable=False),
        sa.Column("running", sa.Boolean, nullable=False, server_default=sa.text("false")),
        sa.Column("running_instances", sa.Integer, nullable=False, server_default=sa.text("0")),
        sa.Column("enabled", sa.Boolean, nullable=False, server_default=sa.text("true")),
        sa.Column("last_seen", sa.DateTime(timezone=True), server_default=sa.text("NOW()")),
    )
