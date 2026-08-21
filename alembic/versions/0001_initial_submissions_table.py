"""initial submissions table

Revision ID: 0001
Revises:
Create Date: 2026-08-18 00:00:00

"""
from typing import Sequence, Union

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import ENUM as PG_ENUM

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0001"
down_revision: Union[str, None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


SUBMISSION_STATUS_VALUES = (
    "PENDING",
    "PROCESSING",
    "SUCCESS",
    "COMPILE_OR_RUNTIME_ERROR",
    "TIMEOUT",
    "UNSUPPORTED_LANGUAGE",
    "SYSTEM_ERROR",
)


def upgrade() -> None:
    """Upgrade schema."""
    # ÖNEMLİ: create_type parametresi generic sa.Enum'da değil, PostgreSQL'e
    # özel postgresql.ENUM sınıfında geçerlidir. sa.Enum ile create_type
    # sessizce yutulur ve hiçbir etkisi olmaz — bu yüzden ilk denemede enum
    # hem burada hem create_table içinde iki kez oluşturulmaya çalışılıp
    # "already exists" hatası alınmıştı. postgresql.ENUM + create_type=False
    # ile CREATE TYPE sadece bir kez çalışır.
    submission_status = PG_ENUM(*SUBMISSION_STATUS_VALUES, name="submission_status")
    submission_status.create(op.get_bind(), checkfirst=True)

    submission_status_no_create = PG_ENUM(
        *SUBMISSION_STATUS_VALUES, name="submission_status", create_type=False
    )

    op.create_table(
        "submissions",
        sa.Column("id", sa.String(), primary_key=True, index=True),
        sa.Column("language", sa.String()),
        sa.Column("code", sa.Text()),
        sa.Column(
            "status",
            submission_status_no_create,
            nullable=False,
            server_default="PENDING",
        ),
        sa.Column("output", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(),
            nullable=False,
            server_default=sa.func.now(),
        ),
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_table("submissions")
    PG_ENUM(name="submission_status").drop(op.get_bind(), checkfirst=True)
