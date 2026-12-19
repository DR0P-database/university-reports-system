from __future__ import annotations

import asyncio
import math
import os
import sys
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from typing import Any
from uuid import UUID, uuid5

from sqlalchemy import func, select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert

from shared.db import create_engine_and_sessionmaker
from shared.http_common import serialize_student
from shared.models import (
    Attendance,
    Department,
    DepartmentSpecialty,
    Institute,
    Lecture,
    LectureCourse,
    LectureMaterial,
    Schedule,
    Specialty,
    Student,
    StudentGroup,
    University,
)
from shared.stores import (
    ElasticLectureStore,
    MongoMaterialStore,
    Neo4jGraphStore,
    RedisStudentCache,
)

SEED_NAMESPACE = UUID("6ba7b810-9dad-11d1-80b4-00c04fd430c8")

FIRST_NAMES = (
    "Александр",
    "Анна",
    "Максим",
    "Мария",
    "Иван",
    "София",
    "Дмитрий",
    "Екатерина",
    "Михаил",
    "Полина",
    "Артём",
    "Дарья",
    "Никита",
    "Виктория",
    "Егор",
    "Алина",
    "Кирилл",
    "Ксения",
    "Илья",
    "Валерия",
)

LAST_NAMES = (
    "Иванов",
    "Смирнов",
    "Кузнецов",
    "Попов",
    "Васильев",
    "Петров",
    "Соколов",
    "Михайлов",
    "Новиков",
    "Фёдоров",
    "Морозов",
    "Волков",
    "Алексеев",
    "Лебедев",
    "Семёнов",
    "Егоров",
    "Павлов",
    "Козлов",
    "Степанов",
    "Николаев",
)

PATRONYMICS = (
    "Александрович",
    "Алексеевич",
    "Андреевич",
    "Викторович",
    "Дмитриевич",
    "Иванович",
    "Максимович",
    "Михайлович",
    "Николаевич",
    "Сергеевич",
)

GROUP_PREFIXES = ("БСБО", "БАСО", "БИСО", "ББПО")

_TRANSLIT_MAP = {
    "а": "a",
    "б": "b",
    "в": "v",
    "г": "g",
    "д": "d",
    "е": "e",
    "ё": "e",
    "ж": "zh",
    "з": "z",
    "и": "i",
    "й": "y",
    "к": "k",
    "л": "l",
    "м": "m",
    "н": "n",
    "о": "o",
    "п": "p",
    "р": "r",
    "с": "s",
    "т": "t",
    "у": "u",
    "ф": "f",
    "х": "kh",
    "ц": "ts",
    "ч": "ch",
    "ш": "sh",
    "щ": "shch",
    "ъ": "",
    "ы": "y",
    "ь": "",
    "э": "e",
    "ю": "yu",
    "я": "ya",
}


def transliterate_ru(text: str) -> str:
    return "".join(_TRANSLIT_MAP.get(ch, ch) for ch in text.lower())


def build_student_email(
    last_name: str,
    first_name: str,
    patronymic: str,
    email_counts: dict[str, int],
) -> str:
    last_lat = transliterate_ru(last_name)
    first_init = transliterate_ru(first_name[0])[:1]
    patr_init = transliterate_ru(patronymic[0])[:1]
    base_local = f"{last_lat}.{first_init}.{patr_init}"
    count = email_counts.get(base_local, 0) + 1
    email_counts[base_local] = count
    local_part = base_local if count == 1 else f"{base_local}{count}"
    return f"{local_part}@edu.mirea.ru"


@dataclass(frozen=True)
class LessonTopic:
    title: str
    keywords: tuple[str, ...]
    theory: str
    example: str
    exercise: str


