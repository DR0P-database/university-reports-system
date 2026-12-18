from __future__ import annotations

import logging
import os
import re
from collections import defaultdict
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta
from fractions import Fraction
from typing import Annotated, Any, Literal
from uuid import UUID
from zoneinfo import ZoneInfo

from fastapi import FastAPI, HTTPException, Query, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import and_, select
from sqlalchemy.exc import SQLAlchemyError

from shared.db import check_postgres_health, create_engine_and_sessionmaker
from shared.http_common import (
    DMYDate,
    DMYDateOut,
    DMYDateTimeOut,
    dependency_error,
    install_common_handlers,
    parse_date_flex,
    serialize_group,
    serialize_material,
    serialize_student,
)
from shared.models import (
    Attendance,
    Lecture,
    LectureMaterial,
    Schedule,
    Student,
    StudentGroup,
)
from shared.observability import FlowTracker
from shared.stores import (
    ElasticLectureStore,
    MongoMaterialStore,
    RedisStudentCache,
    StorageUnavailable,
)

SERVICE_NAME = "report-service"
logger = logging.getLogger(__name__)
TOKEN_RE = re.compile(r"\w+", re.UNICODE)


class StudentCard(BaseModel):
    id: UUID
    group_id: UUID
    first_name: str
    last_name: str
    patronymic: str | None = None
    email: str | None = None
    phone: str | None = None
    student_card_number: str | None = None
    enrollment_date: DMYDateOut
    status: str
    created_at: DMYDateTimeOut
    updated_at: DMYDateTimeOut


class GroupCard(BaseModel):
    id: UUID
    name: str
    specialty_id: UUID
    department_id: UUID
    enrollment_year: int
    curator: str | None = None
    created_at: DMYDateTimeOut
    updated_at: DMYDateTimeOut


class ReportItem(BaseModel):
    student: StudentCard
    group: GroupCard
    attendance_percent: float
    attended_count: int
    lecture_count: int


class AttendanceReport(BaseModel):
    term: str
    search_mode: Literal["phrase", "words"]
    date_from: DMYDateOut
    date_to: DMYDateOut
    timezone: str
    items: list[ReportItem] = Field(max_length=10)


class MaterialItem(BaseModel):
    id: UUID
    lecture_id: UUID
    content_type: str
    title: str | None = None
    file_url: str | None = None
    content_text: str | None = None
    metadata_json: dict[str, Any] = Field(default_factory=dict)
    created_at: DMYDateTimeOut
    updated_at: DMYDateTimeOut


class LectureMaterialsResponse(BaseModel):
    lecture_id: UUID
    items: list[MaterialItem]
    total: int


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    engine, session_factory = create_engine_and_sessionmaker()
    app.state.engine = engine
    app.state.session_factory = session_factory
    app.state.elastic = ElasticLectureStore()
    app.state.mongo = MongoMaterialStore()
    app.state.redis = RedisStudentCache()
    try:
        yield
    finally:
        await app.state.redis.close()
        await app.state.mongo.close()
        await app.state.elastic.close()
        await engine.dispose()


app = FastAPI(
    title="Laboratory 1 Reports (Database-Direct)",
    version="1.0.0",
    openapi_tags=[
        {
            "name": "Лабораторная 1",
            "description": (
                "Посещаемость лекций по термину или фразе. "
                "Прямые запросы к Elasticsearch, MongoDB, PostgreSQL и Redis."
            ),
        }
    ],
    lifespan=lifespan,
)
install_common_handlers(app, service_name=SERVICE_NAME)


def _text_matches(text_value: str | None, term: str, mode: Literal["phrase", "words"]) -> bool:
    if not text_value:
        return False
    haystack = " ".join(text_value.casefold().split())
    if mode == "phrase":
        needle = " ".join(term.casefold().split())
        return bool(needle) and needle in haystack
    tokens = TOKEN_RE.findall(term.casefold())
    if not tokens:
        return term.casefold().strip() in haystack
    return all(token in haystack for token in tokens)


