from __future__ import annotations

from typing import Any

from pydantic import BaseModel

from shared.http_common import DMYDateOut


class HoursItem(BaseModel):
    student: dict[str, Any]
    course: dict[str, Any]
    planned_hours: int
    planned_hours_to_date: int
    attended_hours: int


class GroupHoursReport(BaseModel):
    group: dict[str, Any]
    as_of_date: DMYDateOut
    timezone: str
    academic_hours_per_lecture: int = 2
    items: list[HoursItem]


class GroupListResponse(BaseModel):
    items: list[dict[str, Any]]
    limit: int
    offset: int
    total: int
