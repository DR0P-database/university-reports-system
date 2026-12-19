from __future__ import annotations

from shared.db import Base
from shared.models import (
    Attendance,
    Department,
    DepartmentSpecialty,
    Institute,
    Lecture,
    LectureCourse,
    LectureMaterial,
    Schedule,
    Specialty,
    Student,
    StudentGroup,
    University,
)


def test_all_twelve_tables_in_unified_metadata() -> None:
    expected = {
        "universities",
        "institutes",
        "departments",
        "specialties",
        "department_specialties",
        "lecture_courses",
        "lectures",
        "lecture_materials",
        "student_groups",
        "students",
        "schedule",
        "attendance",
    }
    assert set(Base.metadata.tables.keys()) == expected


def test_cross_domain_physical_foreign_keys_exist() -> None:
    def fk_targets(model: type) -> set[str]:
        return {fk.target_fullname for fk in model.__table__.foreign_keys}

    assert fk_targets(StudentGroup) == {"specialties.id", "departments.id"}
    assert fk_targets(Student) == {"student_groups.id"}
    assert fk_targets(Schedule) == {"lectures.id", "student_groups.id"}
    assert fk_targets(Attendance) == {"schedule.id", "students.id"}
    assert fk_targets(Institute) == {"universities.id"}
    assert fk_targets(Department) == {"institutes.id"}
    assert fk_targets(DepartmentSpecialty) == {"departments.id", "specialties.id"}
    assert fk_targets(LectureCourse) == {"specialties.id", "departments.id"}
    assert fk_targets(Lecture) == {"lecture_courses.id"}
    assert fk_targets(LectureMaterial) == {"lectures.id"}
    assert fk_targets(University) == set()
    assert fk_targets(Specialty) == set()


def test_attendance_partitioning_and_composite_pk() -> None:
    table = Attendance.__table__
    assert table.dialect_options["postgresql"]["partition_by"] == "RANGE (week_start_date)"
    assert [col.name for col in table.primary_key.columns] == ["id", "week_start_date"]
    unique_names = {c.name for c in table.constraints}
    assert "uq_attendance_schedule_student_week" in unique_names


def test_lecture_materials_keeps_content_ref_and_file_url_only() -> None:
    columns = set(LectureMaterial.__table__.columns.keys())
    assert "content_ref" in columns
    assert "file_url" in columns
    assert "content_text" not in columns
    assert "metadata_json" not in columns


def test_alembic_offline_ddl_renders_all_tables_fks_and_partitioning() -> None:
    import subprocess
    import sys
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    result = subprocess.run(
        [sys.executable, "-m", "alembic", "-c", "shared/alembic.ini", "upgrade", "head", "--sql"],
        cwd=root,
        capture_output=True,
        text=True,
        check=True,
    )
    sql = result.stdout
    for expected_fragment in (
        "CREATE TABLE universities",
        "CREATE TABLE student_groups",
        "FOREIGN KEY(specialty_id) REFERENCES specialties (id) ON DELETE RESTRICT",
        "FOREIGN KEY(department_id) REFERENCES departments (id) ON DELETE RESTRICT",
        "FOREIGN KEY(lecture_id) REFERENCES lectures (id) ON DELETE RESTRICT",
        "FOREIGN KEY(group_id) REFERENCES student_groups (id) ON DELETE RESTRICT",
        "FOREIGN KEY(schedule_id) REFERENCES schedule (id) ON DELETE RESTRICT",
        "FOREIGN KEY(student_id) REFERENCES students (id) ON DELETE RESTRICT",
        "PARTITION BY RANGE (week_start_date)",
        "ensure_attendance_partition",
    ):
        assert expected_fragment in sql, f"Missing DDL fragment: {expected_fragment}"
