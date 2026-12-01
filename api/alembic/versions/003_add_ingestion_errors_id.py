"""Add id and time columns to ingestion_errors table

Revision ID: 003
Revises: 002
Create Date: 2026-03-05

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision: str = "003"
down_revision: Union[str, None] = "002"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    conn = op.get_bind()
    inspector = sa.inspect(conn)
    columns = [c["name"] for c in inspector.get_columns("ingestion_errors")]

    if "time" not in columns:
        op.add_column(
            "ingestion_errors",
            sa.Column("time", sa.DateTime(timezone=True), server_default=sa.text("NOW()")),
        )

    if "id" not in columns:
        op.add_column("ingestion_errors", sa.Column("id", sa.BigInteger, autoincrement=True))
        op.execute("CREATE SEQUENCE IF NOT EXISTS ingestion_errors_id_seq OWNED BY ingestion_errors.id")
        op.execute("ALTER TABLE ingestion_errors ALTER COLUMN id SET DEFAULT nextval('ingestion_errors_id_seq')")
        op.execute("UPDATE ingestion_errors SET id = nextval('ingestion_errors_id_seq') WHERE id IS NULL")


def downgrade() -> None:
    pass
