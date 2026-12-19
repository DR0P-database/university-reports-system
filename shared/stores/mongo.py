from __future__ import annotations

import os
from typing import Any
from urllib.parse import quote_plus
from uuid import UUID

from pymongo import AsyncMongoClient
from pymongo.asynchronous.collection import AsyncCollection

from shared.stores.exceptions import StorageUnavailable

MONGO_COLLECTION = "lecture_material_contents"
MONGO_HIERARCHY_COLLECTION = "university_hierarchies"


def build_mongo_uri() -> str:
    if uri := os.getenv("MONGODB_URI"):
        return uri
    user = quote_plus(os.getenv("MONGODB_USER", "academic_service"))
    password = quote_plus(
        os.getenv("MONGODB_PASSWORD", "academic-mongo-local-password")
    )
    host = os.getenv("MONGODB_HOST", "mongodb")
    port = os.getenv("MONGODB_PORT", "27017")
    auth_source = quote_plus(os.getenv("MONGODB_AUTH_SOURCE", "academic_content"))
    return f"mongodb://{user}:{password}@{host}:{port}/?authSource={auth_source}"


class MongoMaterialStore:
    def __init__(self) -> None:
        self.database_name = os.getenv("MONGODB_ACADEMIC_DB", "academic_content")
        self.client: AsyncMongoClient[dict[str, Any]] = AsyncMongoClient(
            build_mongo_uri(),
            serverSelectionTimeoutMS=int(
                os.getenv("MONGODB_SERVER_SELECTION_TIMEOUT_MS", "3000")
            ),
        )
        self.collection: AsyncCollection[dict[str, Any]] = self.client[
            self.database_name
        ][MONGO_COLLECTION]
        self.hierarchies: AsyncCollection[dict[str, Any]] = self.client[
            self.database_name
        ][MONGO_HIERARCHY_COLLECTION]

    def reference(self, material_id: UUID | str) -> str:
        return f"mongodb://{self.database_name}/{MONGO_COLLECTION}/{material_id}"

    async def ping(self) -> None:
        try:
            await self.client.admin.command("ping")
        except Exception as exc:
            raise StorageUnavailable("mongodb", "MongoDB is unavailable") from exc

    async def put(
        self,
        material_id: UUID | str,
        content_text: str | None,
        metadata: dict[str, Any],
    ) -> str | None:
        document: dict[str, Any] = {"_id": str(material_id)}
        if content_text is not None:
            document["content_text"] = content_text
        if metadata:
            document["metadata"] = metadata
        if len(document) == 1:
            await self.collection.delete_one({"_id": str(material_id)})
            return None
        await self.collection.replace_one(
            {"_id": str(material_id)}, document, upsert=True
        )
        return self.reference(material_id)

    async def get_many(
        self, material_ids: list[UUID | str]
    ) -> dict[str, dict[str, Any]]:
        if not material_ids:
            return {}
        try:
            result: dict[str, dict[str, Any]] = {}
            cursor = self.collection.find(
                {"_id": {"$in": [str(item_id) for item_id in material_ids]}}
            )
            async for document in cursor:
                result[str(document["_id"])] = document
            return result
        except Exception as exc:
            raise StorageUnavailable("mongodb", "MongoDB read failed") from exc

    async def count(self) -> int:
        try:
            return int(await self.collection.count_documents({}))
        except Exception as exc:
            raise StorageUnavailable("mongodb", "MongoDB count failed") from exc

    async def replace_university_hierarchies(
        self, documents: list[dict[str, Any]]
    ) -> None:
        try:
            await self.hierarchies.delete_many({})
            if documents:
                await self.hierarchies.insert_many(documents)
        except Exception as exc:
            raise StorageUnavailable("mongodb", "MongoDB hierarchy write failed") from exc

    async def list_university_hierarchies(self) -> list[dict[str, Any]]:
        try:
            return [doc async for doc in self.hierarchies.find({}).sort("name", 1)]
        except Exception as exc:
            raise StorageUnavailable("mongodb", "MongoDB hierarchy read failed") from exc

    async def count_university_hierarchies(self) -> int:
        try:
            return int(await self.hierarchies.count_documents({}))
        except Exception as exc:
            raise StorageUnavailable("mongodb", "MongoDB hierarchy count failed") from exc

    async def close(self) -> None:
        await self.client.close()
