from __future__ import annotations

import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import date, datetime, time, timedelta
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo

from fastapi import FastAPI, HTTPException, Query, Request, Response
from sqlalchemy.exc import SQLAlchemyError

from .queries import neo4j as neo4j_q
from .queries import postgres as pg_q
from .queries import redis as redis_q
from .schemas import GroupHoursReport, GroupListResponse, HoursItem
from shared.db import check_postgres_health, create_engine_and_sessionmaker
from shared.http_common import (
    DMYDate,
    dependency_error,
    install_common_handlers,
    parse_date_flex,
    serialize_course,
)
from shared.observability import FlowTracker
from shared.stores import Neo4jGraphStore, RedisStudentCache, StorageUnavailable

SERVICE_NAME = "group-hours-report-service"


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    engine, session_factory = create_engine_and_sessionmaker()
    app.state.engine = engine
    app.state.session_factory = session_factory
    app.state.neo4j = Neo4jGraphStore()
    app.state.redis = RedisStudentCache()
    try:
        yield
    finally:
        await app.state.redis.close()
        await app.state.neo4j.close()
        await engine.dispose()


app = FastAPI(
    title="Laboratory 3 Group Hours Report (Database-Direct)",
    version="1.0.0",
    openapi_tags=[{"name": "Лабораторная 3", "description": "Часы студентов по спецкурсам (Neo4j + Redis + PostgreSQL)."}],
    lifespan=lifespan,
)
install_common_handlers(app, service_name=SERVICE_NAME)


@app.get(
    "/api/v1/reports/groups",
    response_model=GroupListResponse,
    tags=["Лабораторная 3"],
    summary="Список учебных групп",
)
async def list_groups(
    request: Request,
    response: Response,
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
) -> GroupListResponse:
    try:
        data = await neo4j_q.list_groups(request.app.state.neo4j, limit, offset)
        response.headers["X-Data-Sources"] = "neo4j"
    except StorageUnavailable:
        data = await pg_q.list_groups(request.app.state.session_factory, limit, offset)
        response.headers["X-Data-Sources"] = "postgresql"
        response.headers["X-Fallback"] = "neo4j->postgresql"
    return GroupListResponse(**data)


