from __future__ import annotations

from pathlib import Path
from typing import Any
from uuid import UUID

from shared.stores import Neo4jGraphStore

# Cypher-запросы хранятся в отдельных файлах рядом с модулем
STREAM_STUDENTS_CYPHER = (Path(__file__).parent / "stream_students.cypher").read_text(encoding="utf-8")
SCHEDULES_IN_YEAR_CYPHER = (Path(__file__).parent / "schedules_in_year.cypher").read_text(encoding="utf-8")


async def get_stream_groups_and_students(
    neo4j: Neo4jGraphStore, specialty_id: UUID, enrollment_year: int
) -> tuple[list[dict[str, Any]], int]:
    """Обход графа Neo4j: Specialty <- StudentGroup -> active Student."""
    return await neo4j.find_groups_and_active_students_for_specialty(
        specialty_id=specialty_id,
        enrollment_year=enrollment_year,
    )


async def get_schedules_in_year(
    neo4j: Neo4jGraphStore, year: int
) -> list[dict[str, Any]]:
    """Выборка неотменённых занятий за календарный год из Neo4j."""
    return await neo4j.find_non_cancelled_schedules_in_year(year)
