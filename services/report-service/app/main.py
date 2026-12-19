from __future__ import annotations

from collections import defaultdict
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import timedelta
from typing import Any, Literal
from uuid import UUID

from fastapi import FastAPI, HTTPException, Query, Request, Response
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from .queries import elastic as elastic_q
from .queries import mongo as mongo_q
from .queries import neo4j as neo4j_q
from .queries import postgres as pg_q
from .queries import redis as redis_q
from shared.db import check_postgres_health, create_engine_and_sessionmaker
from shared.http_common import (
    DMYDate,
    DMYDateOut,
    dependency_error,
    install_common_handlers,
    parse_date_flex,
    serialize_lecture,
    serialize_material,
)
from shared.models import Student
from shared.observability import FlowTracker
from shared.stores import (
    ElasticLectureStore,
    MongoMaterialStore,
    Neo4jGraphStore,
    RedisStudentCache,
    StorageUnavailable,
)

SERVICE_NAME = "report-service"


# --- Pydantic-схемы ответов ---
class ReportItem(BaseModel):
    student: dict[str, Any]
    group: dict[str, Any]
    planned_lessons: int
    attended_lessons: int
    missed_lessons: int
    attendance_percent: float


class AttendanceReport(BaseModel):
    term: str
    search_mode: Literal["phrase", "words"]
    date_from: DMYDateOut
    date_to: DMYDateOut
    matched_lecture_ids: list[UUID]
    items: list[ReportItem]


