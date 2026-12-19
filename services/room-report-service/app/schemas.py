from __future__ import annotations

from typing import Any

from pydantic import BaseModel

from shared.http_common import DMYDateOut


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
    first_date: DMYDateOut
    last_date: DMYDateOut


class ScheduledCourses(BaseModel):
    year: int
    items: list[ScheduledCourseItem]
