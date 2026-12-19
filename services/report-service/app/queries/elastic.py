from __future__ import annotations

from uuid import UUID

from shared.stores import ElasticLectureStore


async def search_lecture_ids(
    elastic: ElasticLectureStore, query: str, match_mode: str
) -> list[UUID]:
    """Full-text search in Elasticsearch lectures_ru_v1."""
    return await elastic.search_all_lecture_ids(query, match_mode)