LESSON_TOPICS = (
    LessonTopic(
        title="Архитектура информационных систем",
        keywords=("архитектура", "компонент", "интерфейс", "связность"),
        theory=(
            "Архитектура описывает систему через её компоненты, ответственность "
            "каждого компонента и правила взаимодействия между ними. Хорошая "
            "декомпозиция уменьшает связность, делает зависимости явными и позволяет "
            "изменять одну часть системы без каскадной переработки остальных."
        ),
        example=(
            "Учебную платформу можно разделить на единый источник истины в PostgreSQL "
            "и специализированные проекции в MongoDB, Elasticsearch, Neo4j и Redis. "
            "Сервисы отчётов обращаются напрямую к нужным хранилищам."
        ),
        exercise=(
            "Опишите границы ответственности каждого хранилища в системе отчётов "
            "и нарисуйте направления потоков чтения и синхронизации данных."
        ),
    ),
    LessonTopic(
        title="Моделирование данных и нормализация",
        keywords=("модель данных", "нормализация", "ключ", "ограничение"),
        theory=(
            "Модель данных фиксирует сущности, их атрибуты, идентификаторы и инварианты. "
            "Нормализация устраняет повторяющиеся факты и аномалии обновления. Первичный "
            "ключ однозначно определяет запись, внешний ключ поддерживает ссылочную целостность, "
            "а CHECK и UNIQUE превращают бизнес-правила в проверяемые ограничения."
        ),
        example=(
            "Название специальности не копируется в каждую группу. Группа хранит "
            "внешний ключ specialty_id на таблицу specialties в единой базе PostgreSQL. "
            "Так переименование выполняется один раз и не создаёт противоречий."
        ),
        exercise=(
            "Найдите функциональные зависимости в наборе данных о студентах и группах, "
            "предложите таблицы в третьей нормальной форме и перечислите ограничения."
        ),
    ),
    LessonTopic(
        title="Транзакции и конкурентный доступ",
        keywords=("транзакция", "атомарность", "изоляция", "идемпотентность"),
        theory=(
            "Транзакция объединяет изменения, которые должны быть применены атомарно. "
            "Уровень изоляции определяет, какие промежуточные состояния видят параллельные "
            "операции. В полиглотной архитектуре особенно важны идемпотентные генерация "
            "и пересборка проекций из источника истины."
        ),
        example=(
            "Повторная запись отметки посещаемости с одинаковыми schedule_id, student_id "
            "и week_start_date обновляет одну строку благодаря уникальному ограничению "
            "внутри недельной партиции."
        ),
        exercise=(
            "Смоделируйте два конкурентных обновления посещаемости, определите точку "
            "конфликта и предложите идемпотентный upsert с уникальным ключом."
        ),
    ),
    LessonTopic(
        title="REST API и контракты отчётов",
        keywords=("REST", "HTTP", "контракт", "валидация"),
        theory=(
            "REST-контракт задаёт ресурсы, методы, структуры запросов и семантику кодов "
            "ответа. Валидация параметров выполняется на границе сервиса отчётов. "
            "Ответ 404 означает отсутствующую сущность, 422 — неверные параметры, "
            "503 — недоступность необходимого хранилища."
        ),
        example=(
            "Gateway проверяет JWT и маршрутизирует запросы /api/v1/reports/* к "
            "контейнерам отчётов, передавая X-Request-ID и объединяя их OpenAPI."
        ),
        exercise=(
            "Составьте запросы к трём сервисам отчётов и перечислите ожидаемые "
            "HTTP-коды для успешного сценария и основных классов ошибок."
        ),
    ),
    LessonTopic(
        title="Индексы и производительность запросов",
        keywords=("индекс", "селективность", "план запроса", "полнотекстовый поиск"),
        theory=(
            "Индекс ускоряет поиск ценой дополнительного места и стоимости обновления. "
            "Реляционные индексы и партиционирование по неделям обслуживают точные "
            "фильтры и связи, граф Neo4j ускоряет многоуровневые обходы, "
            "а Elasticsearch хранит подготовленный русский полнотекстовый индекс."
        ),
        example=(
            "Для поиска фразы в конспектах каждый материал и аннотация лекции "
            "создают отдельный документ Elasticsearch с русским стеммером "
            "lecture_russian без удаления стоп-слов."
        ),
        exercise=(
            "Предложите индексы для фильтрации расписания по группе и диапазону дат, "
            "затем сравните их назначение с полнотекстовым индексом лекций."
        ),
    ),
    LessonTopic(
        title="Надёжность и наблюдаемость",
        keywords=("надёжность", "healthcheck", "correlation_id", "метрика"),
        theory=(
            "Наблюдаемая система позволяет связать пользовательский запрос с логами, "
            "метриками и обращениями к хранилищам. Healthcheck показывает готовность "
            "контейнера, correlation_id объединяет события одного запроса, а таймауты "
            "защищают от каскадного зависания."
        ),
        example=(
            "Gateway присваивает X-Request-ID и передаёт его сервису отчётов. Если "
            "хранилище недоступно, клиент получает 503 с тем же идентификатором."
        ),
        exercise=(
            "Опишите проверку готовности report-service и диагностику отказа "
            "PostgreSQL, MongoDB, Elasticsearch и Redis."
        ),
    ),
)


def deterministic_id(key: str) -> UUID:
    return uuid5(SEED_NAMESPACE, key)


def lecture_requirements(order_number: int) -> str | None:
    if order_number == 1:
        return "Проектор, экран, компьютер преподавателя"
    if order_number == 4:
        return "Компьютеры для каждого слушателя, доступ в Интернет"
    return None


def lecture_material_payloads(
    lecture_id: UUID,
    lecture_title: str,
    lecture_type: str,
    order_number: int,
    duration_minutes: int,
) -> list[dict[str, Any]]:
    topic = LESSON_TOPICS[(order_number - 1) % len(LESSON_TOPICS)]
    lesson_kind = "лекция" if lecture_type == "lecture" else "практика"
    keywords = ", ".join(topic.keywords)

    notes = f"""# {topic.title}

Занятие: {lecture_title}
Формат: {lesson_kind}, {duration_minutes} минут.

## Цели

После занятия студент должен уметь объяснить тему «{topic.title}», корректно
использовать понятия {keywords}, разобрать типовой пример и обосновать выбранное
решение с учётом ограничений системы.

## Основные понятия

{topic.theory}

Ключевые термины занятия: {keywords}.

## Разбор примера

{topic.example}
""".strip()

    exercise = f"""# Практическая работа: {topic.title}

Связанное занятие: {lecture_title}.

## Постановка задачи

{topic.exercise}

Используйте термины: {keywords}.
""".strip()

    common_metadata = {
        "source": "data-seeder",
        "schema_version": 2,
        "language": "ru",
        "format": "markdown",
        "topic": topic.title,
        "keywords": list(topic.keywords),
        "lecture_type": lecture_type,
    }
    return [
        {
            "material_number": 1,
            "id": deterministic_id(f"material:{lecture_id}:1"),
            "content_type": "text",
            "title": f"{lecture_title} — конспект",
            "content_text": notes,
            "metadata": {
                **common_metadata,
                "material_number": 1,
                "estimated_reading_minutes": 8,
            },
        },
        {
            "material_number": 2,
            "id": deterministic_id(f"material:{lecture_id}:2"),
            "content_type": "exercise",
            "title": f"{lecture_title} — практическое задание",
            "content_text": exercise,
            "metadata": {
                **common_metadata,
                "material_number": 2,
                "estimated_reading_minutes": 5,
            },
        },
    ]


