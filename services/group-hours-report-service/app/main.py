from __future__ import annotations

import logging
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import date, datetime, time, timedelta
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo

from fastapi import FastAPI, HTTPException, Query, Request, Response
from pydantic import BaseModel
from sqlalchemy import and_, func, select
from sqlalchemy.exc import SQLAlchemyError

from shared.db import check_postgres_health, create_engine_and_sessionmaker
from shared.http_common import (
    dependency_error,
    install_common_handlers,
    serialize_course,
    serialize_group,
    serialize_schedule,
    serialize_student,
)
from shared.models import (
    Attendance,
    Lecture,
    LectureCourse,
    Schedule,
    Student,
    StudentGroup,
)
from shared.observability import FlowTracker
from shared.stores import Neo4jGraphStore, RedisStudentCache, StorageUnavailable

SERVICE_NAME = "group-hours-report-service"
logger = logging.getLogger(__name__)


class HoursItem(BaseModel):
    student: dict[str, Any]
    course: dict[str, Any]
    planned_hours: int
    planned_hours_to_date: int
    attended_hours: int


class GroupHoursReport(BaseModel):
    group: dict[str, Any]
    discipline_tag: str
    as_of_date: date
    timezone: str
    academic_hours_per_lecture: int = 2
    items: list[HoursItem]


class GroupListResponse(BaseModel):
    items: list[dict[str, Any]]
    limit: int
    offset: int
    total: int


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
    openapi_tags=[
        {
            "name": "Лабораторная 3",
            "description": (
                "Запланированные и посещённые академические часы по каждому студенту "
                "группы и каждой учебной дисциплине. Прямые запросы к Neo4j, Redis и PostgreSQL "
                "с автоматическим fallback на PostgreSQL."
            ),
        }
    ],
    lifespan=lifespan,
)
install_common_handlers(app, service_name=SERVICE_NAME)


async def _fallback_group_students_and_schedules_pg(
    request: Request, group_id: UUID
) -> dict[str, Any] | None:
    """PostgreSQL fallback when Neo4j is unavailable."""
    try:
        async with request.app.state.session_factory() as session:
            group_row = await session.get(StudentGroup, group_id)
            if group_row is None:
                return None
            student_rows = list(
                await session.scalars(
                    select(Student)
                    .where(Student.group_id == group_id)
                    .order_by(Student.last_name, Student.first_name, Student.id)
                )
            )
            schedule_rows = list(
                await session.scalars(
                    select(Schedule)
                    .where(Schedule.group_id == group_id)
                    .order_by(
                        Schedule.scheduled_date, Schedule.start_time, Schedule.id
                    )
                )
            )
            return {
                "group": serialize_group(group_row),
                "students": [serialize_student(row) for row in student_rows],
                "schedules": [serialize_schedule(row) for row in schedule_rows],
            }
    except SQLAlchemyError as exc:
        raise dependency_error(
            "postgresql", "PostgreSQL group fallback query failed"
        ) from exc


async def _fallback_list_groups_pg(
    request: Request, limit: int, offset: int
) -> dict[str, Any]:
    try:
        async with request.app.state.session_factory() as session:
            total = await session.scalar(select(func.count(StudentGroup.id)))
            rows = list(
                await session.scalars(
                    select(StudentGroup)
                    .order_by(StudentGroup.name, StudentGroup.id)
                    .offset(offset)
                    .limit(limit)
                )
            )
            return {
                "items": [serialize_group(row) for row in rows],
                "limit": limit,
                "offset": offset,
                "total": int(total or 0),
            }
    except SQLAlchemyError as exc:
        raise dependency_error(
            "postgresql", "PostgreSQL groups fallback query failed"
        ) from exc


