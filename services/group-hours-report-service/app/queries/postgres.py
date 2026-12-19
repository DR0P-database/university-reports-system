from __future__ import annotations

from datetime import date
from typing import Any
from uuid import UUID

from sqlalchemy import and_, func, select
from sqlalchemy.exc import SQLAlchemyError

from shared.http_common import (
    dependency_error,
    serialize_group,
    serialize_schedule,
    serialize_student,
)
from shared.models import (
    Attendance,
    Lecture,
    LectureCourse,
    Schedule,
    Student,
    StudentGroup,
)


async def list_groups(session_factory: Any, limit: int, offset: int) -> dict[str, Any]:
    try:
        async with session_factory() as session:
            total = await session.scalar(select(func.count(StudentGroup.id)))
            rows = list(
                await session.scalars(
                    select(StudentGroup)
                    .order_by(StudentGroup.name, StudentGroup.id)
                    .limit(limit)
                    .offset(offset)
                )
            )
            return {
                "items": [serialize_group(row) for row in rows],
                "limit": limit,
                "offset": offset,
                "total": int(total or 0),
            }
    except SQLAlchemyError as exc:
        raise dependency_error("postgresql", "PostgreSQL groups query failed") from exc


async def get_group_students_and_schedules(
    session_factory: Any, group_id: UUID
) -> dict[str, Any] | None:
    try:
        async with session_factory() as session:
            group = await session.get(StudentGroup, group_id)
            if group is None:
                return None
            students = list(
                await session.scalars(
                    select(Student)
                    .where(Student.group_id == group_id)
                    .order_by(Student.last_name, Student.first_name, Student.id)
                )
            )
            schedules = list(
                await session.scalars(
                    select(Schedule)
                    .where(Schedule.group_id == group_id)
                    .order_by(Schedule.scheduled_date, Schedule.start_time, Schedule.id)
                )
            )
            return {
                "group": serialize_group(group),
                "students": [serialize_student(row) for row in students],
                "schedules": [serialize_schedule(row) for row in schedules],
            }
    except SQLAlchemyError as exc:
        raise dependency_error("postgresql", "PostgreSQL group fallback query failed") from exc


async def get_special_courses_and_lectures(
    session_factory: Any,
    specialty_id: UUID,
    department_id: UUID,
    schedule_lecture_ids: list[UUID],
) -> tuple[list[LectureCourse], list[Lecture]]:
    """Select special courses (course.department_id == group.department_id) & their lectures."""
    try:
        async with session_factory() as session:
            courses = list(
                await session.scalars(
                    select(LectureCourse).where(
                        LectureCourse.specialty_id == specialty_id,
                        LectureCourse.department_id == department_id,
                    )
                )
            )
            course_ids = [row.id for row in courses]
            lectures: list[Lecture] = []
            if schedule_lecture_ids and course_ids:
                lectures = list(
                    await session.scalars(
                        select(Lecture).where(
                            Lecture.id.in_(schedule_lecture_ids),
                            Lecture.course_id.in_(course_ids),
                            Lecture.lecture_type == "lecture",
                        )
                    )
                )
            return courses, lectures
    except SQLAlchemyError as exc:
        raise dependency_error("postgresql", "PostgreSQL courses/lectures query failed") from exc


async def get_present_attendance(
    session_factory: Any,
    schedule_ids: list[UUID],
    week_dates: list[date],
    student_ids: list[UUID],
) -> list[Attendance]:
    if not schedule_ids or not student_ids:
        return []
    try:
        async with session_factory() as session:
            return list(
                await session.scalars(
                    select(Attendance).where(
                        and_(
                            Attendance.schedule_id.in_(schedule_ids),  # список ID конкретных пар из расписания, которые уже прошли у группы по спецкурсу
                            Attendance.week_start_date.in_(week_dates),
                            Attendance.student_id.in_(student_ids),
                            Attendance.is_present.is_(True),
                        )
                    )
                )
            )
    except SQLAlchemyError as exc:
        raise dependency_error("postgresql", "PostgreSQL attendance query failed") from exc
