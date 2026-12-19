from __future__ import annotations

from datetime import date, datetime, time
from typing import Annotated, Any
from uuid import UUID, uuid4

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BeforeValidator, PlainSerializer, WithJsonSchema

from shared.models import (
    Lecture,
    LectureCourse,
    LectureMaterial,
    Schedule,
    Student,
    StudentGroup,
)
from shared.observability import (
    install_observability,
    reset_current_request_id,
    set_current_request_id,
)

REQUEST_ID_HEADER = "X-Request-ID"


def install_common_handlers(
    app: FastAPI, *, service_name: str | None = None
) -> None:
    """Register observability, request-id propagation, and uniform JSON error envelope."""
    if service_name is not None:
        install_observability(app, service_name)

    @app.middleware("http")
    async def request_id_middleware(request: Request, call_next: Any) -> Any:
        req_id = request.headers.get(REQUEST_ID_HEADER) or str(uuid4())
        request.state.request_id = req_id
        token = set_current_request_id(req_id)
        try:
            response = await call_next(request)
            response.headers[REQUEST_ID_HEADER] = req_id
            return response
        finally:
            reset_current_request_id(token)

    @app.exception_handler(HTTPException)
    async def http_error_handler(request: Request, exc: HTTPException) -> JSONResponse:
        detail = (
            exc.detail
            if isinstance(exc.detail, dict)
            else {"code": "HTTP_ERROR", "message": str(exc.detail), "details": {}}
        )
        req_id = getattr(request.state, "request_id", str(uuid4()))
        return JSONResponse(
            status_code=exc.status_code,
            content={"error": {**detail, "request_id": req_id}},
            headers=exc.headers,
        )

    @app.exception_handler(RequestValidationError)
    async def validation_error_handler(
        request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        req_id = getattr(request.state, "request_id", str(uuid4()))
        errors = [
            {
                "field": ".".join(str(part) for part in err.get("loc", [])),
                "message": err.get("msg", "Invalid value"),
            }
            for err in exc.errors()
        ]
        return JSONResponse(
            status_code=422,
            content={
                "error": {
                    "code": "VALIDATION_ERROR",
                    "message": "Request validation failed",
                    "details": {"errors": errors},
                    "request_id": req_id,
                }
            },
        )


def dependency_error(storage: str, message: str | None = None) -> HTTPException:
    return HTTPException(
        status_code=503,
        detail={
            "code": "DEPENDENCY_UNAVAILABLE",
            "message": message or f"{storage} data unavailable",
            "details": {"storage": storage},
        },
    )


DATE_FORMAT = "%d-%m-%Y"
DATETIME_FORMAT = "%d-%m-%Y %H:%M:%S"


def format_date(value: date) -> str:
    return value.strftime(DATE_FORMAT)


def format_datetime(value: datetime) -> str:
    return value.strftime(DATETIME_FORMAT)


def parse_dmy_date(value: Any) -> date:
    """Strictly parse DD-MM-YYYY date for API inputs."""
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        raw = value.strip()
        try:
            return datetime.strptime(raw, DATE_FORMAT).date()
        except ValueError as exc:
            raise ValueError("Дата должна быть в формате ДД-ММ-ГГГГ") from exc
    raise ValueError("Дата должна быть в формате ДД-ММ-ГГГГ")


def parse_date_flex(value: Any) -> date:
    """Parse date from DD-MM-YYYY or ISO YYYY-MM-DD (for internal storage/cache)."""
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        raw = value.strip()
        try:
            return datetime.strptime(raw, DATE_FORMAT).date()
        except ValueError:
            return date.fromisoformat(raw)
    raise ValueError("Invalid date value")


def parse_datetime_flex(value: Any) -> datetime:
    """Parse datetime from DD-MM-YYYY HH:MM:SS or ISO format (for internal storage/cache)."""
    if isinstance(value, datetime):
        return value
    if isinstance(value, str):
        raw = value.strip()
        for fmt in (DATETIME_FORMAT, "%d-%m-%Y %H:%M:%S%z"):
            try:
                return datetime.strptime(raw, fmt)
            except ValueError:
                continue
        return datetime.fromisoformat(raw)
    raise ValueError("Invalid datetime value")


DMYDate = Annotated[
    date,
    BeforeValidator(parse_dmy_date),
    PlainSerializer(format_date, return_type=str, when_used="json"),
    WithJsonSchema(
        {"type": "string", "pattern": r"^\d{2}-\d{2}-\d{4}$", "example": "01-09-2026"}
    ),
]

DMYDateOut = Annotated[
    date,
    BeforeValidator(parse_date_flex),
    PlainSerializer(format_date, return_type=str, when_used="json"),
    WithJsonSchema(
        {"type": "string", "pattern": r"^\d{2}-\d{2}-\d{4}$", "example": "01-09-2026"}
    ),
]

DMYDateTimeOut = Annotated[
    datetime,
    BeforeValidator(parse_datetime_flex),
    PlainSerializer(format_datetime, return_type=str, when_used="json"),
    WithJsonSchema({"type": "string", "example": "01-09-2026 09:00:00"}),
]


def _iso(value: Any) -> Any:
    if isinstance(value, datetime):
        return format_datetime(value)
    if isinstance(value, date):
        return format_date(value)
    if isinstance(value, time):
        return value.isoformat()
    if isinstance(value, UUID):
        return str(value)
    return value


def serialize_student(row: Student) -> dict[str, Any]:
    return {
        "id": str(row.id),
        "group_id": str(row.group_id),
        "first_name": row.first_name,
        "last_name": row.last_name,
        "patronymic": row.patronymic,
        "email": row.email,
        "phone": row.phone,
        "student_card_number": row.student_card_number,
        "enrollment_date": _iso(row.enrollment_date),
        "status": row.status,
        "created_at": _iso(row.created_at),
        "updated_at": _iso(row.updated_at),
    }


def serialize_group(row: StudentGroup) -> dict[str, Any]:
    return {
        "id": str(row.id),
        "specialty_id": str(row.specialty_id),
        "department_id": str(row.department_id),
        "name": row.name,
        "enrollment_year": row.enrollment_year,
        "curator": row.curator,
        "created_at": _iso(row.created_at),
        "updated_at": _iso(row.updated_at),
    }


def serialize_course(row: LectureCourse) -> dict[str, Any]:
    return {
        "id": str(row.id),
        "specialty_id": str(row.specialty_id),
        "department_id": str(row.department_id) if row.department_id is not None else None,
        "name": row.name,
        "description": row.description,
        "semester": row.semester,
        "total_hours": row.total_hours,
        "lecture_hours": row.lecture_hours,
        "practice_hours": row.practice_hours,
        "lab_hours": row.lab_hours,
        "created_at": _iso(row.created_at),
        "updated_at": _iso(row.updated_at),
    }


def serialize_lecture(row: Lecture) -> dict[str, Any]:
    return {
        "id": str(row.id),
        "course_id": str(row.course_id),
        "title": row.title,
        "annotation": row.annotation,
        "lecture_type": row.lecture_type,
        "order_number": row.order_number,
        "duration_minutes": row.duration_minutes,
        "requirements": row.requirements,
        "created_at": _iso(row.created_at),
        "updated_at": _iso(row.updated_at),
    }


def serialize_material(
    row: LectureMaterial, mongo_doc: dict[str, Any] | None = None
) -> dict[str, Any]:
    doc = mongo_doc or {}
    return {
        "id": str(row.id),
        "lecture_id": str(row.lecture_id),
        "content_type": row.content_type,
        "title": row.title,
        "file_url": row.file_url,
        "content_text": doc.get("content_text"),
        "metadata_json": doc.get("metadata", {}),
        "created_at": _iso(row.created_at),
        "updated_at": _iso(row.updated_at),
    }


def serialize_schedule(row: Schedule) -> dict[str, Any]:
    return {
        "id": str(row.id),
        "lecture_id": str(row.lecture_id),
        "group_id": str(row.group_id),
        "scheduled_date": _iso(row.scheduled_date),
        "week_start_date": _iso(row.week_start_date),
        "start_time": _iso(row.start_time),
        "end_time": _iso(row.end_time),
        "classroom": row.classroom,
        "teacher_name": row.teacher_name,
        "status": row.status,
        "created_at": _iso(row.created_at),
        "updated_at": _iso(row.updated_at),
    }