async def _hydrate_students_cache_aside(
    request: Request,
    graph_students: list[dict[str, Any]],
    flow: FlowTracker,
) -> tuple[list[dict[str, Any]], bool]:
    """Read student cards via Redis cache-aside, falling back to PostgreSQL and warming cache."""
    if not graph_students:
        return [], True
    student_ids = [UUID(str(row["id"])) for row in graph_students]
    redis_store = request.app.state.redis
    with flow.step(
        source="redis",
        operation="mget_student_cards",
        populates=["items[].student"],
        rows_in=len(student_ids),
    ) as redis_step:
        if hasattr(redis_store, "get_many_by_ids_with_status"):
            cached, redis_ok = await redis_store.get_many_by_ids_with_status(
                student_ids
            )
        else:
            cached = await redis_store.get_many_by_ids(student_ids)
            redis_ok = True
        missing_ids = [sid for sid in student_ids if str(sid) not in cached]
        redis_step.set(
            rows_out=len(cached),
            status="ok" if redis_ok else "fallback",
            cache_hits=len(cached),
            cache_misses=len(missing_ids),
            redis_available=redis_ok,
        )

    if missing_ids:
        with flow.step(
            source="postgresql",
            operation="load_missing_student_cards",
            populates=["items[].student"],
            rows_in=len(missing_ids),
            fallback_from=None if redis_ok else "redis",
        ) as pg_step:
            try:
                async with request.app.state.session_factory() as session:
                    rows = list(
                        await session.scalars(
                            select(Student).where(Student.id.in_(missing_ids))
                        )
                    )
            except SQLAlchemyError as exc:
                raise dependency_error(
                    "postgresql", "PostgreSQL student lookup failed"
                ) from exc
            fetched = [serialize_student(row) for row in rows]
            if redis_ok:
                await redis_store.set_many(fetched)
            for item in fetched:
                cached[str(item["id"])] = item
            pg_step.set(rows_out=len(fetched), warmed_redis=redis_ok)

    return [cached[str(sid)] for sid in student_ids if str(sid) in cached], redis_ok


@app.get(
    "/api/v1/reports/groups",
    response_model=GroupListResponse,
    tags=["Лабораторная 3"],
    summary="Список учебных групп (Neo4j + fallback PostgreSQL)",
    description="Возвращает список групп из Neo4j (или из PostgreSQL при недоступности Neo4j).",
)
async def list_groups(
    request: Request,
    response: Response,
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
) -> GroupListResponse:
    flow = FlowTracker(endpoint="list-groups", service_name=SERVICE_NAME)
    used_neo4j = True
    data: dict[str, Any] = {}
    with flow.step(
        source="neo4j",
        operation="list_student_groups",
        populates=["items", "total"],
        limit=limit,
        offset=offset,
    ) as neo_step:
        try:
            data = await request.app.state.neo4j.list_groups(
                limit=limit, offset=offset
            )
            response.headers["X-Data-Sources"] = "neo4j"
            neo_step.set(rows_out=len(data.get("items", [])))
        except StorageUnavailable:
            logger.warning(
                "Neo4j unavailable in list_groups; falling back to PostgreSQL"
            )
            used_neo4j = False
            neo_step.set(status="fallback", fallback_to="postgresql")

    if not used_neo4j:
        with flow.step(
            source="postgresql",
            operation="fallback_list_student_groups",
            populates=["items", "total"],
            fallback_from="neo4j",
            limit=limit,
            offset=offset,
        ) as fb_step:
            data = await _fallback_list_groups_pg(request, limit=limit, offset=offset)
            response.headers["X-Data-Sources"] = "postgresql"
            response.headers["X-Fallback"] = "neo4j->postgresql"
            fb_step.set(rows_out=len(data.get("items", [])))

    flow.finish(
        sources_used=["neo4j"] if used_neo4j else ["postgresql"],
        fallbacks=[] if used_neo4j else ["neo4j->postgresql"],
        rows_out=len(data.get("items", [])),
    )
    return GroupListResponse.model_validate(data)