async def _fallback_search_lectures_pg_mongo(
    request: Request,
    term: str,
    mode: Literal["phrase", "words"],
    course_id: UUID | None,
) -> tuple[list[UUID], bool]:
    """Fallback when Elasticsearch is unavailable: scan PG annotations + MongoDB materials."""
    try:
        async with request.app.state.session_factory() as session:
            lec_stmt = select(Lecture).where(Lecture.lecture_type == "lecture")
            if course_id is not None:
                lec_stmt = lec_stmt.where(Lecture.course_id == course_id)
            lectures = list(await session.scalars(lec_stmt))
            if not lectures:
                return [], True
            lec_ids = [row.id for row in lectures]
            materials = list(
                await session.scalars(
                    select(LectureMaterial).where(
                        LectureMaterial.lecture_id.in_(lec_ids),
                        LectureMaterial.content_ref.is_not(None),
                    )
                )
            )
    except SQLAlchemyError as exc:
        raise dependency_error("postgresql", "PostgreSQL fallback search failed") from exc

    matched: set[UUID] = {
        row.id for row in lectures if _text_matches(row.annotation, term, mode)
    }

    mongo_ok = True
    if materials:
        try:
            mongo_docs = await request.app.state.mongo.get_many([m.id for m in materials])
            for mat in materials:
                doc = mongo_docs.get(str(mat.id), {})
                if _text_matches(doc.get("content_text"), term, mode):
                    matched.add(mat.lecture_id)
        except StorageUnavailable:
            logger.warning("MongoDB unavailable during Elasticsearch fallback; using PG annotations only")
            mongo_ok = False

    return sorted(matched), mongo_ok


async def _load_students_cache_aside(
    request: Request,
    group_ids: list[UUID],
    flow: FlowTracker,
) -> tuple[list[dict[str, Any]], bool]:
    """Fetch student IDs from PG, read cards from Redis cache-aside, fallback to PG."""
    with flow.step(
        source="postgresql",
        operation="select_student_ids_by_groups",
        rows_in=len(group_ids),
    ) as pg_ids_step:
        try:
            async with request.app.state.session_factory() as session:
                id_rows = list(
                    await session.scalars(
                        select(Student.id).where(Student.group_id.in_(group_ids))
                    )
                )
        except SQLAlchemyError as exc:
            raise dependency_error(
                "postgresql", "PostgreSQL students query failed"
            ) from exc
        pg_ids_step.set(rows_out=len(id_rows))

    if not id_rows:
        return [], True

    redis_store = request.app.state.redis
    with flow.step(
        source="redis",
        operation="mget_student_cards",
        populates=["items[].student"],
        rows_in=len(id_rows),
    ) as redis_step:
        if hasattr(redis_store, "get_many_by_ids_with_status"):
            cached, redis_ok = await redis_store.get_many_by_ids_with_status(id_rows)
        else:
            cached = await redis_store.get_many_by_ids(id_rows)
            redis_ok = True
        missing_ids = [sid for sid in id_rows if str(sid) not in cached]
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
        ) as pg_cards_step:
            try:
                async with request.app.state.session_factory() as session:
                    rows = list(
                        await session.scalars(
                            select(Student).where(Student.id.in_(missing_ids))
                        )
                    )
            except SQLAlchemyError as exc:
                raise dependency_error(
                    "postgresql", "PostgreSQL student card load failed"
                ) from exc
            fetched = [serialize_student(row) for row in rows]
            if redis_ok:
                await redis_store.set_many(fetched)
            for item in fetched:
                cached[str(item["id"])] = item
            pg_cards_step.set(
                rows_out=len(fetched),
                warmed_redis=redis_ok,
            )

    return [cached[str(sid)] for sid in id_rows if str(sid) in cached], redis_ok


