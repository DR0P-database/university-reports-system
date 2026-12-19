from __future__ import annotations

from datetime import date
from typing import Any, Literal
from uuid import UUID

from sqlalchemy import and_, select
from sqlalchemy.exc import SQLAlchemyError

from shared.http_common import dependency_error, serialize_group, serialize_schedule
from shared.models import (
    Attendance,
    Lecture,
    LectureMaterial,
    Schedule,
    StudentGroup,
)
from shared.stores import MongoMaterialStore, StorageUnavailable


def _text_matches(text: str | None, term: str, mode: Literal["phrase", "words"]) -> bool:
    haystack = (text or "").casefold()
    needle = term.casefold().strip()
    if not haystack or not needle:
        return False
    if mode == "phrase":
        return needle in haystack
    tokens = [tok for tok in needle.split() if tok]
    return bool(tokens) and all(tok in haystack for tok in tokens)


async def fallback_search_lectures(
    session_factory: Any,
    mongo: MongoMaterialStore,
    term: str,
    mode: Literal["phrase", "words"],
    course_id: UUID | None,
) -> tuple[list[UUID], bool]:
    try:
        async with session_factory() as session:
            stmt = select(Lecture).where(Lecture.lecture_type == "lecture")
            if course_id is not None:
                stmt = stmt.where(Lecture.course_id == course_id)
            lectures = list(await session.scalars(stmt))
            if not lectures:
                return [], True
            materials = list(
                await session.scalars(
                    select(LectureMaterial).where(
                        LectureMaterial.lecture_id.in_([row.id for row in lectures]),
                        LectureMaterial.content_ref.is_not(None),
                    )
                )
            )
    except SQLAlchemyError as exc:
        raise dependency_error("postgresql", "PostgreSQL fallback search failed") from exc

    matched: set[UUID] = {row.id for row in lectures if _text_matches(row.annotation, term, mode)}
    mongo_ok = True
    if materials:
        try:
            docs = await mongo.get_many([m.id for m in materials])
            for mat in materials:
                if _text_matches(docs.get(str(mat.id), {}).get("content_text"), term, mode):
                    matched.add(mat.lecture_id)
        except StorageUnavailable:
            mongo_ok = False
    return sorted(matched), mongo_ok


async def filter_lectures_by_course(
    session_factory: Any, lecture_ids: list[UUID], course_id: UUID
) -> list[UUID]:
    try:
        async with session_factory() as session:
            rows = list(
                await session.scalars(
                    select(Lecture.id).where(
                        Lecture.id.in_(lecture_ids),
                        Lecture.course_id == course_id,
                    )
                )
            )
            return sorted(rows)
    except SQLAlchemyError as exc:
        raise dependency_error("postgresql", "PostgreSQL course filter failed") from exc


async def get_completed_schedules(
    session_factory: Any,
    lecture_ids: list[UUID],
    date_from: date,
    date_to: date,
) -> list[dict[str, Any]]:
    if not lecture_ids:
        return []
    try:
        async with session_factory() as session:
            rows = list(
                await session.scalars(
                    select(Schedule).where(
                        Schedule.lecture_id.in_(lecture_ids),
                        Schedule.scheduled_date >= date_from,
                        Schedule.scheduled_date <= date_to,
                        Schedule.status == "completed",
                    )
                )
            )
            return [
                {
                    "id": str(row.id),
                    "lecture_id": str(row.lecture_id),
                    "group_id": str(row.group_id),
                    "scheduled_date": str(row.scheduled_date),
                    "week_start_date": str(row.week_start_date),
                    "status": row.status,
                }
                for row in rows
            ]
    except SQLAlchemyError as exc:
        raise dependency_error("postgresql", "PostgreSQL schedule query failed") from exc


async def get_groups_filtered(
    session_factory: Any,
    group_ids: list[UUID],
    department_id: UUID | None = None,
    specialty_id: UUID | None = None,
) -> dict[str, dict[str, Any]]:
    if not group_ids:
        return {}
    try:
        async with session_factory() as session:
            stmt = select(StudentGroup).where(StudentGroup.id.in_(group_ids))
            if department_id is not None:
                stmt = stmt.where(StudentGroup.department_id == department_id)
            if specialty_id is not None:
                stmt = stmt.where(StudentGroup.specialty_id == specialty_id)
            rows = list(await session.scalars(stmt))
            return {str(row.id): serialize_group(row) for row in rows}
    except SQLAlchemyError as exc:
        raise dependency_error("postgresql", "PostgreSQL groups query failed") from exc


async def get_attendance_for_schedules(
    session_factory: Any,
    schedule_ids: list[UUID],
    week_dates: list[date],
) -> list[Attendance]:
    if not schedule_ids:
        return []
    try:
        async with session_factory() as session:
            return list(
                await session.scalars(
                    select(Attendance).where(
                        and_(
                            Attendance.schedule_id.in_(schedule_ids),
                            Attendance.week_start_date.in_(week_dates),
                        )
                    )
                )
            )
    except SQLAlchemyError as exc:
        raise dependency_error("postgresql", "PostgreSQL attendance query failed") from exc


async def get_lecture_and_materials(
    session_factory: Any, lecture_id: UUID
) -> tuple[Lecture | None, list[LectureMaterial]]:
    try:
        async with session_factory() as session:
            lecture = await session.get(Lecture, lecture_id)
            if lecture is None:
                return None, []
            materials = list(
                await session.scalars(
                    select(LectureMaterial)
                    .where(LectureMaterial.lecture_id == lecture_id)
                    .order_by(LectureMaterial.created_at, LectureMaterial.id)
                )
            )
            return lecture, materials
    except SQLAlchemyError as exc:
        raise dependency_error("postgresql", "PostgreSQL materials query failed") from exc
