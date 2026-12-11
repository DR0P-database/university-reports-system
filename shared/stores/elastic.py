from __future__ import annotations

import asyncio
import os
from typing import Any, Literal

from elasticsearch import Elasticsearch
from elasticsearch.helpers import bulk

from shared.stores.exceptions import StorageUnavailable

RUSSIAN_ANALYZER = "lecture_russian"
INDEX_VERSION_SUFFIX = "_ru_v1"
LECTURE_DOCUMENT_INDEX_PROPERTIES: dict[str, dict[str, str]] = {
    "document_type": {"type": "keyword"},
    "lecture_id": {"type": "keyword"},
    "material_id": {"type": "keyword"},
    "content_type": {"type": "keyword"},
    "content": {"type": "text", "analyzer": RUSSIAN_ANALYZER},
}
LECTURE_INDEX_SETTINGS = {
    "analysis": {
        "analyzer": {
            RUSSIAN_ANALYZER: {
                "type": "custom",
                "tokenizer": "standard",
                "filter": ["lowercase", "lecture_russian_stemmer"],
            }
        },
        "filter": {
            "lecture_russian_stemmer": {"type": "stemmer", "language": "russian"}
        },
    }
}


class ElasticLectureStore:
    def __init__(self) -> None:
        base_index = os.getenv("ELASTICSEARCH_LECTURES_INDEX", "lectures")
        self.index_name = f"{base_index}{INDEX_VERSION_SUFFIX}"
        self.client = Elasticsearch(
            os.getenv("ELASTICSEARCH_URL", "http://elasticsearch:9200"),
            request_timeout=float(os.getenv("ELASTICSEARCH_TIMEOUT_SECONDS", "5")),
        )

    async def ensure_index(self) -> None:
        try:
            exists = await asyncio.to_thread(
                self.client.indices.exists, index=self.index_name
            )
            if exists:
                mapping = await asyncio.to_thread(
                    self.client.indices.get_mapping, index=self.index_name
                )
                current_properties = (
                    mapping.get(self.index_name, {})
                    .get("mappings", {})
                    .get("properties", {})
                )
                if current_properties == LECTURE_DOCUMENT_INDEX_PROPERTIES:
                    return
                raise StorageUnavailable(
                    "elasticsearch",
                    f"Unexpected mapping for index {self.index_name}; rebuild is required",
                )
            await asyncio.to_thread(
                self.client.indices.create,
                index=self.index_name,
                settings=LECTURE_INDEX_SETTINGS,
                mappings={
                    "dynamic": "strict",
                    "properties": LECTURE_DOCUMENT_INDEX_PROPERTIES,
                },
            )
        except StorageUnavailable:
            raise
        except Exception as exc:
            raise StorageUnavailable(
                "elasticsearch", "Elasticsearch index initialization failed"
            ) from exc

    async def rebuild_documents(
        self, documents: list[tuple[str, dict[str, Any]]]
    ) -> None:
        await self.ensure_index()
        await asyncio.to_thread(
            self.client.delete_by_query,
            index=self.index_name,
            query={"match_all": {}},
            conflicts="proceed",
            refresh=False,
        )
        if documents:
            actions = [
                {
                    "_op_type": "index",
                    "_index": self.index_name,
                    "_id": document_id,
                    "_source": document,
                }
                for document_id, document in documents
            ]
            await asyncio.to_thread(bulk, self.client, actions, refresh=False)
        await asyncio.to_thread(self.client.indices.refresh, index=self.index_name)

    async def search_all_lecture_ids(
        self,
        query: str,
        mode: Literal["phrase", "words"],
        page_size: int = 200,
    ) -> list[str]:
        """Collect all unique lecture IDs using composite aggregation pagination."""
        match = (
            {"match_phrase": {"content": {"query": query}}}
            if mode == "phrase"
            else {"match": {"content": {"query": query, "operator": "and"}}}
        )
        ids: set[str] = set()
        after: str | None = None
        try:
            await self.ensure_index()
            while True:
                composite: dict[str, Any] = {
                    "size": page_size,
                    "sources": [{"lecture_id": {"terms": {"field": "lecture_id"}}}],
                }
                if after is not None:
                    composite["after"] = {"lecture_id": after}
                response = await asyncio.to_thread(
                    self.client.search,
                    index=self.index_name,
                    size=0,
                    query=match,
                    aggs={"lectures": {"composite": composite}},
                )
                aggregation = response["aggregations"]["lectures"]
                buckets = aggregation.get("buckets", [])
                for bucket in buckets:
                    ids.add(str(bucket["key"]["lecture_id"]))
                next_after = aggregation.get("after_key", {}).get("lecture_id")
                if not next_after or not buckets or next_after == after:
                    return sorted(ids)
                after = str(next_after)
        except StorageUnavailable:
            raise
        except Exception as exc:
            raise StorageUnavailable(
                "elasticsearch", "Elasticsearch lecture search failed"
            ) from exc

    async def count(self) -> int:
        try:
            await self.ensure_index()
            response = await asyncio.to_thread(
                self.client.count, index=self.index_name
            )
            return int(response["count"])
        except StorageUnavailable:
            raise
        except Exception as exc:
            raise StorageUnavailable(
                "elasticsearch", "Elasticsearch count failed"
            ) from exc

    async def ping(self) -> None:
        try:
            ok = await asyncio.to_thread(self.client.ping)
            if not ok:
                raise StorageUnavailable("elasticsearch", "Elasticsearch ping failed")
        except StorageUnavailable:
            raise
        except Exception as exc:
            raise StorageUnavailable(
                "elasticsearch", "Elasticsearch is unavailable"
            ) from exc

    async def close(self) -> None:
        await asyncio.to_thread(self.client.close)