@app.get(
    "/api/v1/reports/lowest-attendance",
    response_model=AttendanceReport,
    tags=["Лабораторная 1"],
    summary="10 студентов с наименьшей посещаемостью лекций",
    description=(
        "Находит лекции по термину или фразе через Elasticsearch, проверяет материалы "
        "в MongoDB, читает структурированные данные и партиционированную посещаемость "
        "из PostgreSQL и карточки студентов через Redis."
    ),
)
async def lowest_attendance(
    request: Request,
    response: Response,
    term: Annotated[str, Query(min_length=1, max_length=500)],
    date_from: Annotated[DMYDate, Query(description="Дата начала периода (ДД-ММ-ГГГГ)")],
    date_to: Annotated[DMYDate, Query(description="Дата окончания периода (ДД-ММ-ГГГГ)")],
    search_mode: Literal["phrase", "words"] = "words",
    department_id: UUID | None = None,
    specialty_id: UUID | None = None,
    group_id: UUID | None = None,
    course_id: UUID | None = None,
) -> AttendanceReport:
    if not term.strip() or date_from > date_to:
        raise HTTPException(
            422, "Term must not be blank and date_from must not exceed date_to"
        )
    timezone = os.getenv("REPORT_TIMEZONE", "Europe/Moscow")
    now = datetime.now(ZoneInfo(timezone))
    today = now.date()
    report = AttendanceReport(
        term=term,
        search_mode=search_mode,
        date_from=date_from,
        date_to=date_to,
        timezone=timezone,
        items=[],
    )
    end = min(date_to, today)
    if end < date_from:
        response.headers["X-Data-Sources"] = "none"
        return report

    sources_used: list[str] = []
    fallbacks: list[str] = []
    flow = FlowTracker(endpoint="lowest-attendance", service_name=SERVICE_NAME)

    # 1. Elasticsearch (primary) -> PostgreSQL + MongoDB (fallback)
    used_es = True
    matched_ids: list[str] = []
    with flow.step(
        source="elasticsearch",
        operation="search_all_lecture_ids",
        populates=["matched_lecture_ids"],
        term=term,
        search_mode=search_mode,
    ) as es_step:
        try:
            matched_ids = await request.app.state.elastic.search_all_lecture_ids(
                term, search_mode
            )
            sources_used.append("elasticsearch")
            es_step.set(rows_out=len(matched_ids))
        except StorageUnavailable:
            logger.warning(
                "Elasticsearch unavailable; falling back to PostgreSQL + MongoDB"
            )
            used_es = False
            es_step.set(status="fallback", fallback_to="postgresql+mongodb")

    if not used_es:
        with flow.step(
            source="postgresql+mongodb",
            operation="fallback_search_lectures",
            populates=["lecture_ids"],
            fallback_from="elasticsearch",
            term=term,
            search_mode=search_mode,
        ) as fb_step:
            lecture_ids, mongo_ok = await _fallback_search_lectures_pg_mongo(
                request, term, search_mode, course_id
            )
            sources_used.append("postgresql")
            if mongo_ok:
                sources_used.append("mongodb")
                fallbacks.append("elasticsearch->postgresql+mongodb")
            else:
                fallbacks.append("elasticsearch+mongodb->postgresql")
            fb_step.set(rows_out=len(lecture_ids), mongo_available=mongo_ok)

    if used_es:
        if not matched_ids:
            response.headers["X-Data-Sources"] = ",".join(sources_used)
            flow.finish(sources_used=sources_used, fallbacks=fallbacks, rows_out=0)
            return report
        matched_uuids = [UUID(item) for item in matched_ids]
        # 2. PostgreSQL: filter matched lectures (lecture_type='lecture', optional course_id)
        with flow.step(
            source="postgresql",
            operation="filter_lectures_and_material_refs",
            populates=["lecture_ids", "material_refs"],
            rows_in=len(matched_uuids),
            course_id=str(course_id) if course_id else None,
        ) as pg_lec_step:
            try:
                async with request.app.state.session_factory() as session:
                    lecture_stmt = select(Lecture.id).where(
                        Lecture.id.in_(matched_uuids),
                        Lecture.lecture_type == "lecture",
                    )
                    if course_id is not None:
                        lecture_stmt = lecture_stmt.where(
                            Lecture.course_id == course_id
                        )
                    lecture_ids = list(await session.scalars(lecture_stmt))
                    if not lecture_ids:
                        sources_used.append("postgresql")
                        pg_lec_step.set(rows_out=0)
                        response.headers["X-Data-Sources"] = ",".join(sources_used)
                        flow.finish(
                            sources_used=sources_used, fallbacks=fallbacks, rows_out=0
                        )
                        return report
                    material_rows = list(
                        await session.scalars(
                            select(LectureMaterial).where(
                                LectureMaterial.lecture_id.in_(lecture_ids),
                                LectureMaterial.content_ref.is_not(None),
                            )
                        )
                    )
            except SQLAlchemyError as exc:
                raise dependency_error(
                    "postgresql", "PostgreSQL lecture query failed"
                ) from exc
            sources_used.append("postgresql")
            pg_lec_step.set(
                rows_out=len(lecture_ids),
                material_refs=len(material_rows),
            )

        # 3. MongoDB: verify backing material documents referenced by content_ref
        if material_rows:
            with flow.step(
                source="mongodb",
                operation="verify_material_documents",
                rows_in=len(material_rows),
            ) as mongo_step:
                try:
                    mongo_docs = await request.app.state.mongo.get_many(
                        [row.id for row in material_rows]
                    )
                    sources_used.append("mongodb")
                    mongo_step.set(rows_out=len(mongo_docs))
                except StorageUnavailable:
                    logger.warning(
                        "MongoDB unavailable during material check; continuing with ES+PG"
                    )
                    fallbacks.append("mongodb->elasticsearch")
                    mongo_step.set(status="fallback", fallback_to="elasticsearch")

    if not lecture_ids:
        response.headers["X-Data-Sources"] = ",".join(dict.fromkeys(sources_used))
        if fallbacks:
            response.headers["X-Fallback"] = ",".join(fallbacks)
        flow.finish(sources_used=sources_used, fallbacks=fallbacks, rows_out=0)
        return report

    # 4. PostgreSQL: completed schedules within [date_from, end] and <= current time
    with flow.step(
        source="postgresql",
        operation="select_completed_schedules",
        populates=["items[].lecture_count"],
        rows_in=len(lecture_ids),
        date_from=date_from.isoformat(),
        date_to=end.isoformat(),
    ) as sched_step:
        try:
            async with request.app.state.session_factory() as session:
                schedule_stmt = select(Schedule).where(
                    Schedule.lecture_id.in_(lecture_ids),
                    Schedule.status == "completed",
                    Schedule.scheduled_date >= date_from,
                    Schedule.scheduled_date <= end,
                )
                if group_id is not None:
                    schedule_stmt = schedule_stmt.where(Schedule.group_id == group_id)
                raw_schedules = list(await session.scalars(schedule_stmt))
        except SQLAlchemyError as exc:
            raise dependency_error(
                "postgresql", "PostgreSQL schedule query failed"
            ) from exc

        now_naive_time = now.time().replace(tzinfo=None)
        schedules = [
            row
            for row in raw_schedules
            if row.scheduled_date < today
            or (row.scheduled_date == today and row.end_time <= now_naive_time)
        ]
        sched_step.set(rows_out=len(schedules), raw_rows=len(raw_schedules))

    if not schedules:
        response.headers["X-Data-Sources"] = ",".join(dict.fromkeys(sources_used))
        if fallbacks:
            response.headers["X-Fallback"] = ",".join(fallbacks)
        flow.finish(sources_used=sources_used, fallbacks=fallbacks, rows_out=0)
        return report

    # 5. PostgreSQL: groups filtered by optional department_id / specialty_id
    candidate_group_ids = sorted({row.group_id for row in schedules})
    with flow.step(
        source="postgresql",
        operation="select_student_groups",
        populates=["items[].group"],
        rows_in=len(candidate_group_ids),
    ) as grp_step:
        try:
            async with request.app.state.session_factory() as session:
                group_stmt = select(StudentGroup).where(
                    StudentGroup.id.in_(candidate_group_ids)
                )
                if department_id is not None:
                    group_stmt = group_stmt.where(
                        StudentGroup.department_id == department_id
                    )
                if specialty_id is not None:
                    group_stmt = group_stmt.where(
                        StudentGroup.specialty_id == specialty_id
                    )
                group_rows = list(await session.scalars(group_stmt))
        except SQLAlchemyError as exc:
            raise dependency_error(
                "postgresql", "PostgreSQL groups query failed"
            ) from exc
        grp_step.set(rows_out=len(group_rows))

    groups = {str(row.id): serialize_group(row) for row in group_rows}
    schedules = [row for row in schedules if str(row.group_id) in groups]
    if not schedules:
        response.headers["X-Data-Sources"] = ",".join(dict.fromkeys(sources_used))
        if fallbacks:
            response.headers["X-Fallback"] = ",".join(fallbacks)
        flow.finish(sources_used=sources_used, fallbacks=fallbacks, rows_out=0)
        return report

    # 6. Redis cache-aside (+ PostgreSQL fallback): load student cards
    students, redis_ok = await _load_students_cache_aside(
        request, [row.id for row in group_rows], flow
    )
    if redis_ok:
        sources_used.append("redis")
    else:
        fallbacks.append("redis->postgresql")

    if not students:
        response.headers["X-Data-Sources"] = ",".join(dict.fromkeys(sources_used))
        if fallbacks:
            response.headers["X-Fallback"] = ",".join(fallbacks)
        flow.finish(sources_used=sources_used, fallbacks=fallbacks, rows_out=0)
        return report

    schedule_by_group: dict[str, list[Schedule]] = defaultdict(list)
    schedule_weeks: dict[str, date] = {}
    for row in schedules:
        schedule_by_group[str(row.group_id)].append(row)
        schedule_weeks[str(row.id)] = row.scheduled_date - timedelta(
            days=row.scheduled_date.weekday()
        )

    # 7. PostgreSQL (weekly partitioned attendance with partition pruning)
    week_from = date_from - timedelta(days=date_from.weekday())
    week_to = end - timedelta(days=end.weekday())
    schedule_ids = [row.id for row in schedules]
    with flow.step(
        source="postgresql",
        operation="select_partitioned_attendance",
        populates=["items[].attended_count"],
        rows_in=len(schedule_ids),
        week_from=week_from.isoformat(),
        week_to=week_to.isoformat(),
    ) as att_step:
        try:
            async with request.app.state.session_factory() as session:
                attendance_rows = list(
                    await session.scalars(
                        select(Attendance).where(
                            and_(
                                Attendance.schedule_id.in_(schedule_ids),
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

    present: set[tuple[str, str, date]] = set()
    for row in attendance_rows:
        expected_week = schedule_weeks.get(str(row.schedule_id))
        if expected_week is None or row.week_start_date != expected_week:
            raise dependency_error(
                "postgresql", "Attendance week does not match the schedule"
            )
        if row.is_present:
            present.add((str(row.schedule_id), str(row.student_id), row.week_start_date))

    # 8. Exact rational ranking (Fraction) before rounding, tie-breaker by student UUID
    with flow.step(
        source="compute",
        operation="rank_lowest_attendance_top10",
        populates=[
            "items[].attendance_percent",
            "items[].attended_count",
            "items[].lecture_count",
        ],
        rows_in=len(students),
    ) as rank_step:
        ranked: list[tuple[Fraction, str, ReportItem]] = []
        for student in students:
            enrollment_date = parse_date_flex(student["enrollment_date"])
            relevant = [
                lesson
                for lesson in schedule_by_group.get(str(student["group_id"]), [])
                if lesson.scheduled_date >= enrollment_date
            ]
            if not relevant:
                continue
            attended = sum(
                (
                    str(lesson.id),
                    str(student["id"]),
                    schedule_weeks[str(lesson.id)],
                )
                in present
                for lesson in relevant
            )
            ratio = Fraction(attended, len(relevant))
            item = ReportItem(
                student=StudentCard.model_validate(student),
                group=GroupCard.model_validate(groups[str(student["group_id"])]),
                attendance_percent=round(float(ratio * 100), 2),
                attended_count=attended,
                lecture_count=len(relevant),
            )
            ranked.append((ratio, str(student["id"]), item))

        report.items = [
            item
            for _, _, item in sorted(ranked, key=lambda row: (row[0], row[1]))[:10]
        ]
        rank_step.set(rows_out=len(report.items), candidates=len(ranked))

    response.headers["X-Data-Sources"] = ",".join(dict.fromkeys(sources_used))
    if fallbacks:
        response.headers["X-Fallback"] = ",".join(fallbacks)
    flow.finish(
        sources_used=sources_used,
        fallbacks=fallbacks,
        rows_out=len(report.items),
        field_provenance={
            "lecture_selection": (
                "elasticsearch" if used_es else "postgresql.lectures+mongodb"
            ),
            "items[].student": (
                "redis (fallback: postgresql.students)"
                if redis_ok
                else "postgresql.students (redis fallback)"
            ),
            "items[].group": "postgresql.student_groups",
            "items[].lecture_count": "postgresql.schedule",
            "items[].attended_count": "postgresql.attendance (weekly partitions)",
            "items[].attendance_percent": "compute (Fraction)",
        },
    )
    return report


@app.get(
    "/api/v1/reports/lectures/{lecture_id}/materials",
    response_model=LectureMaterialsResponse,
    tags=["Лабораторная 1"],
    summary="Материалы лекции (PostgreSQL + MongoDB)",
    description=(
        "Объединяет структурированные метаданные материалов из PostgreSQL "
        "с полным текстом и metadata из MongoDB по content_ref."
    ),
)
async def lecture_materials(
    request: Request,
    response: Response,
    lecture_id: UUID,
) -> LectureMaterialsResponse:
    flow = FlowTracker(endpoint="lecture-materials", service_name=SERVICE_NAME)
    with flow.step(
        source="postgresql",
        operation="select_lecture_and_materials",
        populates=["items[].id", "items[].title", "items[].content_type", "items[].file_url"],
        lecture_id=str(lecture_id),
    ) as pg_step:
        try:
            async with request.app.state.session_factory() as session:
                lecture = await session.get(Lecture, lecture_id)
                if lecture is None:
                    raise HTTPException(404, "Lecture not found")
                rows = list(
                    await session.scalars(
                        select(LectureMaterial)
                        .where(LectureMaterial.lecture_id == lecture_id)
                        .order_by(LectureMaterial.created_at, LectureMaterial.id)
                    )
                )
        except HTTPException:
            raise
        except SQLAlchemyError as exc:
            raise dependency_error(
                "postgresql", "PostgreSQL materials query failed"
            ) from exc
        pg_step.set(rows_out=len(rows))

    with flow.step(
        source="mongodb",
        operation="get_many_material_contents",
        populates=["items[].content_text", "items[].metadata_json"],
        rows_in=len(rows),
    ) as mongo_step:
        try:
            mongo_docs = await request.app.state.mongo.get_many(
                [row.id for row in rows]
            )
        except StorageUnavailable as exc:
            raise dependency_error(exc.storage, str(exc)) from exc
        mongo_step.set(rows_out=len(mongo_docs))

    items = [
        MaterialItem.model_validate(serialize_material(row, mongo_docs.get(str(row.id))))
        for row in rows
    ]
    response.headers["X-Data-Sources"] = "postgresql,mongodb"
    flow.finish(
        sources_used=["postgresql", "mongodb"],
        rows_out=len(items),
        field_provenance={
            "items[].title,content_type,file_url": "postgresql.lecture_materials",
            "items[].content_text,metadata_json": "mongodb.lecture_material_contents",
        },
    )
    return LectureMaterialsResponse(lecture_id=lecture_id, items=items, total=len(items))


@app.get(
    "/api/v1/reports/students/by-card/{student_card_number}",
    response_model=StudentCard,
    tags=["Лабораторная 1"],
    summary="Карточка студента по номеру билета (Redis + PostgreSQL)",
    description=(
        "Читает карточку студента из Redis по ключу student:card:{student_card_number} "
        "с прогревом кэша из PostgreSQL. Возвращает X-Cache: HIT|MISS."
    ),
)
async def student_by_card(
    request: Request,
    response: Response,
    student_card_number: str,
) -> StudentCard:
    flow = FlowTracker(endpoint="student-by-card", service_name=SERVICE_NAME)
    with flow.step(
        source="redis",
        operation="get_student_by_card",
        populates=["student"],
        student_card_number=student_card_number,
    ) as redis_step:
        cached = await request.app.state.redis.get_by_card(student_card_number)
        redis_step.set(
            rows_out=1 if cached is not None else 0,
            cache="HIT" if cached is not None else "MISS",
        )

    if cached is not None:
        response.headers["X-Cache"] = "HIT"
        response.headers["X-Data-Sources"] = "redis"
        flow.finish(
            sources_used=["redis"],
            rows_out=1,
            field_provenance={"*": "redis (student:card:{card})"},
        )
        return StudentCard.model_validate(cached)

    with flow.step(
        source="postgresql",
        operation="select_student_by_card",
        populates=["student"],
        fallback_from="redis",
        student_card_number=student_card_number,
    ) as pg_step:
        try:
            async with request.app.state.session_factory() as session:
                row = await session.scalar(
                    select(Student).where(
                        Student.student_card_number == student_card_number
                    )
                )
        except SQLAlchemyError as exc:
            raise dependency_error(
                "postgresql", "PostgreSQL student lookup failed"
            ) from exc
        if row is None:
            pg_step.set(rows_out=0)
            raise HTTPException(404, "Student not found")
        serialized = serialize_student(row)
        pg_step.set(rows_out=1)

    with flow.step(
        source="redis",
        operation="warm_student_cache",
        rows_in=1,
    ) as warm_step:
        await request.app.state.redis.set_many([serialized])
        warm_step.set(rows_out=1)

    response.headers["X-Cache"] = "MISS"
    response.headers["X-Data-Sources"] = "postgresql"
    flow.finish(
        sources_used=["postgresql"],
        rows_out=1,
        field_provenance={"*": "postgresql.students (cache miss -> warmed redis)"},
    )
    return StudentCard.model_validate(serialized)


@app.get("/health", tags=["system"])
async def health(request: Request) -> dict[str, Any]:
    try:
        await check_postgres_health(request.app.state.session_factory)
    except SQLAlchemyError as exc:
        raise dependency_error("postgresql", "PostgreSQL is unavailable") from exc

    es_ok = True
    try:
        await request.app.state.elastic.ping()
    except StorageUnavailable:
        es_ok = False

    mongo_ok = True
    try:
        await request.app.state.mongo.ping()
    except StorageUnavailable:
        mongo_ok = False

    redis_ok = await request.app.state.redis.ping()
    overall = "ok" if (es_ok and mongo_ok and redis_ok) else "degraded"
    return {
        "status": overall,
        "postgresql": "ok",
        "elasticsearch": "ok" if es_ok else "degraded (fallback active)",
        "mongodb": "ok" if mongo_ok else "degraded",
        "redis": "ok" if redis_ok else "degraded (fallback active)",
    }
