from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Any
from uuid import UUID

from shared.stores import Neo4jGraphStore, StorageUnavailable

# Запрос хранится в отдельном .cypher-файле рядом с модулем
SCHEDULES_CYPHER = (Path(__file__).parent / "schedules.cypher").read_text(encoding="utf-8")


async def find_completed_schedules_groups_and_students(
    neo4j: Neo4jGraphStore,
    lecture_ids: list[UUID],
    date_from: date,
    date_to: date,
    department_id: UUID | None = None,
    specialty_id: UUID | None = None,
) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]], list[UUID]]:
    """Один Cypher-запрос в Neo4j: расписание + группы + student_id по найденным лекциям."""
    if not lecture_ids:
        return [], {}, []
    try:
        async with neo4j.session() as session:
            result = await session.run(
                SCHEDULES_CYPHER,
                lecture_ids=[str(lid) for lid in lecture_ids],
                date_from=date_from.isoformat(),
                date_to=date_to.isoformat(),
                department_id=str(department_id) if department_id else None,
                specialty_id=str(specialty_id) if specialty_id else None,
            )
            schedules: list[dict[str, Any]] = []
            groups: dict[str, dict[str, Any]] = {}
            student_ids: set[UUID] = set()
            async for record in result:
                schedules.append(dict(record["sc"]))
                g = dict(record["g"])
                groups[str(g["id"])] = g
                for sid in record["student_ids"] or []:
                    if sid:
                        student_ids.add(UUID(str(sid)))
            return schedules, groups, sorted(student_ids)
    except Exception as exc:
        raise StorageUnavailable("neo4j", "Neo4j schedules query failed") from exc
