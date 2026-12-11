from __future__ import annotations

import json
import logging
import os
from typing import Any
from uuid import UUID

from redis.asyncio import Redis
from redis.exceptions import RedisError

logger = logging.getLogger(__name__)


def student_card_key(student_card_number: str) -> str:
    return f"student:card:{student_card_number}"


def student_id_key(student_id: UUID | str) -> str:
    return f"student:id:{student_id}"


class RedisStudentCache:
    def __init__(self) -> None:
        self.enabled = os.getenv("REDIS_ENABLED", "true").lower() in {
            "1",
            "true",
            "yes",
        }
        self.ttl = max(1, int(os.getenv("STUDENT_CACHE_TTL_SECONDS", "86400")))
        self._client: Redis | None = None

    def client(self) -> Redis:
        if self._client is None:
            self._client = Redis(
                host=os.getenv("REDIS_HOST", "redis"),
                port=int(os.getenv("REDIS_PORT", "6379")),
                db=int(os.getenv("REDIS_DATABASE", "0")),
                password=os.getenv("REDIS_PASSWORD") or None,
                decode_responses=True,
                socket_connect_timeout=1.5,
                socket_timeout=1.5,
            )
        return self._client

    async def ping(self) -> bool:
        if not self.enabled:
            return False
        try:
            return bool(await self.client().ping())
        except RedisError:
            return False

    async def get_by_card(self, card_number: str) -> dict[str, Any] | None:
        if not self.enabled or not card_number:
            return None
        try:
            raw = await self.client().get(student_card_key(card_number))
            parsed = json.loads(raw) if raw is not None else None
            return parsed if isinstance(parsed, dict) else None
        except (RedisError, ValueError, TypeError):
            logger.warning("Redis cache read failed for card %s", card_number)
            return None

    async def get_many_by_ids(
        self, student_ids: list[UUID | str]
    ) -> dict[str, dict[str, Any]]:
        """Batch cache-aside lookup by student ID. Falls back silently on Redis errors."""
        found, _ = await self.get_many_by_ids_with_status(student_ids)
        return found

    async def get_many_by_ids_with_status(
        self, student_ids: list[UUID | str]
    ) -> tuple[dict[str, dict[str, Any]], bool]:
        """Return (found_map, redis_available) for observability of Redis fallback."""
        if not self.enabled or not student_ids:
            return {}, self.enabled
        keys = [student_id_key(sid) for sid in student_ids]
        try:
            values = await self.client().mget(keys)
            found: dict[str, dict[str, Any]] = {}
            for sid, raw in zip(student_ids, values, strict=False):
                if raw is None:
                    continue
                parsed = json.loads(raw)
                if isinstance(parsed, dict):
                    found[str(sid)] = parsed
            return found, True
        except (RedisError, ValueError, TypeError):
            logger.warning("Redis batch read failed; falling back to PostgreSQL")
            return {}, False

    async def set_many(self, students: list[dict[str, Any]]) -> None:
        """Warm both student:id:{id} and student:card:{card} keys in Redis."""
        if not self.enabled or not students:
            return
        try:
            pipe = self.client().pipeline(transaction=False)
            for student in students:
                payload = json.dumps(student, ensure_ascii=False)
                if sid := student.get("id"):
                    pipe.set(student_id_key(str(sid)), payload, ex=self.ttl)
                if card := student.get("student_card_number"):
                    pipe.set(student_card_key(str(card)), payload, ex=self.ttl)
            await pipe.execute()
        except (RedisError, ValueError, TypeError):
            logger.warning("Redis batch write failed")

    async def close(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None