@dataclass(frozen=True)
class SeedConfig:
    student_count: int
    university_count: int
    group_size: int
    week_count: int
    start_date: date

    @classmethod
    def from_env(cls) -> SeedConfig:
        config = cls(
            student_count=int(os.getenv("SEED_STUDENT_COUNT", "1000")),
            university_count=int(os.getenv("SEED_UNIVERSITY_COUNT", "2")),
            group_size=int(os.getenv("SEED_GROUP_SIZE", "30")),
            week_count=int(os.getenv("SEED_WEEK_COUNT", "4")),
            start_date=date.fromisoformat(os.getenv("SEED_START_DATE", "2026-09-07")),
        )
        if config.student_count < config.university_count:
            raise ValueError("SEED_STUDENT_COUNT must be >= SEED_UNIVERSITY_COUNT")
        if config.group_size < 1 or config.group_size > 100:
            raise ValueError("SEED_GROUP_SIZE must be between 1 and 100")
        if config.week_count < 1:
            raise ValueError("SEED_WEEK_COUNT must be positive")
        if config.start_date.isoweekday() != 1:
            raise ValueError("SEED_START_DATE must be a Monday")
        return config

    def students_per_university(self, university_index: int) -> int:
        base, remainder = divmod(self.student_count, self.university_count)
        return base + (1 if university_index < remainder else 0)

    @property
    def expected_group_count(self) -> int:
        return sum(
            math.ceil(self.students_per_university(index) / self.group_size)
            for index in range(self.university_count)
        )

    @property
    def expected_schedule_count(self) -> int:
        return self.expected_group_count * self.week_count * 3

    @property
    def expected_attendance_count(self) -> int:
        return self.student_count * self.week_count

    @property
    def expected_graph_node_count(self) -> int:
        return (
            self.university_count * 11
            + self.expected_group_count
            + self.student_count
            + self.expected_schedule_count
        )

    @property
    def expected_graph_relationship_count(self) -> int:
        return (
            self.university_count * 10
            + self.expected_group_count * 2
            + self.student_count
            + self.expected_schedule_count
        )


def _iso(value: Any) -> Any:
    if isinstance(value, (date, datetime, time)):
        return value.isoformat()
    if isinstance(value, UUID):
        return str(value)
    return value


