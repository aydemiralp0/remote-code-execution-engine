"""link submissions to the api key that created them

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-24 00:00:00

"""
from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

revision: str = "0003"
down_revision: Union[str, None] = "0002"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Nullable: bu migration'dan önceki kayıtların sahibi bilinmiyor. Sahipsiz
    # kayıtlar silinmez ama API üzerinden kimseye gösterilmez.
    op.add_column("submissions", sa.Column("api_key_id", sa.String(), nullable=True))
    op.create_foreign_key(
        "fk_submissions_api_key_id", "submissions", "api_keys", ["api_key_id"], ["id"]
    )
    op.create_index("ix_submissions_api_key_id", "submissions", ["api_key_id"])


def downgrade() -> None:
    op.drop_index("ix_submissions_api_key_id", table_name="submissions")
    op.drop_constraint("fk_submissions_api_key_id", "submissions", type_="foreignkey")
    op.drop_column("submissions", "api_key_id")
