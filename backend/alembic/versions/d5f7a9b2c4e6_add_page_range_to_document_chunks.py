"""add page range to document chunks

Revision ID: d5f7a9b2c4e6
Revises: c2e4f6a8b1d3
Create Date: 2027-01-01 00:00:00.000000
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "d5f7a9b2c4e6"
down_revision: Union[str, None] = "c2e4f6a8b1d3"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("document_chunks", sa.Column("page_start", sa.Integer(), nullable=True))
    op.add_column("document_chunks", sa.Column("page_end", sa.Integer(), nullable=True))


def downgrade() -> None:
    op.drop_column("document_chunks", "page_end")
    op.drop_column("document_chunks", "page_start")
