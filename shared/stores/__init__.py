"""Direct storage clients for MongoDB, Elasticsearch, Neo4j, and Redis."""

from __future__ import annotations

from shared.stores.elastic import (
    INDEX_VERSION_SUFFIX,
    LECTURE_DOCUMENT_INDEX_PROPERTIES,
    LECTURE_INDEX_SETTINGS,
    RUSSIAN_ANALYZER,
    ElasticLectureStore,
)
from shared.stores.exceptions import StorageUnavailable
from shared.stores.mongo import MONGO_COLLECTION, MongoMaterialStore, build_mongo_uri
from shared.stores.neo4j import NEO4J_LABELS, Neo4jGraphStore
from shared.stores.redis import RedisStudentCache, student_card_key, student_id_key

__all__ = [
    "ElasticLectureStore",
    "INDEX_VERSION_SUFFIX",
    "LECTURE_DOCUMENT_INDEX_PROPERTIES",
    "LECTURE_INDEX_SETTINGS",
    "MONGO_COLLECTION",
    "MongoMaterialStore",
    "NEO4J_LABELS",
    "Neo4jGraphStore",
    "RUSSIAN_ANALYZER",
    "RedisStudentCache",
    "StorageUnavailable",
    "build_mongo_uri",
    "student_card_key",
    "student_id_key",
]