class LectureMaterialsResponse(BaseModel):
    lecture: dict[str, Any]
    items: list[dict[str, Any]]


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Инициализация подключений к 5 хранилищам при старте сервиса."""
    engine, session_factory = create_engine_and_sessionmaker()
    app.state.engine = engine
    app.state.session_factory = session_factory
    app.state.elastic = ElasticLectureStore()
    app.state.neo4j = Neo4jGraphStore()
    app.state.mongo = MongoMaterialStore()
    app.state.redis = RedisStudentCache()
    try:
        yield
    finally:
        await app.state.redis.close()
        await app.state.mongo.close()
        if app.state.neo4j is not None:
            await app.state.neo4j.close()
        await app.state.elastic.close()
        await engine.dispose()


app = FastAPI(
    title="Laboratory 1 Attendance Report (Database-Direct)",
    version="1.0.0",
    openapi_tags=[{"name": "Лабораторная 1", "description": "Посещаемость лекций (Elasticsearch, Neo4j, PostgreSQL, Redis, MongoDB)."}],
    lifespan=lifespan,
)
install_common_handlers(app, service_name=SERVICE_NAME)


@app.get(
    "/api/v1/reports/lowest-attendance",
    response_model=AttendanceReport,
    tags=["Лабораторная 1"],
    summary="10 студентов с минимальной посещаемостью лекций по заданному тексту",
)
async def lowest_attendance(
    request: Request,
    response: Response,
    term: str = Query(..., min_length=1, max_length=500, description="Ключевая фраза или слова"),
    date_from: DMYDate = ...,  # type: ignore[assignment]
    date_to: DMYDate = ...,  # type: ignore[assignment]
    search_mode: Literal["phrase", "words"] = Query("words"),
    course_id: UUID | None = None,
    department_id: UUID | None = None,
    specialty_id: UUID | None = None,
    limit: int = Query(10, ge=1, le=100),
) -> AttendanceReport:
    cleaned = term.strip()
    if not cleaned:
        raise HTTPException(422, "term must not be blank")
    if date_from > date_to:
        raise HTTPException(422, "date_from must be <= date_to")

    sources: list[str] = []
    fallbacks: list[str] = []
    flow = FlowTracker(endpoint="lowest-attendance", service_name=SERVICE_NAME)

    # 1. Elasticsearch: полнотекстовый поиск лекций (fallback: PostgreSQL + MongoDB)
    try:
        raw_ids = await elastic_q.search_lecture_ids(request.app.state.elastic, cleaned, search_mode)
        matched_ids = sorted({UUID(str(i)) for i in raw_ids})
        sources.append("elasticsearch")
        if matched_ids and course_id is not None:
            matched_ids = await pg_q.filter_lectures_by_course(
                request.app.state.session_factory, matched_ids, course_id
            )
            sources.append("postgresql")
    except StorageUnavailable:
        matched_ids, mongo_ok = await pg_q.fallback_search_lectures(
            request.app.state.session_factory, request.app.state.mongo, cleaned, search_mode, course_id
        )
        sources.append("postgresql")
        if mongo_ok:
            sources.append("mongodb")
        fallbacks.append("elasticsearch->postgresql+mongodb" if mongo_ok else "elasticsearch->postgresql")

    if not matched_ids:
        _set_headers(response, sources, fallbacks)
        return AttendanceReport(
            term=cleaned, search_mode=search_mode, date_from=date_from, date_to=date_to, matched_lecture_ids=[], items=[]
        )

    # 2. Neo4j: расписание, группы и student_id одним Cypher-запросом (fallback: PostgreSQL)
    neo4j_store = getattr(request.app.state, "neo4j", None)
    schedules: list[dict[str, Any]] = []
    groups: dict[str, dict[str, Any]] = {}
    student_ids: list[UUID] = []
    if neo4j_store is not None:
        try:
            schedules, groups, student_ids = await neo4j_q.find_completed_schedules_groups_and_students(
                neo4j_store, matched_ids, date_from, date_to, department_id, specialty_id
            )
            sources.append("neo4j")
        except StorageUnavailable:
            neo4j_store = None
            fallbacks.append("neo4j->postgresql")

    if neo4j_store is None:
        schedules = await pg_q.get_completed_schedules(
            request.app.state.session_factory, matched_ids, date_from, date_to
        )
        g_ids = sorted({UUID(str(sc["group_id"])) for sc in schedules})
        groups = await pg_q.get_groups_filtered(
            request.app.state.session_factory, g_ids, department_id, specialty_id
        )
        schedules = [sc for sc in schedules if str(sc["group_id"]) in groups]
        student_ids = await _get_group_student_ids_pg(
            request.app.state.session_factory, [UUID(gid) for gid in groups]
        )
        sources.append("postgresql")

    if not schedules:
        _set_headers(response, sources, fallbacks)
        return AttendanceReport(
            term=cleaned, search_mode=search_mode, date_from=date_from, date_to=date_to, matched_lecture_ids=matched_ids, items=[]
        )

    # 3. Redis (cache-aside): карточки студентов с дозагрузкой промахов из PostgreSQL
    student_cards, redis_ok = await redis_q.load_students_cache_aside(
        request.app.state.redis, request.app.state.session_factory, student_ids
    )
    sources.append("redis") if redis_ok else fallbacks.append("redis->postgresql")

    # 5. PostgreSQL: партиционированная посещаемость за недели занятий
    sched_ids = [UUID(str(sc["id"])) for sc in schedules]
    weeks = sorted(
        {parse_date_flex(sc["scheduled_date"]) - timedelta(days=parse_date_flex(sc["scheduled_date"]).weekday()) for sc in schedules}
    )
    att_rows = await pg_q.get_attendance_for_schedules(request.app.state.session_factory, sched_ids, weeks)
    present_set = {(str(a.student_id), str(a.schedule_id)) for a in att_rows if a.is_present}

    # 6. Расчёт процента посещаемости и сортировка топ-10 с минимальной посещаемостью
    scheds_by_group: dict[str, list[str]] = defaultdict(list)
    for sc in schedules:
        scheds_by_group[str(sc["group_id"])].append(str(sc["id"]))

    items: list[ReportItem] = []
    for sid in student_ids:
        card = student_cards.get(str(sid))
        if not card:
            continue
        gid = str(card["group_id"])
        g_scheds = scheds_by_group.get(gid, [])
        if not g_scheds:
            continue
        planned = len(g_scheds)
        attended = sum(1 for sc_id in g_scheds if (str(sid), sc_id) in present_set)
        items.append(
            ReportItem(
                student=card,
                group=groups[gid],
                planned_lessons=planned,
                attended_lessons=attended,
                missed_lessons=planned - attended,
                attendance_percent=round(100.0 * attended / planned, 2),
            )
        )

    items.sort(key=lambda it: (it.attendance_percent, str(it.student["id"])))
    items = items[:limit]
    _set_headers(response, sources, fallbacks)
    flow.finish(sources_used=sources, fallbacks=fallbacks, rows_out=len(items))
    return AttendanceReport(
        term=cleaned, search_mode=search_mode, date_from=date_from, date_to=date_to, matched_lecture_ids=matched_ids, items=items
    )


@app.get("/api/v1/reports/lectures/{lecture_id}/materials", tags=["Лабораторная 1"], summary="Материалы лекции (PostgreSQL + MongoDB)")
async def lecture_materials(request: Request, response: Response, lecture_id: UUID) -> dict[str, Any]:
    lecture, materials = await pg_q.get_lecture_and_materials(request.app.state.session_factory, lecture_id)
    if lecture is None:
        raise HTTPException(404, "Lecture not found")
    mongo_docs: dict[str, dict[str, Any]] = {}
    mongo_ok = True
    if materials:
        try:
            mongo_docs = await mongo_q.get_material_contents(request.app.state.mongo, [m.id for m in materials])
        except StorageUnavailable:
            mongo_ok = False
            response.headers["X-Fallback"] = "mongodb->postgresql"
    response.headers["X-Data-Sources"] = "postgresql,mongodb" if mongo_ok else "postgresql"
    items = [
        {k: v for k, v in serialize_material(m, mongo_docs.get(str(m.id))).items() if k != "content_ref"}
        for m in materials
    ]
    return {"lecture_id": str(lecture.id), "items": items}


@app.get("/api/v1/reports/students/by-card/{student_card_number}", tags=["Лабораторная 1"], summary="Карточка студента по номеру зачётки (Redis + PostgreSQL)")
async def student_by_card(request: Request, response: Response, student_card_number: str) -> dict[str, Any]:
    card, hit = await redis_q.get_student_by_card(request.app.state.redis, request.app.state.session_factory, student_card_number)
    if card is None:
        raise HTTPException(404, "Student not found")
    response.headers["X-Data-Sources"] = "redis" if hit else "postgresql"
    response.headers["X-Cache"] = "HIT" if hit else "MISS"
    return card


@app.get("/api/v1/reports/universities/hierarchy", tags=["Лабораторная 1"], summary="Иерархия университетов (MongoDB)")
async def universities_hierarchy(request: Request, response: Response) -> dict[str, Any]:
    items = await mongo_q.list_university_hierarchies(request.app.state.mongo)
    response.headers["X-Data-Sources"] = "mongodb"
    return {"items": items, "total": len(items)}


@app.get("/health", tags=["system"])
async def health(request: Request) -> dict[str, Any]:
    try:
        await check_postgres_health(request.app.state.session_factory)
    except SQLAlchemyError as exc:
        raise dependency_error("postgresql", "PostgreSQL is unavailable") from exc
    return {"status": "ok", "postgresql": "ok"}


# --- Короткие вспомогательные функции ---
def _set_headers(response: Response, sources: list[str], fallbacks: list[str]) -> None:
    response.headers["X-Data-Sources"] = ",".join(dict.fromkeys(sources))
    if fallbacks:
        response.headers["X-Fallback"] = ",".join(dict.fromkeys(fallbacks))


async def _get_group_student_ids_pg(session_factory: Any, group_ids: list[UUID]) -> list[UUID]:
    if not group_ids:
        return []
    try:
        async with session_factory() as session:
            return list(await session.scalars(select(Student.id).where(Student.group_id.in_(group_ids))))
    except SQLAlchemyError as exc:
        raise dependency_error("postgresql", "PostgreSQL students query failed") from exc
