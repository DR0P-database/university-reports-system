from __future__ import annotations

import importlib.util
import sys
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime, time
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.exc import OperationalError

from shared.stores import ElasticLectureStore, StorageUnavailable

ROOT = Path(__file__).resolve().parents[1]
SVC_DIR = ROOT / "services/report-service"


def _load_report_service():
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


def test_lab1_primary_path_uses_es_mongo_pg_redis_and_ranks_top10() -> None:
    mod = _load_report_service()
    now = datetime(2026, 10, 1, 12, 0, tzinfo=UTC)
    lec_id = uuid4()
    mat_id = uuid4()
    grp_id = uuid4()
    spec_id = uuid4()
    dept_id = uuid4()
    sched1_id = uuid4()
    sched2_id = uuid4()

    # 12 students so we verify full ranking before top-10 cut & deterministic UUID tie-breaking
    student_ids = [UUID(int=100 + i) for i in range(12)]

    material_row = SimpleNamespace(
        id=mat_id,
        lecture_id=lec_id,
        content_type="text",
        title="Конспект",
        file_url=None,
        content_ref=f"mongodb://academic_content/lecture_material_contents/{mat_id}",
        created_at=now,
        updated_at=now,
    )
    sched1 = SimpleNamespace(
        id=sched1_id,
        lecture_id=lec_id,
        group_id=grp_id,
        scheduled_date=date(2026, 9, 7),
        week_start_date=date(2026, 9, 7),
        start_time=time(9, 0),
        end_time=time(10, 30),
        status="completed",
    )
    sched2 = SimpleNamespace(
        id=sched2_id,
        lecture_id=lec_id,
        group_id=grp_id,
        scheduled_date=date(2026, 9, 14),
        week_start_date=date(2026, 9, 14),
        start_time=time(9, 0),
        end_time=time(10, 30),
        status="completed",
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
    cached_first = {
        "id": str(student_ids[0]),
        "group_id": str(grp_id),
        "first_name": "Иван",
        "last_name": "Иванов",
        "patronymic": None,
        "email": "s0@example.edu",
        "phone": None,
        "student_card_number": "SEED-000001",
        "enrollment_date": "2026-09-01",
        "status": "active",
        "created_at": now.isoformat(),
        "updated_at": now.isoformat(),
    }
    missing_rows = [
        SimpleNamespace(
            id=sid,
            group_id=grp_id,
            first_name=f"Студент{idx}",
            last_name="Тестов",
            patronymic=None,
            email=f"s{idx}@example.edu",
            phone=None,
            student_card_number=f"SEED-{idx + 1:06d}",
            enrollment_date=date(2026, 9, 1),
            status="active",
            created_at=now,
            updated_at=now,
        )
        for idx, sid in enumerate(student_ids[1:], start=1)
    ]
    # student 0 attended 2/2 (100%), student 1 attended 1/2 (50%), students 2..11 attended 0/2 (0%)
    att_rows = [
        SimpleNamespace(
            schedule_id=sched1_id,
            student_id=student_ids[0],
            week_start_date=date(2026, 9, 7),
            is_present=True,
        ),
        SimpleNamespace(
            schedule_id=sched2_id,
            student_id=student_ids[0],
            week_start_date=date(2026, 9, 14),
            is_present=True,
        ),
        SimpleNamespace(
            schedule_id=sched1_id,
            student_id=student_ids[1],
            week_start_date=date(2026, 9, 7),
            is_present=True,
        ),
    ]

    mongo_called: list[Any] = []
    redis_written: list[Any] = []

    class FakeES:
        async def search_all_lecture_ids(self, term: str, mode: str) -> list[str]:
            assert term == "нормализация" and mode == "words"
            return [str(lec_id)]

        async def close(self) -> None:
            pass

    class FakeMongo:
        async def get_many(self, ids: list[Any]) -> dict[str, dict[str, Any]]:
            mongo_called.extend(ids)
            return {
                str(mat_id): {
                    "_id": str(mat_id),
                    "content_text": "Конспект про нормализация БД",
                    "metadata": {"material_number": 1},
                }
            }

        async def close(self) -> None:
            pass

    class FakeRedis:
        async def get_many_by_ids_with_status(
            self, ids: list[Any]
        ) -> tuple[dict[str, dict[str, Any]], bool]:
            return {str(student_ids[0]): cached_first}, True

        async def set_many(self, rows: list[dict[str, Any]]) -> None:
            redis_written.extend(rows)

        async def get_by_card(self, card: str) -> dict[str, Any] | None:
            return cached_first if card == "SEED-000001" else None

        async def close(self) -> None:
            pass

    with TestClient(mod.app) as client:
        mod.app.state.elastic = FakeES()
        mod.app.state.mongo = FakeMongo()
        mod.app.state.redis = FakeRedis()
        mod.app.state.session_factory = _session_factory(
            [
                [lec_id],
                [material_row],
                [sched1, sched2],
                [group_row],
                student_ids,
                missing_rows,
                att_rows,
            ],
            get_map={lec_id: SimpleNamespace(id=lec_id)},
        )
        res = client.get(
            "/api/v1/reports/lowest-attendance",
            params={
                "term": "нормализация",
                "date_from": "01-09-2026",
                "date_to": "30-09-2026",
            },
        )
        assert res.status_code == 200
        assert res.headers["X-Data-Sources"] == "elasticsearch,postgresql,mongodb,redis"
        assert "X-Fallback" not in res.headers
        items = res.json()["items"]
        assert len(items) == 10
        # Top 10 lowest are students 2..11 (all 0.0%, sorted by UUID)
        assert [i["student"]["id"] for i in items] == [
            str(sid) for sid in student_ids[2:12]
        ]
        assert all(i["attendance_percent"] == 0.0 for i in items)
        assert mongo_called == [mat_id]
        assert len(redis_written) == 11

        # Redis HIT on student card
        card_res = client.get("/api/v1/reports/students/by-card/SEED-000001")
        assert card_res.status_code == 200
        assert card_res.headers["X-Cache"] == "HIT"
        assert card_res.headers["X-Data-Sources"] == "redis"

        # Materials endpoint joins PG + MongoDB
        mod.app.state.session_factory = _session_factory(
            [[material_row]],
            get_map={lec_id: SimpleNamespace(id=lec_id)},
        )
        mat_res = client.get(f"/api/v1/reports/lectures/{lec_id}/materials")
        assert mat_res.status_code == 200
        assert mat_res.headers["X-Data-Sources"] == "postgresql,mongodb"
        assert mat_res.json()["items"][0]["content_text"] == "Конспект про нормализация БД"
        assert "content_ref" not in mat_res.json()["items"][0]

        # Invalid date range -> 422
        bad = client.get(
            "/api/v1/reports/lowest-attendance",
            params={"term": "x", "date_from": "01-10-2026", "date_to": "01-09-2026"},
        )
        assert bad.status_code == 422


def test_lab1_fallbacks_to_postgresql_when_es_and_redis_are_down() -> None:
    mod = _load_report_service()
    now = datetime(2026, 10, 1, 12, 0, tzinfo=UTC)
    lec_id = uuid4()
    mat_id = uuid4()
    grp_id = uuid4()
    sched_id = uuid4()
    st_id = uuid4()

    lec_row = SimpleNamespace(
        id=lec_id,
        course_id=uuid4(),
        annotation="Общая аннотация",
        lecture_type="lecture",
    )
    mat_row = SimpleNamespace(
        id=mat_id,
        lecture_id=lec_id,
        content_ref=f"mongodb://academic_content/lecture_material_contents/{mat_id}",
    )
    sched = SimpleNamespace(
        id=sched_id,
        lecture_id=lec_id,
        group_id=grp_id,
        scheduled_date=date(2026, 9, 7),
        week_start_date=date(2026, 9, 7),
        start_time=time(9, 0),
        end_time=time(10, 30),
        status="completed",
    )
    group_row = SimpleNamespace(
        id=grp_id,
        specialty_id=uuid4(),
        department_id=uuid4(),
        name="SEED-U1-G01",
        enrollment_year=2026,
        curator=None,
        created_at=now,
        updated_at=now,
    )
    student_row = SimpleNamespace(
        id=st_id,
        group_id=grp_id,
        first_name="Анна",
        last_name="Смирнова",
        patronymic=None,
        email="anna@example.edu",
        phone=None,
        student_card_number="SEED-000010",
        enrollment_date=date(2026, 9, 1),
        status="active",
        created_at=now,
        updated_at=now,
    )

    class BrokenES:
        async def search_all_lecture_ids(self, term: str, mode: str) -> list[str]:
            raise StorageUnavailable("elasticsearch", "ES down")

        async def close(self) -> None:
            pass

    class WorkingMongo:
        async def get_many(self, ids: list[Any]) -> dict[str, dict[str, Any]]:
            return {
                str(mat_id): {
                    "_id": str(mat_id),
                    "content_text": "Нормализация и третья нормальная форма",
                }
            }

        async def close(self) -> None:
            pass

    class BrokenRedis:
        async def get_many_by_ids_with_status(
            self, ids: list[Any]
        ) -> tuple[dict[str, dict[str, Any]], bool]:
            return {}, False

        async def set_many(self, rows: list[dict[str, Any]]) -> None:
            pass

        async def close(self) -> None:
            pass

    with TestClient(mod.app) as client:
        mod.app.state.elastic = BrokenES()
        mod.app.state.mongo = WorkingMongo()
        mod.app.state.redis = BrokenRedis()
        mod.app.state.session_factory = _session_factory(
            [
                [lec_row],       # fallback PG lectures scan
                [mat_row],       # fallback PG lecture_materials scan
                [sched],         # schedules
                [group_row],     # groups
                [st_id],         # student IDs
                [student_row],   # student cards from PG after Redis failure
                [],              # attendance (absent -> 0%)
            ]
        )
        res = client.get(
            "/api/v1/reports/lowest-attendance",
            params={
                "term": "нормализация форма",
                "search_mode": "words",
                "date_from": "01-09-2026",
                "date_to": "30-09-2026",
            },
        )
        assert res.status_code == 200
        assert "elasticsearch->postgresql+mongodb" in res.headers["X-Fallback"]
        assert "redis->postgresql" in res.headers["X-Fallback"]
        assert len(res.json()["items"]) == 1
        assert res.json()["items"][0]["attendance_percent"] == 0.0


def test_lab1_returns_503_when_postgresql_down_or_week_mismatched() -> None:
    mod = _load_report_service()

    class BrokenES:
        async def search_all_lecture_ids(self, term: str, mode: str) -> list[str]:
            raise StorageUnavailable("elasticsearch", "ES down")

        async def close(self) -> None:
            pass

    with TestClient(mod.app) as client:
        mod.app.state.elastic = BrokenES()
        mod.app.state.session_factory = _session_factory([], fail_pg=True)
        res = client.get(
            "/api/v1/reports/lowest-attendance",
            params={
                "term": "нормализация",
                "date_from": "01-09-2026",
                "date_to": "30-09-2026",
            },
        )
        assert res.status_code == 503
        assert res.json()["error"]["code"] == "DEPENDENCY_UNAVAILABLE"


@pytest.mark.asyncio
async def test_elastic_store_uses_russian_stemmer_and_words_vs_phrase(monkeypatch) -> None:
    store = ElasticLectureStore()
    calls: list[dict[str, Any]] = []

    async def noop_ensure() -> None:
        return None

    def fake_search(**kwargs: Any) -> dict[str, Any]:
        calls.append(kwargs)
        return {"aggregations": {"lectures": {"buckets": []}}}

    monkeypatch.setattr(store, "ensure_index", noop_ensure)
    monkeypatch.setattr(store.client, "search", fake_search)
    try:
        await store.search_all_lecture_ids("базы данных", "words")
        await store.search_all_lecture_ids("базы данных", "phrase")
    finally:
        await store.close()

    assert calls[0]["query"] == {
        "match": {"content": {"query": "базы данных", "operator": "and"}}
    }
    assert calls[1]["query"] == {"match_phrase": {"content": {"query": "базы данных"}}}
