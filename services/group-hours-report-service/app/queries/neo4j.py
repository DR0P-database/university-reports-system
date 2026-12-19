from __future__ import annotations

from pathlib import Path
from typing import Any
from uuid import UUID

from shared.stores import Neo4jGraphStore

# Cypher-запросы хранятся в отдельных файлах рядом с модулем
GROUP_STUDENTS_SCHEDULES_CYPHER = (
    Path(__file__).parent / "group_students_schedules.cypher"
).read_text(encoding="utf-8")
GROUPS_LIST_CYPHER = (Path(__file__).parent / "groups_list.cypher").read_text(encoding="utf-8")


async def list_groups(neo4j: Neo4jGraphStore, limit: int, offset: int) -> dict[str, Any]:
    """Список учебных групп из графа Neo4j."""
    return await neo4j.list_groups(limit=limit, offset=offset)


async def get_group_students_and_schedules(
    neo4j: Neo4jGraphStore, group_id: UUID
) -> dict[str, Any] | None:
    """Один обход графа Neo4j: StudentGroup -> Student + Schedule."""
    return await neo4j.get_group_students_and_schedules(group_id)
