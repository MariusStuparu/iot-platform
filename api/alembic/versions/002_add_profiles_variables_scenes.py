"""Add profiles, global_variables, and scenes tables

Revision ID: 002
Revises: 001
Create Date: 2026-03-02

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision: str = "002"
down_revision: Union[str, None] = "001"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    conn = op.get_bind()
    inspector = sa.inspect(conn)
    existing_tables = inspector.get_table_names()

    if "profiles" not in existing_tables:
        op.create_table(
            "profiles",
            sa.Column("profile_id", sa.Integer, primary_key=True),
            sa.Column("profile_name", sa.Text, nullable=False),
            sa.Column("active", sa.Boolean, nullable=False, server_default=sa.text("false")),
            sa.Column("last_seen", sa.DateTime(timezone=True), server_default=sa.text("NOW()")),
        )

    if "global_variables" not in existing_tables:
        op.create_table(
            "global_variables",
            sa.Column("name", sa.Text, primary_key=True),
            sa.Column("value", sa.Text),
            sa.Column("read_only", sa.Boolean, nullable=False, server_default=sa.text("false")),
            sa.Column("last_seen", sa.DateTime(timezone=True), server_default=sa.text("NOW()")),
        )

    if "scenes" not in existing_tables:
        op.create_table(
            "scenes",
            sa.Column("scene_id", sa.Integer, primary_key=True),
            sa.Column("scene_name", sa.Text, nullable=False),
            sa.Column("running", sa.Boolean, nullable=False, server_default=sa.text("false")),
            sa.Column("running_instances", sa.Integer, nullable=False, server_default=sa.text("0")),
            sa.Column("enabled", sa.Boolean, nullable=False, server_default=sa.text("true")),
            sa.Column("last_seen", sa.DateTime(timezone=True), server_default=sa.text("NOW()")),
        )


def downgrade() -> None:
    op.drop_table("scenes")
    op.drop_table("global_variables")
    op.drop_table("profiles")
