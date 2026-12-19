"""Link lecture courses to graduating department and drop lecture tags.

Revision ID: 20261219_0002
Revises: 20261128_0001
Create Date: 2026-12-19 11:55:00
"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "20261219_0002"
down_revision: str | Sequence[str] | None = "20261128_0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "lecture_courses",
        sa.Column("department_id", sa.Uuid(), nullable=True),
    )
    op.create_foreign_key(
        "fk_lecture_courses_department_id_departments",
        "lecture_courses",
        "departments",
        ["department_id"],
        ["id"],
        ondelete="RESTRICT",
    )
    op.create_index(
        "ix_lecture_courses_department_id",
        "lecture_courses",
        ["department_id"],
        unique=False,
    )
    op.drop_column("lectures", "tags")


def downgrade() -> None:
    op.add_column(
        "lectures",
        sa.Column(
            "tags",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
    )
    op.drop_index("ix_lecture_courses_department_id", table_name="lecture_courses")
    op.drop_constraint(
        "fk_lecture_courses_department_id_departments",
        "lecture_courses",
        type_="foreignkey",
    )
    op.drop_column("lecture_courses", "department_id")