class UnifiedDataSeeder:
    def __init__(self, config: SeedConfig) -> None:
        self.config = config
        self.engine, self.session_factory = create_engine_and_sessionmaker()
        self.mongo = MongoMaterialStore()
        self.elastic = ElasticLectureStore()
        self.neo4j = Neo4jGraphStore()
        self.redis = RedisStudentCache()

    async def close(self) -> None:
        await self.redis.close()
        await self.neo4j.close()
        await self.elastic.close()
        await self.mongo.close()
        await self.engine.dispose()

    async def wait_for_storages(self) -> None:
        for attempt in range(30):
            try:
                async with self.session_factory() as session:
                    await session.execute(text("SELECT 1"))
                await self.mongo.ping()
                await self.elastic.ping()
                await self.neo4j.ping()
                await self.redis.ping()
                return
            except Exception as exc:
                if attempt == 29:
                    raise RuntimeError(f"Storages not ready: {exc}") from exc
                await asyncio.sleep(1)

    async def seed_postgres_and_mongo(self) -> None:
        """Idempotently populate PostgreSQL (Source of Truth) and MongoDB material texts."""
        now = datetime.now(UTC)
        specialties_meta: list[tuple[int, UUID, UUID, str]] = []
        lecture_ids_by_specialty: dict[UUID, list[UUID]] = {}
        mongo_writes: list[tuple[UUID, str, dict[str, Any]]] = []

        async with self.session_factory() as session:
            # 1. Academic hierarchy + courses + lectures + materials
            for u_idx in range(self.config.university_count):
                u_num = u_idx + 1
                u_key = f"SEED-U{u_num}"
                u_id = deterministic_id(f"university:{u_key}")
                await session.execute(
                    pg_insert(University)
                    .values(
                        id=u_id,
                        name=f"[SEED] Университет {u_num}",
                        short_name=u_key,
                        address=f"Учебная улица, {u_num}",
                        website=f"https://seed-u{u_num}.example.edu",
                        founded_year=1950 + u_num,
                        created_at=now,
                        updated_at=now,
                    )
                    .on_conflict_do_nothing(index_elements=[University.id])
                )

                for i_idx in range(2):
                    i_num = i_idx + 1
                    i_key = f"SEED-U{u_num}-I{i_num}"
                    i_id = deterministic_id(f"institute:{i_key}")
                    await session.execute(
                        pg_insert(Institute)
                        .values(
                            id=i_id,
                            university_id=u_id,
                            name=f"[SEED] Институт {u_num}.{i_num}",
                            short_name=i_key,
                            dean=f"Декан {u_num}.{i_num}",
                            created_at=now,
                            updated_at=now,
                        )
                        .on_conflict_do_nothing(index_elements=[Institute.id])
                    )

                    inst_dept_ids: list[UUID] = []
                    for d_idx in range(2):
                        d_num = d_idx + 1
                        d_key = f"SEED-U{u_num}-I{i_num}-D{d_num}"
                        d_id = deterministic_id(f"department:{d_key}")
                        inst_dept_ids.append(d_id)
                        await session.execute(
                            pg_insert(Department)
                            .values(
                                id=d_id,
                                institute_id=i_id,
                                name=f"[SEED] Кафедра {u_num}.{i_num}.{d_num}",
                                short_name=d_key,
                                head=f"Заведующий {d_key}",
                                room=f"{i_num}{d_num}0",
                                created_at=now,
                                updated_at=now,
                            )
                            .on_conflict_do_nothing(index_elements=[Department.id])
                        )

                    for d_idx in range(2):
                        d_id = inst_dept_ids[d_idx]
                        other_d_id = inst_dept_ids[1 - d_idx]

                        s_num = i_idx * 2 + d_idx + 1
                        s_code = f"SEED-U{u_num}-S{s_num}"
                        s_id = deterministic_id(f"specialty:{s_code}")
                        await session.execute(
                            pg_insert(Specialty)
                            .values(
                                id=s_id,
                                name=f"[SEED] Специальность {u_num}.{s_num}",
                                code=s_code,
                                degree_level="bachelor",
                                duration_years=4,
                                created_at=now,
                                updated_at=now,
                            )
                            .on_conflict_do_nothing(index_elements=[Specialty.code])
                        )
                        actual_s_id = await session.scalar(
                            select(Specialty.id).where(Specialty.code == s_code)
                        )
                        assert actual_s_id is not None

                        await session.execute(
                            pg_insert(DepartmentSpecialty)
                            .values(
                                department_id=d_id,
                                specialty_id=actual_s_id,
                                is_primary=True,
                                created_at=now,
                            )
                            .on_conflict_do_nothing(
                                index_elements=[
                                    DepartmentSpecialty.department_id,
                                    DepartmentSpecialty.specialty_id,
                                ]
                            )
                        )

                        specialties_meta.append((u_idx, actual_s_id, d_id, s_code))
                        spec_lecture_ids: list[UUID] = []

                        for c_idx in range(2):
                            c_num = c_idx + 1
                            c_name = f"[SEED] {s_code} курс {c_num}"
                            c_id = deterministic_id(f"course:{c_name}")
                            course_dept_id = d_id if c_idx == 0 else other_d_id
                            await session.execute(
                                pg_insert(LectureCourse)
                                .values(
                                    id=c_id,
                                    specialty_id=actual_s_id,
                                    department_id=course_dept_id,
                                    name=c_name,
                                    description="Автоматически сгенерированный учебный курс",
                                    semester=c_num,
                                    total_hours=72,
                                    lecture_hours=36,
                                    practice_hours=18,
                                    lab_hours=18,
                                    created_at=now,
                                    updated_at=now,
                                )
                                .on_conflict_do_update(
                                    index_elements=[LectureCourse.id],
                                    set_={
                                        "department_id": course_dept_id,
                                        "updated_at": now,
                                    },
                                )
                            )

                            for l_idx in range(6):
                                order_num = l_idx + 1
                                l_type = "lecture" if l_idx < 3 else "practice"
                                l_title = f"{c_name}, занятие {order_num}"
                                l_id = deterministic_id(f"lecture:{c_id}:{order_num}")
                                await session.execute(
                                    pg_insert(Lecture)
                                    .values(
                                        id=l_id,
                                        course_id=c_id,
                                        title=l_title,
                                        annotation="Автоматически сгенерированная лекция",
                                        lecture_type=l_type,
                                        order_number=order_num,
                                        duration_minutes=90,
                                        requirements=lecture_requirements(order_num),
                                        created_at=now,
                                        updated_at=now,
                                    )
                                    .on_conflict_do_update(
                                        index_elements=[
                                            Lecture.course_id,
                                            Lecture.order_number,
                                        ],
                                        set_={
                                            "requirements": lecture_requirements(
                                                order_num
                                            ),
                                            "updated_at": now,
                                        },
                                    )
                                )
                                actual_l_id = await session.scalar(
                                    select(Lecture.id).where(
                                        Lecture.course_id == c_id,
                                        Lecture.order_number == order_num,
                                    )
                                )
                                assert actual_l_id is not None
                                spec_lecture_ids.append(actual_l_id)

                                for mat in lecture_material_payloads(
                                    actual_l_id, l_title, l_type, order_num, 90
                                ):
                                    mat_id: UUID = mat["id"]
                                    content_ref = self.mongo.reference(mat_id)
                                    await session.execute(
                                        pg_insert(LectureMaterial)
                                        .values(
                                            id=mat_id,
                                            lecture_id=actual_l_id,
                                            content_type=mat["content_type"],
                                            title=mat["title"],
                                            file_url=None,
                                            content_ref=content_ref,
                                            created_at=now,
                                            updated_at=now,
                                        )
                                        .on_conflict_do_update(
                                            index_elements=[LectureMaterial.id],
                                            set_={
                                                "title": mat["title"],
                                                "content_ref": content_ref,
                                                "updated_at": now,
                                            },
                                        )
                                    )
                                    mongo_writes.append(
                                        (mat_id, mat["content_text"], mat["metadata"])
                                    )

                        lecture_ids_by_specialty[actual_s_id] = spec_lecture_ids

            # 2. Student groups
            specs_by_u: dict[int, list[tuple[UUID, UUID]]] = {}
            for u_idx, s_id, d_id, _ in specialties_meta:
                specs_by_u.setdefault(u_idx, []).append((s_id, d_id))

            groups_meta: list[tuple[int, int, UUID, UUID, int]] = []
            for u_idx in range(self.config.university_count):
                u_students = self.config.students_per_university(u_idx)
                g_count = math.ceil(u_students / self.config.group_size)
                u_specs = specs_by_u[u_idx]
                enrollment_year = 2023 + (u_idx % 4)
                year_short = enrollment_year % 100
                for g_idx in range(g_count):
                    s_id, d_id = u_specs[g_idx % len(u_specs)]
                    prefix = GROUP_PREFIXES[g_idx % len(GROUP_PREFIXES)]
                    group_no = (g_idx // len(GROUP_PREFIXES)) + 1 + (u_idx // 4) * 20
                    g_name = f"{prefix}-{group_no:02d}-{year_short:02d}"
                    g_id = deterministic_id(f"group:{g_name}")
                    await session.execute(
                        pg_insert(StudentGroup)
                        .values(
                            id=g_id,
                            specialty_id=s_id,
                            department_id=d_id,
                            name=g_name,
                            enrollment_year=enrollment_year,
                            curator=f"Куратор {g_name}",
                            created_at=now,
                            updated_at=now,
                        )
                        .on_conflict_do_nothing(index_elements=[StudentGroup.name])
                    )
                    actual_g_id = await session.scalar(
                        select(StudentGroup.id).where(StudentGroup.name == g_name)
                    )
                    assert actual_g_id is not None
                    groups_meta.append((u_idx, g_idx, actual_g_id, s_id, enrollment_year))

            # 3. Students
            students_by_group: dict[UUID, list[tuple[UUID, int]]] = {}
            email_counts: dict[str, int] = {}
            student_num = 0
            for u_idx, g_idx, g_id, _, enrollment_year in groups_meta:
                u_students = self.config.students_per_university(u_idx)
                first_student = g_idx * self.config.group_size
                count_in_group = min(
                    self.config.group_size, u_students - first_student
                )
                students_by_group[g_id] = []
                year_short = enrollment_year % 100
                for _ in range(count_in_group):
                    student_num += 1
                    first_name = FIRST_NAMES[(student_num - 1) % len(FIRST_NAMES)]
                    last_name = LAST_NAMES[
                        ((student_num - 1) // len(FIRST_NAMES)) % len(LAST_NAMES)
                    ]
                    patronymic = PATRONYMICS[
                        ((student_num - 1) // (len(FIRST_NAMES) * len(LAST_NAMES)))
                        % len(PATRONYMICS)
                    ]
                    email = build_student_email(
                        last_name, first_name, patronymic, email_counts
                    )
                    card = f"{year_short:02d}Б{student_num:04d}"
                    st_id = deterministic_id(f"student:{email}")
                    await session.execute(
                        pg_insert(Student)
                        .values(
                            id=st_id,
                            group_id=g_id,
                            first_name=first_name,
                            last_name=last_name,
                            patronymic=patronymic,
                            email=email,
                            phone=f"+7999{student_num:07d}",
                            student_card_number=card,
                            enrollment_date=date(enrollment_year, 9, 1),
                            status="active",
                            created_at=now,
                            updated_at=now,
                        )
                        .on_conflict_do_nothing(index_elements=[Student.email])
                    )
                    actual_st_id = await session.scalar(
                        select(Student.id).where(Student.email == email)
                    )
                    assert actual_st_id is not None
                    students_by_group[g_id].append((actual_st_id, student_num))

            # 4. Schedule + ensure weekly attendance partitions
            time_slots = (
                (time(9, 0), time(10, 30)),
                (time(11, 0), time(12, 30)),
                (time(14, 0), time(15, 30)),
            )
            weeks_needed: set[date] = set()
            first_schedule_per_week: dict[tuple[UUID, int], tuple[UUID, date, date]] = {}

            for _u_idx, g_idx, g_id, s_id, _ in groups_meta:
                spec_lectures = lecture_ids_by_specialty[s_id]
                for w_idx in range(self.config.week_count):
                    week_start = self.config.start_date + timedelta(weeks=w_idx)
                    weeks_needed.add(week_start)
                    for sess_idx, day_offset in enumerate((0, 2, 4)):
                        sched_date = week_start + timedelta(days=day_offset)
                        starts_at, ends_at = time_slots[sess_idx]
                        lec_id = spec_lectures[
                            (g_idx * 3 + w_idx * 3 + sess_idx) % len(spec_lectures)
                        ]
                        sc_id = deterministic_id(
                            f"schedule:{g_id}:{sched_date.isoformat()}:{starts_at.isoformat()}"
                        )
                        await session.execute(
                            pg_insert(Schedule)
                            .values(
                                id=sc_id,
                                lecture_id=lec_id,
                                group_id=g_id,
                                scheduled_date=sched_date,
                                week_start_date=week_start,
                                start_time=starts_at,
                                end_time=ends_at,
                                classroom=f"SEED-{g_idx + 101}",
                                teacher_name="Seed Teacher",
                                status="completed",
                                created_at=now,
                                updated_at=now,
                            )
                            .on_conflict_do_nothing(index_elements=[Schedule.id])
                        )
                        if sess_idx == 0:
                            first_schedule_per_week[(g_id, w_idx)] = (
                                sc_id,
                                sched_date,
                                week_start,
                            )

            await session.commit()

        # Ensure weekly partitions in short dedicated transaction before inserting attendance
        async with self.session_factory() as session:
            for week_start in sorted(weeks_needed):
                await session.execute(
                    text("SELECT public.ensure_attendance_partition(:week)"),
                    {"week": week_start},
                )
            await session.commit()

        # 5. Attendance rows (idempotent upsert into weekly partitions)
        async with self.session_factory() as session:
            batch_rows: list[dict[str, Any]] = []
            for _u_idx, _g_idx, g_id, _s_id, _ in groups_meta:
                for w_idx in range(self.config.week_count):
                    sc_id, sched_date, week_start = first_schedule_per_week[
                        (g_id, w_idx)
                    ]
                    marked_at = datetime.combine(sched_date, time(9, 5), tzinfo=UTC)
                    for st_id, ordinal in students_by_group[g_id]:
                        present = (ordinal + w_idx) % 7 != 0
                        batch_rows.append(
                            {
                                "id": deterministic_id(
                                    f"attendance:{sc_id}:{st_id}:{week_start.isoformat()}"
                                ),
                                "schedule_id": sc_id,
                                "student_id": st_id,
                                "week_start_date": week_start,
                                "is_present": present,
                                "marked_at": marked_at,
                                "marked_by": None,
                                "note": "SEED: присутствовал"
                                if present
                                else "SEED: отсутствовал",
                                "created_at": now,
                                "updated_at": now,
                            }
                        )

            for start in range(0, len(batch_rows), 500):
                chunk = batch_rows[start : start + 500]
                stmt = pg_insert(Attendance).values(chunk)
                stmt = stmt.on_conflict_do_update(
                    index_elements=[
                        Attendance.schedule_id,
                        Attendance.student_id,
                        Attendance.week_start_date,
                    ],
                    set_={
                        "is_present": stmt.excluded.is_present,
                        "marked_at": stmt.excluded.marked_at,
                        "note": stmt.excluded.note,
                        "updated_at": stmt.excluded.updated_at,
                    },
                )
                await session.execute(stmt)
            await session.commit()

        # 6. Write material texts & metadata to MongoDB
        for mat_id, content_text, metadata in mongo_writes:
            await self.mongo.put(mat_id, content_text, metadata)

    async def sync_projections_from_postgres(self) -> None:
        """Rebuild Elasticsearch, Neo4j, and Redis read models from PostgreSQL + MongoDB."""
        async with self.session_factory() as session:
            universities = list(await session.scalars(select(University)))
            institutes = list(await session.scalars(select(Institute)))
            departments = list(await session.scalars(select(Department)))
            specialties = list(await session.scalars(select(Specialty)))
            dept_specs = list(await session.scalars(select(DepartmentSpecialty)))
            lectures = list(await session.scalars(select(Lecture)))
            materials = list(await session.scalars(select(LectureMaterial)))
            groups = list(await session.scalars(select(StudentGroup)))
            students = list(await session.scalars(select(Student)))
            schedules = list(await session.scalars(select(Schedule)))

        # A. Elasticsearch: descriptions from PG + material texts from MongoDB
        mongo_docs = await self.mongo.get_many([row.id for row in materials])
        es_docs: list[tuple[str, dict[str, Any]]] = []
        for lec in lectures:
            if lec.annotation and lec.annotation.strip():
                es_docs.append(
                    (
                        f"description:{lec.id}",
                        {
                            "document_type": "description",
                            "lecture_id": str(lec.id),
                            "content": lec.annotation,
                        },
                    )
                )
        for mat in materials:
            doc = mongo_docs.get(str(mat.id), {})
            content_text = doc.get("content_text")
            if content_text and str(content_text).strip():
                es_docs.append(
                    (
                        f"material:{mat.id}",
                        {
                            "document_type": "material",
                            "lecture_id": str(mat.lecture_id),
                            "material_id": str(mat.id),
                            "content_type": mat.content_type,
                            "content": str(content_text),
                        },
                    )
                )
        await self.elastic.rebuild_documents(es_docs)

        # B. Neo4j: full idempotent graph sync from PostgreSQL (UNWIND batches)
        await self.neo4j.ensure_schema()
        async with self.neo4j.driver().session() as gs:
            # Clean stale nodes and recreate constraints-safe projections
            await (await gs.run("MATCH (n) DETACH DELETE n")).consume()

            await (
                await gs.run(
                    """
                    UNWIND $rows AS row
                    MERGE (u:University {id: row.id})
                    SET u += row
                    """,
                    rows=[
                        {
                            "id": str(u.id),
                            "name": u.name,
                            "short_name": u.short_name,
                            "address": u.address,
                            "website": u.website,
                            "founded_year": u.founded_year,
                        }
                        for u in universities
                    ],
                )
            ).consume()

            await (
                await gs.run(
                    """
                    UNWIND $rows AS row
                    MATCH (u:University {id: row.university_id})
                    MERGE (i:Institute {id: row.id})
                    SET i += row.props
                    MERGE (u)-[:HAS_INSTITUTE]->(i)
                    """,
                    rows=[
                        {
                            "id": str(i.id),
                            "university_id": str(i.university_id),
                            "props": {
                                "id": str(i.id),
                                "name": i.name,
                                "short_name": i.short_name,
                                "dean": i.dean,
                            },
                        }
                        for i in institutes
                    ],
                )
            ).consume()

            await (
                await gs.run(
                    """
                    UNWIND $rows AS row
                    MATCH (i:Institute {id: row.institute_id})
                    MERGE (d:Department {id: row.id})
                    SET d += row.props
                    MERGE (i)-[:HAS_DEPARTMENT]->(d)
                    """,
                    rows=[
                        {
                            "id": str(d.id),
                            "institute_id": str(d.institute_id),
                            "props": {
                                "id": str(d.id),
                                "name": d.name,
                                "short_name": d.short_name,
                                "head": d.head,
                                "room": d.room,
                            },
                        }
                        for d in departments
                    ],
                )
            ).consume()

            await (
                await gs.run(
                    """
                    UNWIND $rows AS row
                    MERGE (s:Specialty {id: row.id})
                    SET s += row
                    """,
                    rows=[
                        {
                            "id": str(s.id),
                            "name": s.name,
                            "code": s.code,
                            "degree_level": s.degree_level,
                            "duration_years": s.duration_years,
                        }
                        for s in specialties
                    ],
                )
            ).consume()

            await (
                await gs.run(
                    """
                    UNWIND $rows AS row
                    MATCH (d:Department {id: row.department_id})
                    MATCH (s:Specialty {id: row.specialty_id})
                    MERGE (d)-[r:OFFERS_SPECIALTY]->(s)
                    SET r.is_primary = row.is_primary
                    """,
                    rows=[
                        {
                            "department_id": str(ds.department_id),
                            "specialty_id": str(ds.specialty_id),
                            "is_primary": ds.is_primary,
                        }
                        for ds in dept_specs
                    ],
                )
            ).consume()

            await (
                await gs.run(
                    """
                    UNWIND $rows AS row
                    MATCH (d:Department {id: row.department_id})
                    MATCH (s:Specialty {id: row.specialty_id})
                    MERGE (g:StudentGroup {id: row.id})
                    SET g += row.props
                    MERGE (d)-[:HAS_GROUP]->(g)
                    MERGE (g)-[:STUDIES_SPECIALTY]->(s)
                    """,
                    rows=[
                        {
                            "id": str(g.id),
                            "department_id": str(g.department_id),
                            "specialty_id": str(g.specialty_id),
                            "props": {
                                "id": str(g.id),
                                "specialty_id": str(g.specialty_id),
                                "department_id": str(g.department_id),
                                "name": g.name,
                                "enrollment_year": g.enrollment_year,
                                "curator": g.curator,
                                "created_at": _iso(g.created_at),
                                "updated_at": _iso(g.updated_at),
                            },
                        }
                        for g in groups
                    ],
                )
            ).consume()

            await (
                await gs.run(
                    """
                    UNWIND $rows AS row
                    MATCH (g:StudentGroup {id: row.group_id})
                    MERGE (st:Student {id: row.id})
                    SET st += row.props
                    MERGE (g)-[:HAS_STUDENT]->(st)
                    """,
                    rows=[
                        {
                            "id": str(st.id),
                            "group_id": str(st.group_id),
                            "props": serialize_student(st),
                        }
                        for st in students
                    ],
                )
            ).consume()

            await (
                await gs.run(
                    """
                    UNWIND $rows AS row
                    MATCH (g:StudentGroup {id: row.group_id})
                    MERGE (sc:Schedule {id: row.id})
                    SET sc += row.props
                    MERGE (g)-[:HAS_SCHEDULE]->(sc)
                    """,
                    rows=[
                        {
                            "id": str(sc.id),
                            "group_id": str(sc.group_id),
                            "props": {
                                "id": str(sc.id),
                                "lecture_id": str(sc.lecture_id),
                                "group_id": str(sc.group_id),
                                "scheduled_date": _iso(sc.scheduled_date),
                                "week_start_date": _iso(sc.week_start_date),
                                "start_time": _iso(sc.start_time),
                                "end_time": _iso(sc.end_time),
                                "classroom": sc.classroom,
                                "teacher_name": sc.teacher_name,
                                "status": sc.status,
                                "created_at": _iso(sc.created_at),
                                "updated_at": _iso(sc.updated_at),
                            },
                        }
                        for sc in schedules
                    ],
                )
            ).consume()

        # C. Redis: warm student cache (both student:id:{id} and student:card:{card})
        serialized_students = [serialize_student(st) for st in students]
        for start in range(0, len(serialized_students), 250):
            await self.redis.set_many(serialized_students[start : start + 250])

        # D. MongoDB: nested university hierarchies (university -> institutes -> departments -> specialties)
        spec_by_id = {s.id: s for s in specialties}
        specs_by_dept: dict[UUID, list[dict[str, Any]]] = defaultdict(list)
        for ds in dept_specs:
            if sp := spec_by_id.get(ds.specialty_id):
                specs_by_dept[ds.department_id].append(
                    {
                        "id": str(sp.id),
                        "name": sp.name,
                        "code": sp.code,
                        "degree_level": sp.degree_level,
                        "duration_years": sp.duration_years,
                        "is_primary": ds.is_primary,
                    }
                )
        depts_by_inst: dict[UUID, list[dict[str, Any]]] = defaultdict(list)
        for d in departments:
            depts_by_inst[d.institute_id].append(
                {
                    "id": str(d.id),
                    "name": d.name,
                    "short_name": d.short_name,
                    "head": d.head,
                    "room": d.room,
                    "specialties": specs_by_dept.get(d.id, []),
                }
            )
        insts_by_univ: dict[UUID, list[dict[str, Any]]] = defaultdict(list)
        for inst in institutes:
            insts_by_univ[inst.university_id].append(
                {
                    "id": str(inst.id),
                    "name": inst.name,
                    "short_name": inst.short_name,
                    "dean": inst.dean,
                    "departments": depts_by_inst.get(inst.id, []),
                }
            )
        hierarchy_docs = [
            {
                "_id": str(u.id),
                "name": u.name,
                "short_name": u.short_name,
                "city": u.city,
                "institutes": insts_by_univ.get(u.id, []),
            }
            for u in universities
        ]
        await self.mongo.replace_university_hierarchies(hierarchy_docs)

    async def verify(self) -> None:
        """Cross-check PostgreSQL (Source of Truth) against MongoDB, Elasticsearch, Neo4j, and Redis."""
        async with self.session_factory() as session:
            pg_counts = {
                "universities": await session.scalar(select(func.count(University.id))),
                "institutes": await session.scalar(select(func.count(Institute.id))),
                "departments": await session.scalar(select(func.count(Department.id))),
                "specialties": await session.scalar(select(func.count(Specialty.id))),
                "dept_specs": await session.scalar(
                    select(func.count(DepartmentSpecialty.department_id))
                ),
                "courses": await session.scalar(select(func.count(LectureCourse.id))),
                "lectures": await session.scalar(select(func.count(Lecture.id))),
                "materials": await session.scalar(
                    select(func.count(LectureMaterial.id))
                ),
                "groups": await session.scalar(select(func.count(StudentGroup.id))),
                "students": await session.scalar(select(func.count(Student.id))),
                "schedules": await session.scalar(select(func.count(Schedule.id))),
                "attendance": await session.scalar(select(func.count(Attendance.id))),
            }
            group_counts_subq = (
                select(func.count(Student.id).label("cnt"))
                .group_by(Student.group_id)
                .subquery()
            )
            max_group_size = await session.scalar(
                select(func.max(group_counts_subq.c.cnt))
            )
            sample_student = await session.scalar(
                select(Student).where(Student.student_card_number == "23Б0001")
            )
            sample_group = await session.scalar(
                select(StudentGroup).where(StudentGroup.name == "БСБО-01-23")
            )

        expected_pg = {
            "universities": self.config.university_count,
            "institutes": self.config.university_count * 2,
            "departments": self.config.university_count * 4,
            "specialties": self.config.university_count * 4,
            "dept_specs": self.config.university_count * 4,
            "courses": self.config.university_count * 8,
            "lectures": self.config.university_count * 48,
            "materials": self.config.university_count * 96,
            "groups": self.config.expected_group_count,
            "students": self.config.student_count,
            "schedules": self.config.expected_schedule_count,
            "attendance": self.config.expected_attendance_count,
        }
        for key, expected in expected_pg.items():
            actual = int(pg_counts[key] or 0)
            if actual < expected:
                raise RuntimeError(
                    f"PostgreSQL {key}: expected at least {expected}, got {actual}"
                )
        if max_group_size and int(max_group_size) > self.config.group_size:
            raise RuntimeError(
                f"Group size {max_group_size} exceeds limit {self.config.group_size}"
            )

        # MongoDB verification
        mongo_count = await self.mongo.count()
        if mongo_count < int(pg_counts["materials"] or 0):
            raise RuntimeError(
                f"MongoDB material docs ({mongo_count}) < PostgreSQL materials ({pg_counts['materials']})"
            )

        # Elasticsearch verification
        es_count = await self.elastic.count()
        expected_es = int(pg_counts["lectures"] or 0) + int(pg_counts["materials"] or 0)
        if es_count != expected_es:
            raise RuntimeError(
                f"Elasticsearch docs ({es_count}) != expected ({expected_es})"
            )
        norm_hits = await self.elastic.search_all_lecture_ids("нормализация", "words")
        if not norm_hits:
            raise RuntimeError("Elasticsearch Russian search for 'нормализация' returned 0 hits")

        # Neo4j verification
        graph_stats = await self.neo4j.stats()
        total_nodes = sum(
            graph_stats[k]
            for k in (
                "universities",
                "institutes",
                "departments",
                "specialties",
                "groups",
                "students",
                "schedules",
            )
        )
        expected_nodes = (
            int(pg_counts["universities"] or 0)
            + int(pg_counts["institutes"] or 0)
            + int(pg_counts["departments"] or 0)
            + int(pg_counts["specialties"] or 0)
            + int(pg_counts["groups"] or 0)
            + int(pg_counts["students"] or 0)
            + int(pg_counts["schedules"] or 0)
        )
        expected_rels = (
            int(pg_counts["institutes"] or 0)
            + int(pg_counts["departments"] or 0)
            + int(pg_counts["dept_specs"] or 0)
            + int(pg_counts["groups"] or 0) * 2
            + int(pg_counts["students"] or 0)
            + int(pg_counts["schedules"] or 0)
        )
        if total_nodes != expected_nodes:
            raise RuntimeError(
                f"Neo4j nodes ({total_nodes}) != expected ({expected_nodes}): {graph_stats}"
            )
        if graph_stats["relationships"] != expected_rels:
            raise RuntimeError(
                f"Neo4j relationships ({graph_stats['relationships']}) != expected ({expected_rels})"
            )
        if sample_group is not None:
            traversal = await self.neo4j.get_group_students_and_schedules(
                sample_group.id
            )
            if traversal is None or not traversal["students"] or not traversal["schedules"]:
                raise RuntimeError("Neo4j sample group traversal returned incomplete data")

        # Redis verification
        if sample_student is not None:
            card_num = sample_student.student_card_number or "23Б0001"
            cached_by_card = await self.redis.get_by_card(card_num)
            if cached_by_card is None or cached_by_card.get("id") != str(sample_student.id):
                raise RuntimeError(f"Redis student:card:{card_num} cache mismatch")
            cached_by_id = await self.redis.get_many_by_ids([sample_student.id])
            if str(sample_student.id) not in cached_by_id:
                raise RuntimeError("Redis student:id cache mismatch")

        print(
            "OK: verified all 5 databases | "
            f"PG(students={pg_counts['students']}, groups={pg_counts['groups']}, "
            f"schedules={pg_counts['schedules']}, attendance={pg_counts['attendance']}) | "
            f"MongoDB(docs={mongo_count}) | "
            f"Elasticsearch(docs={es_count}, 'нормализация'={len(norm_hits)} lectures) | "
            f"Neo4j(nodes={total_nodes}, rels={graph_stats['relationships']}) | "
            "Redis(student cache OK)"
        )


async def main(command: str) -> None:
    config = SeedConfig.from_env()
    seeder = UnifiedDataSeeder(config)
    try:
        await seeder.wait_for_storages()
        if command == "seed":
            print("[1/3] Seeding PostgreSQL (Source of Truth) & MongoDB materials")
            await seeder.seed_postgres_and_mongo()
            print("[2/3] Syncing Elasticsearch, Neo4j, and Redis projections")
            await seeder.sync_projections_from_postgres()
            print("[3/3] Verifying cross-database consistency")
            await seeder.verify()
        elif command == "sync":
            print("[1/2] Syncing Elasticsearch, Neo4j, and Redis from PostgreSQL")
            await seeder.sync_projections_from_postgres()
            print("[2/2] Verifying cross-database consistency")
            await seeder.verify()
        elif command == "verify":
            await seeder.verify()
        else:
            raise ValueError(f"Unknown command: {command}. Use seed | sync | verify.")
    finally:
        await seeder.close()


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "seed"
    asyncio.run(main(cmd))