@app.get(
    "/api/v1/reports/group-lecture-hours",
    response_model=GroupHoursReport,
    tags=["Лабораторная 3"],
    summary="План и посещённые часы по студентам группы и спецкурсам",
)
async def group_hours(
    request: Request,
    response: Response,
    group_id: UUID = Query(..., description="UUID группы из GET /api/v1/reports/groups"),
    as_of_date: DMYDate | None = Query(None, description="Дата отчёта включительно (ДД-ММ-ГГГГ)."),
) -> GroupHoursReport:
    timezone = os.getenv("REPORT_TIMEZONE", "Europe/Moscow")
    now = datetime.now(ZoneInfo(timezone)).replace(tzinfo=None)
    report_date = as_of_date or now.date()
    cutoff = min(now, datetime.combine(report_date, time.max))

    sources_used: list[str] = []
    fallbacks: list[str] = []
    flow = FlowTracker(endpoint="group-lecture-hours", service_name=SERVICE_NAME)

    # 1. Neo4j (primary) -> PostgreSQL (fallback)
    try:
        graph_data = await neo4j_q.get_group_students_and_schedules(request.app.state.neo4j, group_id)
        sources_used.append("neo4j")
    except StorageUnavailable:
        graph_data = await pg_q.get_group_students_and_schedules(request.app.state.session_factory, group_id)
        sources_used.append("postgresql")
        fallbacks.append("neo4j->postgresql")

    if graph_data is None:
        raise HTTPException(404, "Group not found")

    group = graph_data["group"]
    schedules: list[dict[str, Any]] = graph_data["schedules"]

    # 2. Redis cache-aside (+ PostgreSQL fallback)
    if "neo4j" in sources_used:
        students, redis_ok = await redis_q.hydrate_students_cache_aside(
            request.app.state.redis, request.app.state.session_factory, graph_data["students"]
        )
        (sources_used.append("redis") if redis_ok else fallbacks.append("redis->postgresql"))
    else:
        students = graph_data["students"]
        if students:
            await request.app.state.redis.set_many(students)

    # 3. PostgreSQL: special courses (department_id == group.department_id) & lectures
    schedule_lecture_ids = sorted({UUID(str(row["lecture_id"])) for row in schedules})
    course_rows, lecture_rows = await pg_q.get_special_courses_and_lectures(
        request.app.state.session_factory,
        UUID(str(group["specialty_id"])),
        UUID(str(group["department_id"])),
        schedule_lecture_ids,
    )
    sources_used.append("postgresql")

    courses = [serialize_course(row) for row in course_rows]
    special_course_ids = {str(row.id) for row in course_rows}
    lectures = {
        str(row.id): row
        for row in lecture_rows
        if row.lecture_type == "lecture" and str(row.course_id) in special_course_ids
    }
    lessons = {
        str(row["id"]): row
        for row in schedules
        if row.get("status") != "cancelled" and str(row["lecture_id"]) in lectures
    }
    lesson_dates = {k: parse_date_flex(row["scheduled_date"]) for k, row in lessons.items()}
    completed = {
        k: row
        for k, row in lessons.items()
        if row.get("status") == "completed"
        and datetime.combine(lesson_dates[k], time.fromisoformat(str(row["end_time"]))) <= cutoff
    }

    # 4. PostgreSQL: Посещяемость к дате
    weeks = sorted({lesson_dates[k] - timedelta(days=lesson_dates[k].weekday()) for k in completed})
    attendance_rows = await pg_q.get_present_attendance(
        request.app.state.session_factory,
        [UUID(k) for k in completed],
        weeks,
        [UUID(str(s["id"])) for s in students],
    )
    present_keys = {
        (str(a.student_id), str(a.schedule_id))
        for a in attendance_rows
        if str(a.schedule_id) in completed
    }

    # 5. Посчитать часы посещения
    items: list[HoursItem] = []
    for student in sorted(students, key=lambda s: (s.get("last_name", ""), s.get("first_name", ""), s["id"])):
        for course in sorted(courses, key=lambda c: (c["name"], c["id"])):
            cid = course["id"]
            c_lessons = [k for k, row in lessons.items() if str(lectures[str(row["lecture_id"])].course_id) == cid]
            c_to_date = [k for k in c_lessons if lesson_dates[k] <= report_date]
            c_done = [k for k in c_lessons if k in completed]
            attended = sum(1 for k in c_done if (student["id"], k) in present_keys)
            items.append(
                HoursItem(
                    student=student,
                    course=course,
                    planned_hours=len(c_lessons) * 2,
                    planned_hours_to_date=len(c_to_date) * 2,
                    attended_hours=attended * 2,
                )
            )

    response.headers["X-Data-Sources"] = ",".join(dict.fromkeys(sources_used))
    if fallbacks:
        response.headers["X-Fallback"] = ",".join(fallbacks)
    flow.finish(sources_used=sources_used, fallbacks=fallbacks, rows_out=len(items))
    return GroupHoursReport(group=group, as_of_date=report_date, timezone=timezone, items=items)


@app.get("/health", tags=["system"])
async def health(request: Request) -> dict[str, Any]:
    try:
        await check_postgres_health(request.app.state.session_factory)
    except SQLAlchemyError as exc:
        raise dependency_error("postgresql", "PostgreSQL is unavailable") from exc
    neo4j_ok = True
    try:
        await request.app.state.neo4j.ping()
    except StorageUnavailable:
        neo4j_ok = False
    redis_ok = await request.app.state.redis.ping()
    return {
        "status": "ok" if (neo4j_ok and redis_ok) else "degraded",
        "postgresql": "ok",
        "neo4j": "ok" if neo4j_ok else "degraded (fallback active)",
        "redis": "ok" if redis_ok else "degraded (fallback active)",
    }
