"""Add partial btree index to speed up /insights/llm/summary

Revision ID: 006
Revises: 005
Create Date: 2026-04-15

The /insights/llm/summary endpoint runs
  SELECT DISTINCT ON (fact_type, (metadata->>'room_name')) ...
  FROM facts
  WHERE fact_type LIKE 'llm_%' AND time >= :since
  ORDER BY fact_type, (metadata->>'room_name'), time DESC

A partial index on (fact_type, (metadata->>'room_name'), time DESC)
restricted to fact_type LIKE 'llm_%' lets the planner serve the DISTINCT ON
directly from the index instead of hash-aggregating JSONB extractions.
"""
from typing import Sequence, Union

from alembic import op

revision: str = "006"
down_revision: Union[str, None] = "005"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_facts_llm_type_room_time
            ON facts (fact_type, (metadata->>'room_name'), time DESC)
            WHERE fact_type LIKE 'llm_%'
        """
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS idx_facts_llm_type_room_time")
