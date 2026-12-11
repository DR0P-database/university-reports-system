"""Unified university schema with physical FKs and weekly partitioned attendance.

Revision ID: 20261128_0001
Revises:
Create Date: 2026-11-28 22:15:00
"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "20261128_0001"
down_revision: str | Sequence[str] | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS pgcrypto")

    op.create_table(
        "universities",
        sa.Column(
            "id",
            sa.Uuid(),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("name", sa.String(length=500), nullable=False),
        sa.Column("short_name", sa.String(length=100), nullable=True),
        sa.Column("address", sa.Text(), nullable=True),
        sa.Column("website", sa.String(length=255), nullable=True),
        sa.Column("founded_year", sa.SmallInteger(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "founded_year IS NULL OR founded_year > 0",
            name=op.f("ck_universities_founded_year_positive"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_universities")),
    )

    op.create_table(
        "institutes",
        sa.Column(
            "id",
            sa.Uuid(),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("university_id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(length=500), nullable=False),
        sa.Column("short_name", sa.String(length=100), nullable=True),
        sa.Column("dean", sa.String(length=300), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["university_id"],
            ["universities.id"],
            name=op.f("fk_institutes_university_id_universities"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_institutes")),
    )
    op.create_index("ix_institutes_university_id", "institutes", ["university_id"])

    op.create_table(
        "departments",
        sa.Column(
            "id",
            sa.Uuid(),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("institute_id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(length=500), nullable=False),
        sa.Column("short_name", sa.String(length=100), nullable=True),
        sa.Column("head", sa.String(length=300), nullable=True),
        sa.Column("room", sa.String(length=50), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["institute_id"],
            ["institutes.id"],
            name=op.f("fk_departments_institute_id_institutes"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_departments")),
    )
    op.create_index("ix_departments_institute_id", "departments", ["institute_id"])

    op.create_table(
        "specialties",
        sa.Column(
            "id",
            sa.Uuid(),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("name", sa.String(length=500), nullable=False),
        sa.Column("code", sa.String(length=20), nullable=False),
        sa.Column("degree_level", sa.String(length=20), nullable=False),
        sa.Column("duration_years", sa.SmallInteger(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "degree_level IN ('bachelor', 'master', 'specialist')",
            name=op.f("ck_specialties_degree_level_allowed"),
        ),
        sa.CheckConstraint(
            "duration_years > 0",
            name=op.f("ck_specialties_duration_years_positive"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_specialties")),
        sa.UniqueConstraint("code", name=op.f("uq_specialties_code")),
    )

    op.create_table(
        "department_specialties",
        sa.Column("department_id", sa.Uuid(), nullable=False),
        sa.Column("specialty_id", sa.Uuid(), nullable=False),
        sa.Column(
            "is_primary",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["department_id"],
            ["departments.id"],
            name=op.f("fk_department_specialties_department_id_departments"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["specialty_id"],
            ["specialties.id"],
            name=op.f("fk_department_specialties_specialty_id_specialties"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint(
            "department_id", "specialty_id", name=op.f("pk_department_specialties")
        ),
    )
    op.create_index(
        "ix_department_specialties_specialty_id",
        "department_specialties",
        ["specialty_id"],
    )
    op.create_index(
        "uq_specialty_primary_department",
        "department_specialties",
        ["specialty_id"],
        unique=True,
        postgresql_where=sa.text("is_primary = true"),
    )

    op.create_table(
        "lecture_courses",
        sa.Column(
            "id",
            sa.Uuid(),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("specialty_id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(length=500), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("semester", sa.SmallInteger(), nullable=False),
        sa.Column("total_hours", sa.SmallInteger(), nullable=False),
        sa.Column(
            "lecture_hours",
            sa.SmallInteger(),
            server_default=sa.text("0"),
            nullable=False,
        ),
        sa.Column(
            "practice_hours",
            sa.SmallInteger(),
            server_default=sa.text("0"),
            nullable=False,
        ),
        sa.Column(
            "lab_hours",
            sa.SmallInteger(),
            server_default=sa.text("0"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "semester BETWEEN 1 AND 12",
            name=op.f("ck_lecture_courses_semester_valid"),
        ),
        sa.CheckConstraint(
            "total_hours >= 0",
            name=op.f("ck_lecture_courses_total_hours_nonnegative"),
        ),
        sa.CheckConstraint(
            "lecture_hours >= 0",
            name=op.f("ck_lecture_courses_lecture_hours_nonnegative"),
        ),
        sa.CheckConstraint(
            "practice_hours >= 0",
            name=op.f("ck_lecture_courses_practice_hours_nonnegative"),
        ),
        sa.CheckConstraint(
            "lab_hours >= 0",
            name=op.f("ck_lecture_courses_lab_hours_nonnegative"),
        ),
        sa.CheckConstraint(
            "lecture_hours + practice_hours + lab_hours <= total_hours",
            name=op.f("ck_lecture_courses_hours_sum_valid"),
        ),
        sa.ForeignKeyConstraint(
            ["specialty_id"],
            ["specialties.id"],
            name=op.f("fk_lecture_courses_specialty_id_specialties"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_lecture_courses")),
    )
    op.create_index(
        "ix_lecture_courses_specialty_id", "lecture_courses", ["specialty_id"]
    )

    op.create_table(
        "lectures",
        sa.Column(
            "id",
            sa.Uuid(),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("course_id", sa.Uuid(), nullable=False),
        sa.Column("title", sa.String(length=500), nullable=False),
        sa.Column("annotation", sa.Text(), nullable=True),
        sa.Column(
            "tags",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column("lecture_type", sa.String(length=20), nullable=False),
        sa.Column("order_number", sa.SmallInteger(), nullable=False),
        sa.Column(
            "duration_minutes",
            sa.SmallInteger(),
            server_default=sa.text("90"),
            nullable=False,
        ),
        sa.Column("requirements", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "lecture_type IN ('lecture', 'practice', 'lab')",
            name=op.f("ck_lectures_lecture_type_allowed"),
        ),
        sa.CheckConstraint(
            "order_number > 0", name=op.f("ck_lectures_order_number_positive")
        ),
        sa.CheckConstraint(
            "duration_minutes > 0", name=op.f("ck_lectures_duration_positive")
        ),
        sa.ForeignKeyConstraint(
            ["course_id"],
            ["lecture_courses.id"],
            name=op.f("fk_lectures_course_id_lecture_courses"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_lectures")),
        sa.UniqueConstraint("course_id", "order_number", name="uq_lecture_course_order"),
    )

    op.create_table(
        "lecture_materials",
        sa.Column(
            "id",
            sa.Uuid(),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("lecture_id", sa.Uuid(), nullable=False),
        sa.Column("content_type", sa.String(length=50), nullable=False),
        sa.Column("title", sa.String(length=500), nullable=True),
        sa.Column("file_url", sa.Text(), nullable=True),
        sa.Column("content_ref", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "content_type IN ('text', 'presentation', 'pdf', 'video_link', 'code_sample', 'exercise')",
            name=op.f("ck_lecture_materials_content_type_allowed"),
        ),
        sa.CheckConstraint(
            "content_ref IS NOT NULL OR file_url IS NOT NULL",
            name=op.f("ck_lecture_materials_material_has_content"),
        ),
        sa.ForeignKeyConstraint(
            ["lecture_id"],
            ["lectures.id"],
            name=op.f("fk_lecture_materials_lecture_id_lectures"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_lecture_materials")),
    )
    op.create_index(
        "ix_lecture_materials_lecture_id", "lecture_materials", ["lecture_id"]
    )

    op.create_table(
        "student_groups",
        sa.Column(
            "id",
            sa.Uuid(),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("specialty_id", sa.Uuid(), nullable=False),
        sa.Column("department_id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(length=50), nullable=False),
        sa.Column("enrollment_year", sa.SmallInteger(), nullable=False),
        sa.Column("curator", sa.String(length=300), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "enrollment_year > 0",
            name=op.f("ck_student_groups_enrollment_year_positive"),
        ),
        sa.ForeignKeyConstraint(
            ["specialty_id"],
            ["specialties.id"],
            name=op.f("fk_student_groups_specialty_id_specialties"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["department_id"],
            ["departments.id"],
            name=op.f("fk_student_groups_department_id_departments"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_student_groups")),
        sa.UniqueConstraint("name", name=op.f("uq_student_groups_name")),
    )
    op.create_index(
        "ix_student_groups_specialty_id", "student_groups", ["specialty_id"]
    )
    op.create_index(
        "ix_student_groups_department_id", "student_groups", ["department_id"]
    )

    op.create_table(
        "students",
        sa.Column(
            "id",
            sa.Uuid(),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("group_id", sa.Uuid(), nullable=False),
        sa.Column("first_name", sa.String(length=100), nullable=False),
        sa.Column("last_name", sa.String(length=100), nullable=False),
        sa.Column("patronymic", sa.String(length=100), nullable=True),
        sa.Column("email", sa.String(length=255), nullable=True),
        sa.Column("phone", sa.String(length=30), nullable=True),
        sa.Column("student_card_number", sa.String(length=50), nullable=True),
        sa.Column("enrollment_date", sa.Date(), nullable=False),
        sa.Column(
            "status",
            sa.String(length=20),
            server_default=sa.text("'active'"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "status IN ('active', 'academic_leave', 'expelled', 'graduated')",
            name=op.f("ck_students_status_allowed"),
        ),
        sa.ForeignKeyConstraint(
            ["group_id"],
            ["student_groups.id"],
            name=op.f("fk_students_group_id_student_groups"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_students")),
        sa.UniqueConstraint("email", name=op.f("uq_students_email")),
        sa.UniqueConstraint(
            "student_card_number", name=op.f("uq_students_student_card_number")
        ),
    )
    op.create_index("ix_students_group_id", "students", ["group_id"])

    op.create_table(
        "schedule",
        sa.Column(
            "id",
            sa.Uuid(),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("lecture_id", sa.Uuid(), nullable=False),
        sa.Column("group_id", sa.Uuid(), nullable=False),
        sa.Column("scheduled_date", sa.Date(), nullable=False),
        sa.Column("week_start_date", sa.Date(), nullable=False),
        sa.Column("start_time", sa.Time(), nullable=False),
        sa.Column("end_time", sa.Time(), nullable=False),
        sa.Column("classroom", sa.String(length=50), nullable=True),
        sa.Column("teacher_name", sa.String(length=300), nullable=True),
        sa.Column(
            "status",
            sa.String(length=20),
            server_default=sa.text("'scheduled'"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "end_time > start_time", name=op.f("ck_schedule_time_range_valid")
        ),
        sa.CheckConstraint(
            "status IN ('scheduled', 'completed', 'cancelled')",
            name=op.f("ck_schedule_status_allowed"),
        ),
        sa.CheckConstraint(
            "EXTRACT(ISODOW FROM week_start_date) = 1",
            name=op.f("ck_schedule_week_starts_on_monday"),
        ),
        sa.ForeignKeyConstraint(
            ["lecture_id"],
            ["lectures.id"],
            name=op.f("fk_schedule_lecture_id_lectures"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["group_id"],
            ["student_groups.id"],
            name=op.f("fk_schedule_group_id_student_groups"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_schedule")),
    )
    op.create_index("ix_schedule_lecture_id", "schedule", ["lecture_id"])
    op.create_index("ix_schedule_scheduled_date", "schedule", ["scheduled_date"])
    op.create_index("ix_schedule_week_start_date", "schedule", ["week_start_date"])
    op.create_index("ix_schedule_group_date", "schedule", ["group_id", "scheduled_date"])

    op.create_table(
        "attendance",
        sa.Column(
            "id",
            sa.Uuid(),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("schedule_id", sa.Uuid(), nullable=False),
        sa.Column("student_id", sa.Uuid(), nullable=False),
        sa.Column("week_start_date", sa.Date(), nullable=False),
        sa.Column(
            "is_present",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
        sa.Column("marked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("marked_by", sa.Uuid(), nullable=True),
        sa.Column("note", sa.String(length=500), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "EXTRACT(ISODOW FROM week_start_date) = 1",
            name=op.f("ck_attendance_week_starts_on_monday"),
        ),
        sa.ForeignKeyConstraint(
            ["schedule_id"],
            ["schedule.id"],
            name=op.f("fk_attendance_schedule_id_schedule"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["student_id"],
            ["students.id"],
            name=op.f("fk_attendance_student_id_students"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", "week_start_date", name=op.f("pk_attendance")),
        sa.UniqueConstraint(
            "schedule_id",
            "student_id",
            "week_start_date",
            name="uq_attendance_schedule_student_week",
        ),
        postgresql_partition_by="RANGE (week_start_date)",
    )
    op.create_index("ix_attendance_schedule_id", "attendance", ["schedule_id"])
    op.create_index("ix_attendance_student_id", "attendance", ["student_id"])
    op.create_index("ix_attendance_week_start_date", "attendance", ["week_start_date"])

    op.execute("""
        CREATE OR REPLACE FUNCTION public.ensure_attendance_partition(week date)
        RETURNS void LANGUAGE plpgsql AS $$
        DECLARE
            partition_name text;
        BEGIN
            IF week IS NULL OR EXTRACT(ISODOW FROM week) <> 1 THEN
                RAISE EXCEPTION 'week must be a Monday' USING ERRCODE = '22023';
            END IF;
            partition_name := 'attendance_w_' || to_char(week, 'YYYYMMDD');
            IF to_regclass('public.' || partition_name) IS NOT NULL THEN
                RETURN;
            END IF;
            PERFORM pg_advisory_xact_lock(731031, 1);
            IF to_regclass('public.' || partition_name) IS NULL THEN
                EXECUTE format(
                    'CREATE TABLE public.%I PARTITION OF public.attendance '
                    'FOR VALUES FROM (%L) TO (%L)',
                    partition_name, week, week + 7
                );
            END IF;
        END;
        $$
    """)

    op.execute(
        "SELECT public.ensure_attendance_partition(date_trunc('week', CURRENT_DATE)::date)"
    )


def downgrade() -> None:
    op.execute("DROP FUNCTION IF EXISTS public.ensure_attendance_partition(date)")
    op.drop_table("attendance")
    op.drop_table("schedule")
    op.drop_table("students")
    op.drop_table("student_groups")
    op.drop_table("lecture_materials")
    op.drop_table("lectures")
    op.drop_table("lecture_courses")
    op.drop_table("department_specialties")
    op.drop_table("specialties")
    op.drop_table("departments")
    op.drop_table("institutes")
    op.drop_table("universities")
