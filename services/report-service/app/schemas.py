from __future__ import annotations

from typing import Any
from uuid import UUID

from pydantic import BaseModel

from shared.http_common import DMYDateOut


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
    created_at: str | None = None
    updated_at: str | None = None


class GroupCard(BaseModel):
    id: UUID
    specialty_id: UUID
    department_id: UUID
    name: str
    enrollment_year: int
    curator: str | None = None
    created_at: str | None = None
    updated_at: str | None = None


class ReportItem(BaseModel):
    student: StudentCard
    group: GroupCard
    total_lessons: int
    attended_lessons: int
    missed_lessons: int
    attendance_rate: float


class AttendanceReport(BaseModel):
    query: str
    match_mode: str
    date_from: DMYDateOut
    date_to: DMYDateOut
    matched_lecture_ids: list[UUID]
    items: list[ReportItem]


class MaterialItem(BaseModel):
    id: UUID
    lecture_id: UUID
    content_type: str
    title: str | None = None
    file_url: str | None = None
    content_ref: str | None = None
    content_text: str | None = None
    metadata: dict[str, Any] = {}
    created_at: str | None = None


class LectureMaterialsResponse(BaseModel):
    lecture: dict[str, Any]
    items: list[MaterialItem]
