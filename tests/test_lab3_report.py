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
SVC_DIR = ROOT / "services/group-hours-report-service"


def _load_group_hours_service():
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
        get_map: dict[Any, Any] | None = None,
        fail_pg: bool = False,
    ):
        self._responses = responses
        self._get_map = get_map or {}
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
    get_map: dict[Any, Any] | None = None,
    fail_pg: bool = False,
):
    shared = responses

    @asynccontextmanager
    async def _factory():
        yield _FakeSession(shared, get_map, fail_pg=fail_pg)

    return _factory


def test_lab3_primary_neo4j_redis_pg_and_as_of_date_cutoffs(monkeypatch) -> None:
    mod = _load_group_hours_service()
    now = datetime(2026, 9, 1, 10, 0, tzinfo=UTC)
    grp_id = uuid4()
    spec_id = uuid4()
    course_id = uuid4()
    empty_course_id = uuid4()
    lec_special_id = uuid4()
    lec_general_id = uuid4()
    st_id = uuid4()
    sc1_id = uuid4()
    sc2_id = uuid4()

    group_dict = {
        "id": str(grp_id),
        "specialty_id": str(spec_id),
        "department_id": str(uuid4()),
        "name": "SEED-U1-G01",
        "enrollment_year": 2026,
        "curator": "Curator",
        "created_at": now.isoformat(),
        "updated_at": now.isoformat(),
    }
    student_dict = {
        "id": str(st_id),
        "group_id": str(grp_id),
        "first_name": "Александр",
        "last_name": "Иванов",
        "patronymic": None,
        "email": "seed.student.0001@example.edu",
        "phone": None,
        "student_card_number": "SEED-000001",
        "enrollment_date": "2026-09-01",
        "status": "active",
        "created_at": now.isoformat(),
        "updated_at": now.isoformat(),
    }
    schedules = [
        {
            "id": str(sc1_id),
            "lecture_id": str(lec_special_id),
            "group_id": str(grp_id),
            "scheduled_date": "2026-09-07",
            "week_start_date": "2026-09-07",
            "start_time": "09:00:00",
            "end_time": "10:30:00",
            "status": "completed",
        },
        {
            "id": str(sc2_id),
            "lecture_id": str(lec_special_id),
            "group_id": str(grp_id),
            "scheduled_date": "2026-09-14",
            "week_start_date": "2026-09-14",
            "start_time": "09:00:00",
            "end_time": "10:30:00",
            "status": "completed",
        },
        {
            "id": str(uuid4()),
            "lecture_id": str(lec_special_id),
            "group_id": str(grp_id),
            "scheduled_date": "2026-09-08",
            "week_start_date": "2026-09-07",
            "start_time": "09:00:00",
            "end_time": "10:30:00",
            "status": "cancelled",
        },
        {
            "id": str(uuid4()),
            "lecture_id": str(lec_general_id),
            "group_id": str(grp_id),
            "scheduled_date": "2026-09-09",
            "week_start_date": "2026-09-07",
            "start_time": "11:00:00",
            "end_time": "12:30:00",
            "status": "completed",
        },
    ]

    course_row = SimpleNamespace(
        id=course_id,
        specialty_id=spec_id,
        name="[SEED] Курс 1",
        description="desc",
        semester=1,
        total_hours=72,
        lecture_hours=36,
        practice_hours=18,
        lab_hours=18,
        created_at=now,
        updated_at=now,
    )
    empty_course = SimpleNamespace(
        id=empty_course_id,
        specialty_id=spec_id,
        name="[SEED] Курс 2",
        description="desc",
        semester=2,
        total_hours=72,
        lecture_hours=36,
        practice_hours=18,
        lab_hours=18,
        created_at=now,
        updated_at=now,
    )
    lec_special = SimpleNamespace(
        id=lec_special_id,
        course_id=course_id,
        lecture_type="lecture",
        tags=["специальная-дисциплина"],
    )
    lec_general = SimpleNamespace(
        id=lec_general_id,
        course_id=course_id,
        lecture_type="lecture",
        tags=["общая-дисциплина"],
    )
    att_row = SimpleNamespace(
        schedule_id=sc1_id,
        student_id=st_id,
        week_start_date=date(2026, 9, 7),
        is_present=True,
    )

    class FakeNeo4j:
        async def get_group_students_and_schedules(
            self, gid: Any
        ) -> dict[str, Any] | None:
            if gid != grp_id:
                return None
            return {
                "group": group_dict,
                "students": [student_dict],
                "schedules": schedules,
            }

        async def close(self) -> None:
            pass

    class FakeRedis:
        async def get_many_by_ids_with_status(
            self, ids: list[Any]
        ) -> tuple[dict[str, dict[str, Any]], bool]:
            return {str(st_id): student_dict}, True

        async def set_many(self, rows: list[dict[str, Any]]) -> None:
            pass

        async def close(self) -> None:
            pass

    with TestClient(mod.app) as client:
        mod.app.state.neo4j = FakeNeo4j()
        mod.app.state.redis = FakeRedis()
        mod.app.state.session_factory = _session_factory(
            [
                [course_row, empty_course],
                [lec_special, lec_general],
                [att_row],
            ]
        )
        res = client.get(
            "/api/v1/reports/group-lecture-hours",
            params={
                "group_id": str(grp_id),
                "discipline_tag": "специальная-дисциплина",
                "as_of_date": "07-09-2026",
            },
        )
        assert res.status_code == 200
        assert res.headers["X-Data-Sources"] == "neo4j,redis,postgresql"
        assert "X-Fallback" not in res.headers
        items = res.json()["items"]
        assert len(items) == 2
        assert (
            items[0]["planned_hours"],
            items[0]["planned_hours_to_date"],
            items[0]["attended_hours"],
        ) == (4, 2, 2)
        assert (
            items[1]["planned_hours"],
            items[1]["planned_hours_to_date"],
            items[1]["attended_hours"],
        ) == (0, 0, 0)

        # Morning before 10:30 lesson end on 2026-09-07 -> planned_to_date=2, attended=0
        class Morning(datetime):
            @classmethod
            def now(cls, tz=None):
                return cls(2026, 9, 7, 10, 0, tzinfo=tz)

        with monkeypatch.context() as patch:
            patch.setattr(mod, "datetime", Morning)
            mod.app.state.session_factory = _session_factory(
                [[course_row], [lec_special, lec_general]]
            )
            morning = client.get(
                "/api/v1/reports/group-lecture-hours",
                params={
                    "group_id": str(grp_id),
                    "discipline_tag": "специальная-дисциплина",
                },
            )
            assert morning.status_code == 200
            assert morning.json()["items"][0]["planned_hours_to_date"] == 2
            assert morning.json()["items"][0]["attended_hours"] == 0

        # Unknown group -> 404
        missing = client.get(
            "/api/v1/reports/group-lecture-hours",
            params={
                "group_id": str(uuid4()),
                "discipline_tag": "специальная-дисциплина",
            },
        )
        assert missing.status_code == 404

        # Blank tag -> 422
        blank = client.get(
            "/api/v1/reports/group-lecture-hours",
            params={"group_id": str(grp_id), "discipline_tag": "   "},
        )
        assert blank.status_code == 422


