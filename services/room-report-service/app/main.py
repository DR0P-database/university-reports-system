from __future__ import annotations

import logging
from collections import defaultdict
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import date
from typing import Any
from uuid import UUID

from fastapi import FastAPI, HTTPException, Query, Request, Response
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError

from shared.db import check_postgres_health, create_engine_and_sessionmaker
from shared.http_common import (
    dependency_error,
    install_common_handlers,
    serialize_course,
    serialize_group,
    serialize_lecture,
    serialize_schedule,
)
from shared.models import Lecture, LectureCourse, Schedule, Student, StudentGroup
from shared.observability import FlowTracker
from shared.stores import Neo4jGraphStore, StorageUnavailable

SERVICE_NAME = "room-report-service"
logger = logging.getLogger(__name__)


class RoomItem(BaseModel):
    lecture: dict[str, Any]
    listener_count: int
    required_seats: int
    technical_requirements: str


class RoomReport(BaseModel):
    course: dict[str, Any]
    semester: int
    study_year: int
    academic_year: int
    enrollment_year: int
    equipment_term: str | None
    audience_basis: str = (
        "active students of the course specialty and enrollment cohort"
    )
    groups: list[dict[str, Any]]
    listener_count: int
    required_seats: int
    items: list[RoomItem]


class ScheduledCourseItem(BaseModel):
    course: dict[str, Any]
    scheduled_lesson_count: int
    first_date: date
    last_date: date


class ScheduledCourses(BaseModel):
    year: int
    items: list[ScheduledCourseItem]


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
    openapi_tags=[
        {
            "name": "Лабораторная 2",
            "description": (
                "Расчёт вместимости аудитории по курсу и подбор курсов по расписанию. "
                "Прямые запросы к PostgreSQL и Neo4j с fallback на PostgreSQL."
            ),
        }
    ],
    lifespan=lifespan,
)
install_common_handlers(app, service_name=SERVICE_NAME)


async def _fallback_groups_and_active_students_pg(
    request: Request,
    specialty_id: UUID,
    enrollment_year: int,
) -> tuple[list[dict[str, Any]], int]:
    """PostgreSQL fallback when Neo4j is unavailable."""
    try:
        async with request.app.state.session_factory() as session:
            group_rows = list(
                await session.scalars(
                    select(StudentGroup)
                    .where(
                        StudentGroup.specialty_id == specialty_id,
                        StudentGroup.enrollment_year == enrollment_year,
                    )
                    .order_by(StudentGroup.name, StudentGroup.id)
                )
            )
            groups = [serialize_group(row) for row in group_rows]
            if not group_rows:
                return groups, 0
            group_ids = [row.id for row in group_rows]
            listener_count = await session.scalar(
                select(func.count(func.distinct(Student.id))).where(
                    Student.group_id.in_(group_ids),
                    Student.status == "active",
                )
            )
            return groups, int(listener_count or 0)
    except SQLAlchemyError as exc:
        raise dependency_error(
            "postgresql", "PostgreSQL cohort fallback query failed"
        ) from exc


async def _fallback_schedules_in_year_pg(
    request: Request, year: int
) -> list[dict[str, Any]]:
    """PostgreSQL fallback for calendar-year non-cancelled schedules."""
    try:
        async with request.app.state.session_factory() as session:
            rows = list(
                await session.scalars(
                    select(Schedule)
                    .where(
                        Schedule.scheduled_date >= date(year, 1, 1),
                        Schedule.scheduled_date <= date(year, 12, 31),
                        Schedule.status != "cancelled",
                    )
                    .order_by(
                        Schedule.scheduled_date, Schedule.start_time, Schedule.id
                    )
                )
            )
            return [serialize_schedule(row) for row in rows]
    except SQLAlchemyError as exc:
        raise dependency_error(
            "postgresql", "PostgreSQL schedule fallback query failed"
        ) from exc


