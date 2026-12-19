from __future__ import annotations

from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from shared.http_common import dependency_error, serialize_student
from shared.models import Student
from shared.stores import RedisStudentCache


async def get_student_by_card(
    redis: RedisStudentCache, session_factory: Any, card_number: str
) -> tuple[dict[str, Any] | None, bool]:
    cached = await redis.get_by_card(card_number)
    if cached is not None:
        return cached, True
    try:
        async with session_factory() as session:
            row = await session.scalar(
                select(Student).where(Student.student_card_number == card_number)
            )
    except SQLAlchemyError as exc:
        raise dependency_error("postgresql", "PostgreSQL student card lookup failed") from exc
    if row is None:
        return None, False
    card = serialize_student(row)
    await redis.set_student(card)
    return card, False


async def load_students_cache_aside(
    redis: RedisStudentCache, session_factory: Any, student_ids: list[UUID]
) -> tuple[dict[str, dict[str, Any]], bool]:
    if not student_ids:
        return {}, True
    id_strs = [str(sid) for sid in student_ids]
    cached, redis_ok = await redis.get_many_by_ids_with_status(id_strs)
    missing = [UUID(sid) for sid in id_strs if sid not in cached]
    if missing:
        try:
            async with session_factory() as session:
                rows = list(
                    await session.scalars(select(Student).where(Student.id.in_(missing)))
                )
        except SQLAlchemyError as exc:
            raise dependency_error("postgresql", "PostgreSQL students query failed") from exc
        fetched = [serialize_student(row) for row in rows]
        for card in fetched:
            cached[card["id"]] = card
        if fetched and redis_ok:
            await redis.set_many(fetched)
    return cached, redis_ok