def test_lab3_fallbacks_to_postgresql_when_neo4j_down() -> None:
    mod = _load_group_hours_service()
    now = datetime(2026, 9, 1, 10, 0, tzinfo=UTC)
    grp_id = uuid4()
    spec_id = uuid4()
    course_id = uuid4()
    lec_id = uuid4()
    st_id = uuid4()
    sc_id = uuid4()

    group_row = SimpleNamespace(
        id=grp_id,
        specialty_id=spec_id,
        department_id=uuid4(),
        name="SEED-U1-G01",
        enrollment_year=2026,
        curator="Curator",
        created_at=now,
        updated_at=now,
    )
    student_row = SimpleNamespace(
        id=st_id,
        group_id=grp_id,
        first_name="Александр",
        last_name="Иванов",
        patronymic=None,
        email="s@example.edu",
        phone=None,
        student_card_number="SEED-000001",
        enrollment_date=date(2026, 9, 1),
        status="active",
        created_at=now,
        updated_at=now,
    )
    sched_row = SimpleNamespace(
        id=sc_id,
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
    course_row = SimpleNamespace(
        id=course_id,
        specialty_id=spec_id,
        name="[SEED] Курс 1",
        description="desc",
        semester=1,
        total_hours=72,
        lecture_hours=36,
        practice_hours=18,
        lab_hours=18,
        created_at=now,
        updated_at=now,
    )
    lec_row = SimpleNamespace(
        id=lec_id,
        course_id=course_id,
        lecture_type="lecture",
        tags=["специальная-дисциплина"],
    )
    att_row = SimpleNamespace(
        schedule_id=sc_id,
        student_id=st_id,
        week_start_date=date(2026, 9, 7),
        is_present=True,
    )

    class BrokenNeo4j:
        async def get_group_students_and_schedules(self, gid: Any) -> Any:
            raise StorageUnavailable("neo4j", "Neo4j down")

        async def list_groups(self, limit: int = 100, offset: int = 0) -> Any:
            raise StorageUnavailable("neo4j", "Neo4j down")

        async def close(self) -> None:
            pass

    class NoopRedis:
        async def set_many(self, rows: list[dict[str, Any]]) -> None:
            pass

        async def close(self) -> None:
            pass

    with TestClient(mod.app) as client:
        mod.app.state.neo4j = BrokenNeo4j()
        mod.app.state.redis = NoopRedis()
        mod.app.state.session_factory = _session_factory(
            [
                [student_row],  # fallback PG students
                [sched_row],    # fallback PG schedule
                [course_row],   # PG courses
                [lec_row],      # PG lectures
                [att_row],      # PG attendance
            ],
            get_map={grp_id: group_row},
        )
        res = client.get(
            "/api/v1/reports/group-lecture-hours",
            params={
                "group_id": str(grp_id),
                "discipline_tag": "специальная-дисциплина",
                "as_of_date": "07-09-2026",
            },
        )
        assert res.status_code == 200
        assert res.headers["X-Fallback"] == "neo4j->postgresql"
        assert res.headers["X-Data-Sources"] == "postgresql"
        assert res.json()["items"][0]["attended_hours"] == 2

        # /groups fallback when Neo4j down
        mod.app.state.session_factory = _session_factory([[1], [group_row]])
        grp_res = client.get("/api/v1/reports/groups")
        assert grp_res.status_code == 200
        assert grp_res.headers["X-Fallback"] == "neo4j->postgresql"
        assert grp_res.json()["total"] == 1

        # PostgreSQL down -> 503
        mod.app.state.session_factory = _session_factory([], fail_pg=True)
        err = client.get("/api/v1/reports/groups")
        assert err.status_code == 503
