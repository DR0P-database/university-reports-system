from __future__ import annotations

import os
from typing import Any
from uuid import UUID

from neo4j import AsyncDriver, AsyncGraphDatabase
from neo4j.exceptions import DriverError, Neo4jError

from shared.stores.exceptions import StorageUnavailable

NEO4J_LABELS = (
    "University",
    "Institute",
    "Department",
    "Specialty",
    "StudentGroup",
    "Student",
    "Schedule",
)


class Neo4jGraphStore:
    def __init__(self) -> None:
        self._driver: AsyncDriver | None = None
        self._schema_ready = False

    def driver(self) -> AsyncDriver:
        if self._driver is None:
            self._driver = AsyncGraphDatabase.driver(
                os.getenv("NEO4J_URI", "bolt://neo4j:7687"),
                auth=(
                    os.getenv("NEO4J_USER", "neo4j"),
                    os.getenv("NEO4J_PASSWORD", "neo4j-local-password"),
                ),
                connection_timeout=3,
            )
        return self._driver

    async def ping(self) -> None:
        try:
            await self.driver().verify_connectivity()
        except (DriverError, Neo4jError, OSError, ValueError) as exc:
            raise StorageUnavailable("neo4j", "Neo4j is unavailable") from exc

    async def ensure_schema(self) -> None:
        if self._schema_ready:
            return
        try:
            async with self.driver().session() as session:
                for label in NEO4J_LABELS:
                    result = await session.run(
                        f"CREATE CONSTRAINT graph_{label.lower()}_id IF NOT EXISTS "
                        f"FOR (node:{label}) REQUIRE node.id IS UNIQUE"
                    )
                    await result.consume()
            self._schema_ready = True
        except (DriverError, Neo4jError, OSError, ValueError) as exc:
            raise StorageUnavailable(
                "neo4j", "Neo4j schema initialization failed"
            ) from exc

    async def find_groups_and_active_students_for_specialty(
        self,
        specialty_id: UUID | str,
        enrollment_year: int,
    ) -> tuple[list[dict[str, Any]], int]:
        """Traverse Specialty <- StudentGroup -> active Student in Neo4j."""
        query = """
        MATCH (g:StudentGroup {enrollment_year: $enrollment_year})
              -[:STUDIES_SPECIALTY]->(:Specialty {id: $specialty_id})
        OPTIONAL MATCH (g)-[:HAS_STUDENT]->(s:Student {status: 'active'})
        WITH g, collect(DISTINCT s.id) AS active_student_ids
        RETURN properties(g) AS group, active_student_ids
        ORDER BY g.name, g.id
        """
        try:
            async with self.driver().session() as session:
                cursor = await session.run(
                    query,
                    specialty_id=str(specialty_id),
                    enrollment_year=enrollment_year,
                )
                groups: list[dict[str, Any]] = []
                unique_students: set[str] = set()
                async for record in cursor:
                    groups.append(dict(record["group"]))
                    for student_id in record["active_student_ids"]:
                        if student_id is not None:
                            unique_students.add(str(student_id))
                return groups, len(unique_students)
        except (DriverError, Neo4jError, OSError, ValueError) as exc:
            raise StorageUnavailable("neo4j", "Neo4j query failed") from exc

    async def find_non_cancelled_schedules_in_year(
        self, year: int
    ) -> list[dict[str, Any]]:
        """Read non-cancelled Schedule nodes for a calendar year from Neo4j."""
        query = """
        MATCH (:StudentGroup)-[:HAS_SCHEDULE]->(sc:Schedule)
        WHERE sc.scheduled_date >= $date_from
          AND sc.scheduled_date <= $date_to
          AND sc.status <> 'cancelled'
        RETURN properties(sc) AS schedule
        ORDER BY sc.scheduled_date, sc.start_time, sc.id
        """
        try:
            async with self.driver().session() as session:
                cursor = await session.run(
                    query,
                    date_from=f"{year}-01-01",
                    date_to=f"{year}-12-31",
                )
                return [dict(record["schedule"]) async for record in cursor]
        except (DriverError, Neo4jError, OSError, ValueError) as exc:
            raise StorageUnavailable("neo4j", "Neo4j schedule query failed") from exc

    async def get_group_students_and_schedules(
        self, group_id: UUID | str
    ) -> dict[str, Any] | None:
        """Traverse StudentGroup -> Student and StudentGroup -> Schedule in Neo4j."""
        group_query = """
        MATCH (g:StudentGroup {id: $group_id})
        RETURN properties(g) AS group
        LIMIT 1
        """
        students_query = """
        MATCH (:StudentGroup {id: $group_id})-[:HAS_STUDENT]->(s:Student)
        RETURN properties(s) AS student
        ORDER BY s.last_name, s.first_name, s.id
        """
        schedules_query = """
        MATCH (:StudentGroup {id: $group_id})-[:HAS_SCHEDULE]->(sc:Schedule)
        RETURN properties(sc) AS schedule
        ORDER BY sc.scheduled_date, sc.start_time, sc.id
        """
        try:
            async with self.driver().session() as session:
                group_cursor = await session.run(group_query, group_id=str(group_id))
                group_record = await group_cursor.single()
                if group_record is None:
                    return None
                students_cursor = await session.run(
                    students_query, group_id=str(group_id)
                )
                students = [dict(r["student"]) async for r in students_cursor]
                schedules_cursor = await session.run(
                    schedules_query, group_id=str(group_id)
                )
                schedules = [dict(r["schedule"]) async for r in schedules_cursor]
                return {
                    "group": dict(group_record["group"]),
                    "students": students,
                    "schedules": schedules,
                }
        except (DriverError, Neo4jError, OSError, ValueError) as exc:
            raise StorageUnavailable("neo4j", "Neo4j group traversal failed") from exc

    async def list_groups(self, limit: int = 100, offset: int = 0) -> dict[str, Any]:
        count_query = "MATCH (g:StudentGroup) RETURN count(g) AS total"
        items_query = """
        MATCH (g:StudentGroup)
        RETURN properties(g) AS group
        ORDER BY g.name, g.id
        SKIP $offset LIMIT $limit
        """
        try:
            async with self.driver().session() as session:
                count_record = await (await session.run(count_query)).single()
                total = int(count_record["total"]) if count_record else 0
                cursor = await session.run(items_query, offset=offset, limit=limit)
                items = [dict(record["group"]) async for record in cursor]
                return {"items": items, "limit": limit, "offset": offset, "total": total}
        except (DriverError, Neo4jError, OSError, ValueError) as exc:
            raise StorageUnavailable("neo4j", "Neo4j group list failed") from exc

    async def stats(self) -> dict[str, int]:
        labels = {
            "universities": "University",
            "institutes": "Institute",
            "departments": "Department",
            "specialties": "Specialty",
            "groups": "StudentGroup",
            "students": "Student",
            "schedules": "Schedule",
        }
        try:
            result: dict[str, int] = {}
            async with self.driver().session() as session:
                for key, label in labels.items():
                    rec = await (
                        await session.run(f"MATCH (n:{label}) RETURN count(n) AS total")
                    ).single()
                    result[key] = int(rec["total"]) if rec else 0
                rel_rec = await (
                    await session.run("MATCH ()-[r]->() RETURN count(r) AS total")
                ).single()
                result["relationships"] = int(rel_rec["total"]) if rel_rec else 0
            return result
        except (DriverError, Neo4jError, OSError, ValueError) as exc:
            raise StorageUnavailable("neo4j", "Neo4j stats failed") from exc

    async def close(self) -> None:
        if self._driver is not None:
            await self._driver.close()
            self._driver = None
            self._schema_ready = False
