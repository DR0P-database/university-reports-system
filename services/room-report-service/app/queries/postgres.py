from __future__ import annotations

from datetime import date
from typing import Any
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError

from shared.http_common import dependency_error, serialize_group, serialize_schedule
from shared.models import Lecture, LectureCourse, Schedule, Student, StudentGroup


async def get_course_and_lectures(
    session_factory: Any, course_id: UUID, semester: int
) -> tuple[LectureCourse, list[Lecture]]:
    try:
        async with session_factory() as session:
            course = await session.get(LectureCourse, course_id)
            if course is None:
                raise HTTPException(404, "Course not found")
            if course.semester != semester:
                raise HTTPException(422, "Course semester does not match the requested semester")
            lectures = list(
                await session.scalars(
                    select(Lecture)
                    .where(Lecture.course_id == course_id)
                    .order_by(Lecture.order_number, Lecture.id)
                )
            )
            return course, lectures
    except HTTPException:
        raise
    except SQLAlchemyError as exc:
        raise dependency_error("postgresql", "PostgreSQL course/lecture query failed") from exc


async def get_stream_groups_and_students(
    session_factory: Any, specialty_id: UUID, enrollment_year: int
) -> tuple[list[dict[str, Any]], int]:
    try:
        async with session_factory() as session:
            group_rows = list(
                await session.scalars(
                    select(StudentGroup)
                    .where(
                        StudentGroup.specialty_id == specialty_id,
                        StudentGroup.enrollment_year == enrollment_year,
                    )
                    .order_by(StudentGroup.name, StudentGroup.id)
                )
            )
            groups = [serialize_group(row) for row in group_rows]
            if not group_rows:
                return groups, 0
            count = await session.scalar(
                select(func.count(func.distinct(Student.id))).where(
                    Student.group_id.in_([row.id for row in group_rows]),
                    Student.status == "active",
                )
            )
            return groups, int(count or 0)
    except SQLAlchemyError as exc:
        raise dependency_error("postgresql", "PostgreSQL cohort fallback query failed") from exc


async def get_schedules_in_year(session_factory: Any, year: int) -> list[dict[str, Any]]:
    try:
        async with session_factory() as session:
            rows = list(
                await session.scalars(
                    select(Schedule)
                    .where(
                        Schedule.scheduled_date >= date(year, 1, 1),
                        Schedule.scheduled_date <= date(year, 12, 31),
                        Schedule.status != "cancelled",
                    )
                    .order_by(Schedule.scheduled_date, Schedule.start_time, Schedule.id)
                )
            )
            return [serialize_schedule(row) for row in rows]
    except SQLAlchemyError as exc:
        raise dependency_error("postgresql", "PostgreSQL schedule fallback query failed") from exc


async def resolve_lectures_to_courses(
    session_factory: Any, lecture_ids: list[UUID]
) -> tuple[dict[str, UUID], list[LectureCourse]]:
    try:
        async with session_factory() as session:
            lecture_rows = list(
                await session.scalars(select(Lecture).where(Lecture.id.in_(lecture_ids)))
            )
            lec_to_course = {str(row.id): row.course_id for row in lecture_rows}
            course_ids = sorted(set(lec_to_course.values()))
            if not course_ids:
                return lec_to_course, []
            course_rows = list(
                await session.scalars(
                    select(LectureCourse).where(LectureCourse.id.in_(course_ids))
                )
            )
            return lec_to_course, course_rows
    except SQLAlchemyError as exc:
        raise dependency_error("postgresql", "PostgreSQL courses query failed") from exc
