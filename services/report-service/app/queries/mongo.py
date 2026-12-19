from __future__ import annotations

from typing import Any
from uuid import UUID

from shared.stores import MongoMaterialStore


async def get_material_contents(
    mongo: MongoMaterialStore, material_ids: list[UUID]
) -> dict[str, dict[str, Any]]:
    return await mongo.get_many(material_ids)


async def list_university_hierarchies(mongo: MongoMaterialStore) -> list[dict[str, Any]]:
    return await mongo.list_university_hierarchies()