@app.get(
    "/api/v1/reports/classroom-capacity",
    response_model=RoomReport,
    tags=["Лабораторная 2"],
    summary="Необходимая вместимость аудитории для занятий предмета",
    description=(
        "Читает курс и занятия с непустыми техническими требованиями из PostgreSQL, "
        "а состав групп и активных слушателей специальности — через обход графа Neo4j "
        "(с автоматическим fallback на PostgreSQL при недоступности Neo4j)."
    ),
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
        raise HTTPException(
            422, "Semester must belong to study_year (semesters 1..12)"
        )
    if equipment_term is not None and not equipment_term.strip():
        raise HTTPException(422, "equipment_term must not be blank")

    flow = FlowTracker(endpoint="classroom-capacity", service_name=SERVICE_NAME)

    # 1. PostgreSQL: load course & its lectures
    with flow.step(
        source="postgresql",
        operation="select_course_and_lectures",
        populates=["course", "items[].lecture", "items[].technical_requirements"],
        course_id=str(course_id),
        semester=semester,
    ) as pg_step:
        try:
            async with request.app.state.session_factory() as session:
                course_row = await session.get(LectureCourse, course_id)
                if course_row is None:
                    raise HTTPException(404, "Course not found")
                if course_row.semester != semester:
                    raise HTTPException(
                        422, "Course semester does not match the requested semester"
                    )
                lecture_rows = list(
                    await session.scalars(
                        select(Lecture)
                        .where(Lecture.course_id == course_id)
                        .order_by(Lecture.order_number, Lecture.id)
                    )
                )
        except HTTPException:
            raise
        except SQLAlchemyError as exc:
            raise dependency_error(
                "postgresql", "PostgreSQL course/lecture query failed"
            ) from exc
        pg_step.set(rows_out=len(lecture_rows))

    # 2. Neo4j (primary) -> PostgreSQL (fallback)
    enrollment_year = academic_year - study_year + 1
    used_neo4j = True
    with flow.step(
        source="neo4j",
        operation="traverse_specialty_groups_and_active_students",
        populates=["groups", "listener_count", "required_seats"],
        specialty_id=str(course_row.specialty_id),
        enrollment_year=enrollment_year,
    ) as neo_step:
        try:
            groups, listener_count = await request.app.state.neo4j.find_groups_and_active_students_for_specialty(
                specialty_id=course_row.specialty_id,
                enrollment_year=enrollment_year,
            )
            response.headers["X-Data-Sources"] = "postgresql,neo4j"
            neo_step.set(rows_out=len(groups), listener_count=listener_count)
        except StorageUnavailable:
            logger.warning(
                "Neo4j unavailable in classroom-capacity; falling back to PostgreSQL"
            )
            used_neo4j = False
            neo_step.set(status="fallback", fallback_to="postgresql")

    if not used_neo4j:
        with flow.step(
            source="postgresql",
            operation="fallback_groups_and_active_students",
            populates=["groups", "listener_count", "required_seats"],
            fallback_from="neo4j",
            specialty_id=str(course_row.specialty_id),
            enrollment_year=enrollment_year,
        ) as fb_step:
            groups, listener_count = await _fallback_groups_and_active_students_pg(
                request, course_row.specialty_id, enrollment_year
            )
            response.headers["X-Data-Sources"] = "postgresql"
            response.headers["X-Fallback"] = "neo4j->postgresql"
            fb_step.set(rows_out=len(groups), listener_count=listener_count)

    with flow.step(
        source="compute",
        operation="filter_lectures_by_equipment_requirements",
        populates=["items"],
        rows_in=len(lecture_rows),
        equipment_term=equipment_term,
    ) as compute_step:
        course_card = serialize_course(course_row)
        items: list[RoomItem] = []
        normalized_term = equipment_term.casefold().strip() if equipment_term else None
        for lecture in lecture_rows:
            requirements = (lecture.requirements or "").strip()
            if not requirements:
                continue
            if normalized_term and normalized_term not in requirements.casefold():
                continue
            items.append(
                RoomItem(
                    lecture=serialize_lecture(lecture),
                    listener_count=listener_count,
                    required_seats=listener_count,
                    technical_requirements=requirements,
                )
            )
        compute_step.set(rows_out=len(items))

    flow.finish(
        sources_used=["postgresql", "neo4j"] if used_neo4j else ["postgresql"],
        fallbacks=[] if used_neo4j else ["neo4j->postgresql"],
        rows_out=len(items),
        field_provenance={
            "course": "postgresql.lecture_courses",
            "items[].lecture,technical_requirements": "postgresql.lectures",
            "groups,listener_count,required_seats": (
                "neo4j (StudentGroup->Specialty, StudentGroup->Student)"
                if used_neo4j
                else "postgresql.student_groups+students (neo4j fallback)"
            ),
        },
    )
    return RoomReport(
        course=course_card,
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
    description=(
        "Читает не отменённые занятия за календарный год из графа Neo4j "
        "(при недоступности — fallback на PostgreSQL) и сопоставляет их с курсами в PostgreSQL."
    ),
)
async def scheduled_courses(
    request: Request,
    response: Response,
    year: int = Query(
        ...,
        ge=1900,
        le=9999,
        description="Календарный год проведения занятий по расписанию",
    ),
    semester: int | None = Query(None, ge=1, le=12),
    study_year: int | None = Query(None, ge=1, le=6),
) -> ScheduledCourses:
    if semester and study_year and (semester + 1) // 2 != study_year:
        raise HTTPException(422, "Semester does not belong to study_year")

    flow = FlowTracker(endpoint="scheduled-courses", service_name=SERVICE_NAME)

    # 1. Neo4j (primary) -> PostgreSQL (fallback)
    used_neo4j = True
    schedules: list[dict[str, Any]] = []
    with flow.step(
        source="neo4j",
        operation="find_non_cancelled_schedules_in_year",
        populates=["items[].scheduled_lesson_count", "items[].first_date", "items[].last_date"],
        year=year,
    ) as neo_step:
        try:
            schedules = await request.app.state.neo4j.find_non_cancelled_schedules_in_year(
                year
            )
            neo_step.set(rows_out=len(schedules))
        except StorageUnavailable:
            logger.warning(
                "Neo4j unavailable in courses report; falling back to PostgreSQL"
            )
            used_neo4j = False
            neo_step.set(status="fallback", fallback_to="postgresql")

    if not used_neo4j:
        with flow.step(
            source="postgresql",
            operation="fallback_schedules_in_year",
            populates=["items[].scheduled_lesson_count", "items[].first_date", "items[].last_date"],
            fallback_from="neo4j",
            year=year,
        ) as fb_step:
            schedules = await _fallback_schedules_in_year_pg(request, year)
            fb_step.set(rows_out=len(schedules))

    response.headers["X-Data-Sources"] = (
        "neo4j,postgresql" if used_neo4j else "postgresql"
    )
    if not used_neo4j:
        response.headers["X-Fallback"] = "neo4j->postgresql"

    if not schedules:
        flow.finish(
            sources_used=["neo4j"] if used_neo4j else ["postgresql"],
            fallbacks=[] if used_neo4j else ["neo4j->postgresql"],
            rows_out=0,
        )
        return ScheduledCourses(year=year, items=[])

    lecture_ids = sorted({UUID(str(row["lecture_id"])) for row in schedules})

    # 2. PostgreSQL: resolve lectures -> courses
    with flow.step(
        source="postgresql",
        operation="resolve_lectures_to_courses",
        populates=["items[].course"],
        rows_in=len(lecture_ids),
    ) as pg_step:
        try:
            async with request.app.state.session_factory() as session:
                lecture_rows = list(
                    await session.scalars(
                        select(Lecture).where(Lecture.id.in_(lecture_ids))
                    )
                )
                lecture_to_course = {str(row.id): row.course_id for row in lecture_rows}
                course_ids = sorted(set(lecture_to_course.values()))
                if not course_ids:
                    pg_step.set(rows_out=0)
                    flow.finish(
                        sources_used=["neo4j", "postgresql"]
                        if used_neo4j
                        else ["postgresql"],
                        fallbacks=[] if used_neo4j else ["neo4j->postgresql"],
                        rows_out=0,
                    )
                    return ScheduledCourses(year=year, items=[])
                course_rows = list(
                    await session.scalars(
                        select(LectureCourse).where(LectureCourse.id.in_(course_ids))
                    )
                )
        except SQLAlchemyError as exc:
            raise dependency_error(
                "postgresql", "PostgreSQL courses query failed"
            ) from exc
        pg_step.set(rows_out=len(course_rows), lectures_resolved=len(lecture_rows))

    with flow.step(
        source="compute",
        operation="aggregate_course_schedule_dates",
        populates=["items"],
        rows_in=len(schedules),
    ) as agg_step:
        courses: dict[str, dict[str, Any]] = {}
        for row in course_rows:
            if semester is not None and row.semester != semester:
                continue
            if study_year is not None and (row.semester + 1) // 2 != study_year:
                continue
            courses[str(row.id)] = serialize_course(row)

        dates_by_course: dict[str, list[date]] = defaultdict(list)
        for row in schedules:
            cid = lecture_to_course.get(str(row["lecture_id"]))
            if cid is not None and str(cid) in courses:
                dates_by_course[str(cid)].append(
                    date.fromisoformat(str(row["scheduled_date"]))
                )

        result = [
            ScheduledCourseItem(
                course=course,
                scheduled_lesson_count=len(dates_by_course[cid]),
                first_date=min(dates_by_course[cid]),
                last_date=max(dates_by_course[cid]),
            )
            for cid, course in courses.items()
            if dates_by_course.get(cid)
        ]
        agg_step.set(rows_out=len(result))

    flow.finish(
        sources_used=["neo4j", "postgresql"] if used_neo4j else ["postgresql"],
        fallbacks=[] if used_neo4j else ["neo4j->postgresql"],
        rows_out=len(result),
        field_provenance={
            "items[].scheduled_lesson_count,first_date,last_date": (
                "neo4j (Schedule)" if used_neo4j else "postgresql.schedule (fallback)"
            ),
            "items[].course": "postgresql.lectures -> postgresql.lecture_courses",
        },
    )
    return ScheduledCourses(
        year=year,
        items=sorted(result, key=lambda item: (item.course["name"], item.course["id"])),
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
