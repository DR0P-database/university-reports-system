from __future__ import annotations

from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from shared.http_common import dependency_error, serialize_student
from shared.models import Student
from shared.stores import RedisStudentCache


async def hydrate_students_cache_aside(
    redis: RedisStudentCache,
    session_factory: Any,
    student_stubs: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], bool]:
    """Read student cards from Redis; hydrate misses from PostgreSQL."""
    if not student_stubs:
        return [], True

    ids = [str(row["id"]) for row in student_stubs]
    cached, redis_ok = await redis.get_many_by_ids_with_status(ids)
    missing = [UUID(sid) for sid in ids if sid not in cached]

    if missing:
        try:
            async with session_factory() as session:
                rows = list(
                    await session.scalars(select(Student).where(Student.id.in_(missing)))
                )
        except SQLAlchemyError as exc:
            raise dependency_error("postgresql", "PostgreSQL students lookup failed") from exc
        fetched = [serialize_student(row) for row in rows]
        for card in fetched:
            cached[card["id"]] = card
        if fetched and redis_ok:
            await redis.set_many(fetched)

    hydrated = [cached[sid] for sid in ids if sid in cached]
    hydrated.sort(key=lambda s: (s.get("last_name", ""), s.get("first_name", ""), s["id"]))
    return hydrated, redis_ok