@app.get(
    "/api/v1/reports/group-lecture-hours",
    response_model=GroupHoursReport,
    tags=["Лабораторная 3"],
    summary="План и посещённые часы по студентам группы и предметам",
    description=(
        "Читает группу, студентов и расписание через обход графа Neo4j "
        "(при недоступности — fallback на PostgreSQL), гидратирует карточки студентов "
        "через Redis cache-aside (fallback на PostgreSQL), загружает курсы, "
        "лекции с тегами и партиционированную посещаемость из PostgreSQL."
    ),
)
async def group_hours(
    request: Request,
    response: Response,
    group_id: UUID = Query(..., description="UUID группы из GET /api/v1/reports/groups"),
    as_of_date: date | None = Query(
        None,
        description="Дата отчёта включительно (ГГГГ-ММ-ДД). Без параметра — сегодня в часовом поясе отчёта.",
    ),
    discipline_tag: str = Query(
        ...,
        min_length=1,
        max_length=200,
        description="Точная метка специальной дисциплины в tags лекции; для SEED-данных: специальная-дисциплина",
    ),
) -> GroupHoursReport:
    timezone = os.getenv("REPORT_TIMEZONE", "Europe/Moscow")
    now = datetime.now(ZoneInfo(timezone)).replace(tzinfo=None)
    report_date = as_of_date or now.date()
    cutoff = min(now, datetime.combine(report_date, time.max))
    tag = discipline_tag.strip()
    if not tag:
        raise HTTPException(422, "discipline_tag must not be blank")

    sources_used: list[str] = []
    fallbacks: list[str] = []
    flow = FlowTracker(endpoint="group-lecture-hours", service_name=SERVICE_NAME)

    # 1. Neo4j (primary) -> PostgreSQL (fallback)
    used_neo4j = True
    graph_data: dict[str, Any] | None = None
    with flow.step(
        source="neo4j",
        operation="traverse_group_students_and_schedules",
        populates=["group", "schedules"],
        group_id=str(group_id),
    ) as neo_step:
        try:
            graph_data = await request.app.state.neo4j.get_group_students_and_schedules(
                group_id
            )
            sources_used.append("neo4j")
            neo_step.set(
                rows_out=len(graph_data["schedules"]) if graph_data else 0,
                students_count=len(graph_data["students"]) if graph_data else 0,
            )
        except StorageUnavailable:
            logger.warning(
                "Neo4j unavailable in group-lecture-hours; falling back to PostgreSQL"
            )
            used_neo4j = False
            neo_step.set(status="fallback", fallback_to="postgresql")

    if not used_neo4j:
        with flow.step(
            source="postgresql",
            operation="fallback_group_students_and_schedules",
            populates=["group", "items[].student", "schedules"],
            fallback_from="neo4j",
            group_id=str(group_id),
        ) as fb_step:
            graph_data = await _fallback_group_students_and_schedules_pg(
                request, group_id
            )
            sources_used.append("postgresql")
            fallbacks.append("neo4j->postgresql")
            fb_step.set(
                rows_out=len(graph_data["schedules"]) if graph_data else 0,
                students_count=len(graph_data["students"]) if graph_data else 0,
            )

    if graph_data is None:
        raise HTTPException(404, "Group not found")

    group = graph_data["group"]
    schedules: list[dict[str, Any]] = graph_data["schedules"]

    # 2. Redis cache-aside (+ PostgreSQL fallback): student cards
    redis_ok = True
    if "neo4j" in sources_used:
        students, redis_ok = await _hydrate_students_cache_aside(
            request, graph_data["students"], flow
        )
        if redis_ok:
            sources_used.append("redis")
        else:
            fallbacks.append("redis->postgresql")
    else:
        # Already fetched authoritative Student rows from PostgreSQL; still warm Redis best-effort
        students = graph_data["students"]
        if students:
            with flow.step(
                source="redis",
                operation="warm_student_cards",
                rows_in=len(students),
            ) as warm_step:
                await request.app.state.redis.set_many(students)
                warm_step.set(rows_out=len(students))

    # 3. PostgreSQL: courses of group specialty & tagged lectures
    specialty_uuid = UUID(str(group["specialty_id"]))
    schedule_lecture_ids = sorted({UUID(str(row["lecture_id"])) for row in schedules})
    with flow.step(
        source="postgresql",
        operation="select_specialty_courses_and_tagged_lectures",
        populates=["items[].course"],
        rows_in=len(schedule_lecture_ids),
        discipline_tag=tag,
    ) as pg_courses_step:
        try:
            async with request.app.state.session_factory() as session:
                course_rows = list(
                    await session.scalars(
                        select(LectureCourse).where(
                            LectureCourse.specialty_id == specialty_uuid
                        )
                    )
                )
                lecture_rows: list[Lecture] = []
                if schedule_lecture_ids:
                    lecture_rows = list(
                        await session.scalars(
                            select(Lecture).where(
                                Lecture.id.in_(schedule_lecture_ids),
                                Lecture.lecture_type == "lecture",
                            )
                        )
                    )
        except SQLAlchemyError as exc:
            raise dependency_error(
                "postgresql", "PostgreSQL courses/lectures query failed"
            ) from exc
        sources_used.append("postgresql")
        pg_courses_step.set(
            rows_out=len(course_rows),
            lectures_loaded=len(lecture_rows),
        )

    courses = [serialize_course(row) for row in course_rows]
    lectures = {
        str(row.id): row
        for row in lecture_rows
        if row.lecture_type == "lecture" and tag in (row.tags or [])
    }

    lessons = {
        str(row["id"]): row
        for row in schedules
        if row.get("status") != "cancelled" and str(row["lecture_id"]) in lectures
    }
    completed = {
        key: row
        for key, row in lessons.items()
        if row.get("status") == "completed"
        and datetime.fromisoformat(f"{row['scheduled_date']}T{row['end_time']}")
        <= cutoff
    }
    weeks: dict[str, date] = {
        key: date.fromisoformat(str(row["scheduled_date"]))
        - timedelta(days=date.fromisoformat(str(row["scheduled_date"])).weekday())
        for key, row in completed.items()
    }

    # 4. PostgreSQL: weekly partitioned attendance with partition pruning
    present: set[tuple[str, str]] = set()
    if completed:
        week_from = min(weeks.values())
        week_to = max(weeks.values())
        completed_uuids = [UUID(key) for key in completed]
        with flow.step(
            source="postgresql",
            operation="select_partitioned_attendance",
            populates=["items[].attended_hours"],
            rows_in=len(completed_uuids),
            week_from=week_from.isoformat(),
            week_to=week_to.isoformat(),
        ) as att_step:
            try:
                async with request.app.state.session_factory() as session:
                    attendance_rows = list(
                        await session.scalars(
                            select(Attendance).where(
                                and_(
                                    Attendance.schedule_id.in_(completed_uuids),
                                    Attendance.week_start_date >= week_from,
                                    Attendance.week_start_date <= week_to,
                                )
                            )
                        )
                    )
            except SQLAlchemyError as exc:
                raise dependency_error(
                    "postgresql", "PostgreSQL attendance query failed"
                ) from exc
            att_step.set(rows_out=len(attendance_rows))

        for row in attendance_rows:
            schedule_id = str(row.schedule_id)
            if (
                schedule_id not in completed
                or row.week_start_date != weeks[schedule_id]
            ):
                raise dependency_error(
                    "postgresql", "Attendance does not match the schedule"
                )
            if row.is_present:
                present.add((schedule_id, str(row.student_id)))

    # 5. Build cartesian student × course report rows
    with flow.step(
        source="compute",
        operation="build_student_x_course_hours_matrix",
        populates=[
            "items[].planned_hours",
            "items[].planned_hours_to_date",
            "items[].attended_hours",
        ],
        rows_in=len(students) * len(courses),
    ) as matrix_step:
        items: list[HoursItem] = []
        report_date_iso = report_date.isoformat()
        for student in sorted(
            students,
            key=lambda row: (row["last_name"], row["first_name"], str(row["id"])),
        ):
            enrollment_iso = str(student["enrollment_date"])
            for course in sorted(
                courses, key=lambda row: (row["name"], str(row["id"]))
            ):
                course_id_str = str(course["id"])
                relevant = {
                    key
                    for key, row in lessons.items()
                    if str(lectures[str(row["lecture_id"])].course_id) == course_id_str
                    and str(row["scheduled_date"]) >= enrollment_iso
                }
                items.append(
                    HoursItem(
                        student=student,
                        course=course,
                        planned_hours=2 * len(relevant),
                        planned_hours_to_date=2
                        * sum(
                            str(lessons[key]["scheduled_date"]) <= report_date_iso
                            for key in relevant
                        ),
                        attended_hours=2
                        * sum((key, str(student["id"])) in present for key in relevant),
                    )
                )
        matrix_step.set(rows_out=len(items))

    response.headers["X-Data-Sources"] = ",".join(dict.fromkeys(sources_used))
    if fallbacks:
        response.headers["X-Fallback"] = ",".join(fallbacks)
    flow.finish(
        sources_used=sources_used,
        fallbacks=fallbacks,
        rows_out=len(items),
        field_provenance={
            "group": "neo4j (StudentGroup)" if used_neo4j else "postgresql.student_groups (fallback)",
            "items[].student": (
                "redis (fallback: postgresql.students)"
                if used_neo4j and redis_ok
                else "postgresql.students"
            ),
            "items[].course": "postgresql.lecture_courses",
            "items[].planned_hours,planned_hours_to_date": (
                "neo4j (Schedule) + postgresql.lectures (tags)"
                if used_neo4j
                else "postgresql.schedule + postgresql.lectures (tags)"
            ),
            "items[].attended_hours": "postgresql.attendance (weekly partitions)",
        },
    )
    return GroupHoursReport(
        group=group,
        discipline_tag=tag,
        as_of_date=report_date,
        timezone=timezone,
        items=items,
    )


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
