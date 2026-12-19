from __future__ import annotations

from collections import defaultdict
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import date
from uuid import UUID

from fastapi import FastAPI, HTTPException, Query, Request, Response
from sqlalchemy.exc import SQLAlchemyError

from .queries import neo4j as neo4j_q
from .queries import postgres as pg_q
from .schemas import RoomItem, RoomReport, ScheduledCourseItem, ScheduledCourses
from shared.db import check_postgres_health, create_engine_and_sessionmaker
from shared.http_common import (
    dependency_error,
    install_common_handlers,
    parse_date_flex,
    serialize_course,
    serialize_lecture,
)
from shared.observability import FlowTracker
from shared.stores import Neo4jGraphStore, StorageUnavailable

SERVICE_NAME = "room-report-service"


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    engine, session_factory = create_engine_and_sessionmaker()
    app.state.engine = engine
    app.state.session_factory = session_factory
    app.state.neo4j = Neo4jGraphStore()
    try:
        yield
    finally:
        await app.state.neo4j.close()
        await engine.dispose()


app = FastAPI(
    title="Laboratory 2 Room Requirements (Database-Direct)",
    version="1.0.0",
    openapi_tags=[{"name": "Лабораторная 2", "description": "Вместимость аудиторий (PostgreSQL + Neo4j)."}],
    lifespan=lifespan,
)
install_common_handlers(app, service_name=SERVICE_NAME)


@app.get(
    "/api/v1/reports/classroom-capacity",
    response_model=RoomReport,
    tags=["Лабораторная 2"],
    summary="Необходимая вместимость аудитории для занятий предмета",
)
async def capacity(
    request: Request,
    response: Response,
    course_id: UUID,
    semester: int = Query(..., ge=1, le=12),
    study_year: int = Query(..., ge=1, le=6),
    academic_year: int = Query(..., ge=1900, le=9999),
    equipment_term: str | None = Query(None, min_length=1, max_length=500),
) -> RoomReport:
    if (semester + 1) // 2 != study_year:
        raise HTTPException(422, "Semester must belong to study_year (semesters 1..12)")
    if equipment_term is not None and not equipment_term.strip():
        raise HTTPException(422, "equipment_term must not be blank")

    flow = FlowTracker(endpoint="classroom-capacity", service_name=SERVICE_NAME)
    course_row, lecture_rows = await pg_q.get_course_and_lectures(
        request.app.state.session_factory, course_id, semester
    )

    enrollment_year = academic_year - study_year + 1
    used_neo4j = True
    try:
        groups, listener_count = await neo4j_q.get_stream_groups_and_students(
            request.app.state.neo4j, course_row.specialty_id, enrollment_year
        )
        response.headers["X-Data-Sources"] = "postgresql,neo4j"
    except StorageUnavailable:
        used_neo4j = False
        groups, listener_count = await pg_q.get_stream_groups_and_students(
            request.app.state.session_factory, course_row.specialty_id, enrollment_year
        )
        response.headers["X-Data-Sources"] = "postgresql"
        response.headers["X-Fallback"] = "neo4j->postgresql"

    term = equipment_term.casefold().strip() if equipment_term else None
    items = [
        RoomItem(
            lecture=serialize_lecture(lec),
            listener_count=listener_count,
            required_seats=listener_count,
            technical_requirements=req,
        )
        for lec in lecture_rows
        if (req := (lec.requirements or "").strip())
        and (not term or term in req.casefold())
    ]

    flow.finish(
        sources_used=["postgresql", "neo4j"] if used_neo4j else ["postgresql"],
        fallbacks=[] if used_neo4j else ["neo4j->postgresql"],
        rows_out=len(items),
    )
    return RoomReport(
        course=serialize_course(course_row),
        semester=semester,
        study_year=study_year,
        academic_year=academic_year,
        enrollment_year=enrollment_year,
        equipment_term=equipment_term,
        groups=groups,
        listener_count=listener_count,
        required_seats=listener_count if items else 0,
        items=items,
    )


@app.get(
    "/api/v1/reports/courses",
    response_model=ScheduledCourses,
    tags=["Лабораторная 2"],
    summary="Предметы, занятия которых назначены в выбранном году",
)
async def scheduled_courses(
    request: Request,
    response: Response,
    year: int = Query(..., ge=1900, le=9999),
    semester: int | None = Query(None, ge=1, le=12),
    study_year: int | None = Query(None, ge=1, le=6),
) -> ScheduledCourses:
    if semester and study_year and (semester + 1) // 2 != study_year:
        raise HTTPException(422, "Semester does not belong to study_year")

    flow = FlowTracker(endpoint="scheduled-courses", service_name=SERVICE_NAME)
    used_neo4j = True
    try:
        schedules = await neo4j_q.get_schedules_in_year(request.app.state.neo4j, year)
    except StorageUnavailable:
        used_neo4j = False
        schedules = await pg_q.get_schedules_in_year(request.app.state.session_factory, year)

    response.headers["X-Data-Sources"] = "neo4j,postgresql" if used_neo4j else "postgresql"
    if not used_neo4j:
        response.headers["X-Fallback"] = "neo4j->postgresql"
    if not schedules:
        return ScheduledCourses(year=year, items=[])

    lecture_ids = sorted({UUID(str(row["lecture_id"])) for row in schedules})
    lec_to_course, course_rows = await pg_q.resolve_lectures_to_courses(
        request.app.state.session_factory, lecture_ids
    )
    courses = {
        str(row.id): serialize_course(row)
        for row in course_rows
        if (semester is None or row.semester == semester)
        and (study_year is None or (row.semester + 1) // 2 == study_year)
    }

    dates_by_course: dict[str, list[date]] = defaultdict(list)
    for row in schedules:
        cid = lec_to_course.get(str(row["lecture_id"]))
        if cid is not None and str(cid) in courses:
            dates_by_course[str(cid)].append(parse_date_flex(row["scheduled_date"]))

    items = [
        ScheduledCourseItem(
            course=course,
            scheduled_lesson_count=len(dates_by_course[cid]),
            first_date=min(dates_by_course[cid]),
            last_date=max(dates_by_course[cid]),
        )
        for cid, course in courses.items()
        if dates_by_course.get(cid)
    ]
    flow.finish(
        sources_used=["neo4j", "postgresql"] if used_neo4j else ["postgresql"],
        fallbacks=[] if used_neo4j else ["neo4j->postgresql"],
        rows_out=len(items),
    )
    return ScheduledCourses(
        year=year,
        items=sorted(items, key=lambda item: (item.course["name"], item.course["id"])),
    )


@app.get("/health", tags=["system"])
async def health(request: Request) -> dict[str, str]:
    try:
        await check_postgres_health(request.app.state.session_factory)
    except SQLAlchemyError as exc:
        raise dependency_error("postgresql", "PostgreSQL is unavailable") from exc
    neo4j_ok = True
    try:
        await request.app.state.neo4j.ping()
    except StorageUnavailable:
        neo4j_ok = False
    return {
        "status": "ok" if neo4j_ok else "degraded",
        "postgresql": "ok",
        "neo4j": "ok" if neo4j_ok else "degraded (fallback active)",
    }
