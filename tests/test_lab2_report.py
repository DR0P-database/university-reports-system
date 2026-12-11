from __future__ import annotations

import importlib.util
import sys
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime, time
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

from fastapi.testclient import TestClient
from sqlalchemy.exc import OperationalError

from shared.stores import StorageUnavailable

ROOT = Path(__file__).resolve().parents[1]
SVC_DIR = ROOT / "services/room-report-service"


def _load_room_service():
    if str(SVC_DIR) not in sys.path:
        sys.path.insert(0, str(SVC_DIR))
    for name in list(sys.modules):
        if name == "app" or name.startswith("app."):
            del sys.modules[name]
    spec = importlib.util.spec_from_file_location("app.main", SVC_DIR / "app/main.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules["app.main"] = module
    spec.loader.exec_module(module)
    return module


class _FakeSession:
    def __init__(
        self,
        responses: list[list[Any]],
        get_map: dict[Any, Any],
        fail_pg: bool = False,
    ):
        self._responses = responses
        self._get_map = get_map
        self._fail_pg = fail_pg

    async def scalars(self, _stmt: Any) -> list[Any]:
        if self._fail_pg:
            raise OperationalError("SELECT 1", {}, Exception("PG down"))
        return self._responses.pop(0)

    async def scalar(self, _stmt: Any) -> Any:
        if self._fail_pg:
            raise OperationalError("SELECT 1", {}, Exception("PG down"))
        items = self._responses.pop(0)
        return items[0] if items else None

    async def get(self, _model: Any, pk: Any) -> Any:
        if self._fail_pg:
            raise OperationalError("SELECT 1", {}, Exception("PG down"))
        return self._get_map.get(pk)


def _session_factory(
    responses: list[list[Any]],
    get_map: dict[Any, Any],
    fail_pg: bool = False,
):
    shared = responses

    @asynccontextmanager
    async def _factory():
        yield _FakeSession(shared, get_map, fail_pg=fail_pg)

    return _factory


def test_lab2_classroom_capacity_primary_pg_and_neo4j() -> None:
    mod = _load_room_service()
    now = datetime(2026, 9, 1, 10, 0, tzinfo=UTC)
    course_id = uuid4()
    spec_id = uuid4()
    grp_id = uuid4()

    course = SimpleNamespace(
        id=course_id,
        specialty_id=spec_id,
        name="Архитектура БД",
        description="desc",
        semester=1,
        total_hours=72,
        lecture_hours=36,
        practice_hours=18,
        lab_hours=18,
        created_at=now,
        updated_at=now,
    )
    lec1 = SimpleNamespace(
        id=uuid4(),
        course_id=course_id,
        title="Лекция 1",
        annotation=None,
        tags=["специальная-дисциплина"],
        lecture_type="lecture",
        order_number=1,
        duration_minutes=90,
        requirements="Проектор, экран",
        created_at=now,
        updated_at=now,
    )
    lec2 = SimpleNamespace(
        id=uuid4(),
        course_id=course_id,
        title="Лекция 2",
        annotation=None,
        tags=[],
        lecture_type="lecture",
        order_number=2,
        duration_minutes=90,
        requirements=None,
        created_at=now,
        updated_at=now,
    )

    class FakeNeo4j:
        async def find_groups_and_active_students_for_specialty(
            self, specialty_id: Any, enrollment_year: int
        ) -> tuple[list[dict[str, Any]], int]:
            assert specialty_id == spec_id
            assert enrollment_year == 2026
            return (
                [{"id": str(grp_id), "name": "SEED-U1-G01", "enrollment_year": 2026}],
                140,
            )

        async def close(self) -> None:
            pass

    with TestClient(mod.app) as client:
        mod.app.state.neo4j = FakeNeo4j()
        mod.app.state.session_factory = _session_factory(
            [[lec1, lec2]], {course_id: course}
        )

        res = client.get(
            "/api/v1/reports/classroom-capacity",
            params={
                "course_id": str(course_id),
                "semester": 1,
                "study_year": 1,
                "academic_year": 2026,
                "equipment_term": "ПРОЕКТОР",
            },
        )
        assert res.status_code == 200
        assert res.headers["X-Data-Sources"] == "postgresql,neo4j"
        assert "X-Fallback" not in res.headers
        body = res.json()
        assert body["enrollment_year"] == 2026
        assert body["listener_count"] == 140
        assert body["required_seats"] == 140
        assert len(body["items"]) == 1
        assert body["items"][0]["lecture"]["id"] == str(lec1.id)

        # Non-matching equipment_term -> items=[], required_seats=0, listener_count=140
        mod.app.state.session_factory = _session_factory(
            [[lec1, lec2]], {course_id: course}
        )
        no_match = client.get(
            "/api/v1/reports/classroom-capacity",
            params={
                "course_id": str(course_id),
                "semester": 1,
                "study_year": 1,
                "academic_year": 2026,
                "equipment_term": "микроскоп",
            },
        )
        assert no_match.status_code == 200
        assert no_match.json()["items"] == []
        assert no_match.json()["required_seats"] == 0
        assert no_match.json()["listener_count"] == 140

        # Contradictory semester & study_year -> 422
        bad = client.get(
            "/api/v1/reports/classroom-capacity",
            params={
                "course_id": str(course_id),
                "semester": 1,
                "study_year": 2,
                "academic_year": 2026,
            },
        )
        assert bad.status_code == 422

        # Unknown course -> 404
        missing = client.get(
            "/api/v1/reports/classroom-capacity",
            params={
                "course_id": str(uuid4()),
                "semester": 1,
                "study_year": 1,
                "academic_year": 2026,
            },
        )
        assert missing.status_code == 404


def test_lab2_fallbacks_to_postgresql_when_neo4j_down() -> None:
    mod = _load_room_service()
    now = datetime(2026, 9, 1, 10, 0, tzinfo=UTC)
    course_id = uuid4()
    spec_id = uuid4()
    dept_id = uuid4()
    grp_id = uuid4()
    lec_id = uuid4()

    course = SimpleNamespace(
        id=course_id,
        specialty_id=spec_id,
        name="Архитектура БД",
        description="desc",
        semester=1,
        total_hours=72,
        lecture_hours=36,
        practice_hours=18,
        lab_hours=18,
        created_at=now,
        updated_at=now,
    )
    lec = SimpleNamespace(
        id=lec_id,
        course_id=course_id,
        title="Лекция 1",
        annotation=None,
        tags=[],
        lecture_type="lecture",
        order_number=1,
        duration_minutes=90,
        requirements="Проектор",
        created_at=now,
        updated_at=now,
    )
    group_row = SimpleNamespace(
        id=grp_id,
        specialty_id=spec_id,
        department_id=dept_id,
        name="SEED-U1-G01",
        enrollment_year=2026,
        curator="Curator",
        created_at=now,
        updated_at=now,
    )
    sched_row = SimpleNamespace(
        id=uuid4(),
        lecture_id=lec_id,
        group_id=grp_id,
        scheduled_date=date(2026, 9, 7),
        week_start_date=date(2026, 9, 7),
        start_time=time(9, 0),
        end_time=time(10, 30),
        classroom="101",
        teacher_name="Teacher",
        status="completed",
        created_at=now,
        updated_at=now,
    )

    class BrokenNeo4j:
        async def find_groups_and_active_students_for_specialty(
            self, specialty_id: Any, enrollment_year: int
        ) -> tuple[list[dict[str, Any]], int]:
            raise StorageUnavailable("neo4j", "Neo4j down")

        async def find_non_cancelled_schedules_in_year(
            self, year: int
        ) -> list[dict[str, Any]]:
            raise StorageUnavailable("neo4j", "Neo4j down")

        async def close(self) -> None:
            pass

    with TestClient(mod.app) as client:
        mod.app.state.neo4j = BrokenNeo4j()
        # 1. classroom-capacity fallback
        mod.app.state.session_factory = _session_factory(
            [[lec], [group_row], [95]],
            {course_id: course},
        )
        res = client.get(
            "/api/v1/reports/classroom-capacity",
            params={
                "course_id": str(course_id),
                "semester": 1,
                "study_year": 1,
                "academic_year": 2026,
            },
        )
        assert res.status_code == 200
        assert res.headers["X-Fallback"] == "neo4j->postgresql"
        assert res.headers["X-Data-Sources"] == "postgresql"
        assert res.json()["listener_count"] == 95
        assert res.json()["required_seats"] == 95

        # 2. courses fallback
        mod.app.state.session_factory = _session_factory(
            [[sched_row], [lec], [course]],
            {},
        )
        courses_res = client.get("/api/v1/reports/courses", params={"year": 2026})
        assert courses_res.status_code == 200
        assert courses_res.headers["X-Fallback"] == "neo4j->postgresql"
        assert courses_res.json()["items"][0]["scheduled_lesson_count"] == 1

        # 3. PostgreSQL down -> 503
        mod.app.state.session_factory = _session_factory([], {}, fail_pg=True)
        err = client.get("/api/v1/reports/courses", params={"year": 2026})
        assert err.status_code == 503
