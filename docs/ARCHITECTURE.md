# Архитектура University Reports System

Этот документ описывает текущее устройство проекта. Единые PostgreSQL-модели
(`shared/models.py`), миграция Alembic (`shared/migrations/`) и код сервисов
отчётов являются исполняемым источником истины; документ фиксирует принятые
границы, связи, правила fallback на PostgreSQL и эксплуатационные инварианты.

## 1. Контекст и границы

Система реализована как аналитический backend на FastAPI с **прямым доступом
сервисов отчётов к базам данных**. Клиент обращается только к API Gateway.
Промежуточных доменных CRUD-микросервисов (`academic`, `student`, `schedule`,
`attendance`) нет: все 12 реляционных таблиц объединены в **единую базу
PostgreSQL (`university_db`)**, которая является источником истины, а остальные
БД (**MongoDB**, **Elasticsearch**, **Neo4j**, **Redis**) хранят
специализированные проекции и неструктурированные материалы.

| Компонент | Основные данные и ответственность | Хранилища (прямое подключение) |
|---|---|---|
| `gateway` | выдача и проверка JWT, проксирование `/api/v1/reports/*`, объединённый OpenAPI | development-файл пользователей (`dev-users.json`) |
| `report-service` | отчёт ЛР1 (`lowest-attendance`), материалы лекции, карточка студента по билету | Elasticsearch, MongoDB, PostgreSQL, Redis |
| `room-report-service` | отчёт ЛР2 (`classroom-capacity`, `courses`) | PostgreSQL, Neo4j |
| `group-hours-report-service` | отчёт ЛР3 (`group-lecture-hours`, `groups`) | Neo4j, Redis, PostgreSQL |
| `db-migrate` | одноразовая задача применения единой Alembic-миграции на `university_db` | PostgreSQL |
| `tools/data-seeder` | единый генератор (`seed-data`), синхронизатор проекций (`sync-projections`) и верификатор (`verify-data`) | PostgreSQL, MongoDB, Elasticsearch, Neo4j, Redis |

## 2. Сеть и внешний доступ

В Compose используются две сети:

- `services-network` — Gateway и внутренние HTTP API сервисов отчётов;
- `database-network` — все 5 хранилищ, dev-админки, `db-migrate`,
  `tools/data-seeder` и прямые подключения сервисов отчётов к БД; сеть помечена
  как `internal`.

Gateway подключён только к `services-network` и не имеет сетевого доступа к
базам данных. Сервисы отчётов подключены к обеим сетям, используют `expose` и не
публикуют порты на host. Единой внешней точкой API является Gateway (`:8000`).
Порты БД и web-интерфейсы хранилищ (`pgadmin`, `mongo-express`, `kibana`,
`redis-commander`) публикуются только для локальной разработки.

Маршрутизация Gateway:

```text
POST /api/v1/auth/token                         -> gateway (JWT)
GET  /api/v1/reports/lowest-attendance          -> report-service (ЛР1)
GET  /api/v1/reports/lectures/{id}/materials    -> report-service (ЛР1)
GET  /api/v1/reports/students/by-card/{card}    -> report-service (ЛР1)
GET  /api/v1/reports/classroom-capacity         -> room-report-service (ЛР2)
GET  /api/v1/reports/courses                    -> room-report-service (ЛР2)
GET  /api/v1/reports/group-lecture-hours        -> group-hours-report-service (ЛР3)
GET  /api/v1/reports/groups                     -> group-hours-report-service (ЛР3)
```

### Отчёт ЛР1

`GET /api/v1/reports/lowest-attendance` принимает `term`, `date_from`,
`date_to`, `search_mode` (`words` или `phrase`), а также необязательные UUID
кафедры, специальности, курса и группы. `report-service` обращается к базам
напрямую. Поиск в Elasticsearch возвращает уникальные ID лекций через
`composite` aggregation с курсором (без ограничения result window); все слова в
режиме `words` должны совпасть в одном проиндексированном документе лекции, а
`phrase` учитывает порядок токенов.

При недоступности Elasticsearch сервис автоматически выполняет fallback на
сканирование `lectures.annotation` (PostgreSQL) и `content_text` (MongoDB) с
заголовком `X-Fallback: elasticsearch->postgresql+mongodb`. Для найденных лекций
проверяются материалы в MongoDB (по `lecture_materials.content_ref`), затем из
PostgreSQL читаются завершённые занятия, группы и партиционированная
посещаемость, а карточки студентов загружаются через Redis cache-aside с
автоматическим fallback на PostgreSQL (`X-Fallback: redis->postgresql`).

В расчёт попадают занятия типа `lecture` со статусом `completed`, в выбранном
периоде, не позже текущего времени по `REPORT_TIMEZONE` и не раньше даты
зачисления студента. Текущий состав групп применяется ко всему периоду; история
переходов не хранится. Нет отметки — пропуск. Обнаруженная при выборке запись с
недостоверной неделей приводит к ошибке `503`. Отметка, ошибочно сохранённая за
неделю вне диапазона выборки, может остаться незамеченной; необходим аудит
старых данных. Процент = `100 × присутствий / число лекций`; сортировка по
точному отношению (`Fraction`) до округления, при равенстве — UUID студента.
Отчёт не более чем на 10 студентов включает карточки студента и группы, входной
термин и период, процент и количества.

При недоступности источника истины (PostgreSQL) возвращается `503`, а не
частичный рейтинг. Дополнительно `report-service` предоставляет:
- `GET /api/v1/reports/lectures/{lecture_id}/materials` — объединяет метаданные
  из PostgreSQL с текстом и `metadata` из MongoDB (`content_ref` наружу не
  отдаётся; при недоступности MongoDB возвращается `503`);
- `GET /api/v1/reports/students/by-card/{student_card_number}` — читает карточку
  студента через Redis cache-aside с fallback в PostgreSQL (`X-Cache: HIT|MISS`).

Gateway передаёт `X-Request-ID`, прокидывает диагностические заголовки
`X-Cache`, `X-Data-Sources` и `X-Fallback`, ограничивает время upstream-запроса
и возвращает `503`, если зависимый сервис отчётов недоступен. Универсальный
proxy-route не публикуется в документации: Gateway получает OpenAPI всех трёх
сервисов отчётов и объединяет их в один контракт `/openapi.json`.

## 3. Аутентификация

`POST /api/v1/auth/token` проверяет Argon2-хэш development-пользователя
(`api-user` / `api-password` в `gateway/config/dev-users.json`) и выдаёт JWT.
Gateway проверяет подпись, issuer, audience и срок действия для всех
`/api/v1/reports/*`. Ролей пока нет: любой действительный access token
предоставляет одинаковый доступ. Сервисы отчётов не выдают JWT.

## 4. Логическая модель

Все 12 таблиц находятся в **единой базе `university_db`**. Все связи ниже
являются настоящими физическими PostgreSQL `FOREIGN KEY` (единственное поле без
FK — nullable `attendance.marked_by`, зарезервированное под будущую
auth-систему).

```mermaid
erDiagram
    UNIVERSITIES ||--|{ INSTITUTES : contains
    INSTITUTES ||--|{ DEPARTMENTS : contains
    DEPARTMENTS ||--o{ DEPARTMENT_SPECIALTIES : has
    SPECIALTIES ||--o{ DEPARTMENT_SPECIALTIES : assigned
    SPECIALTIES ||--|{ LECTURE_COURSES : includes
    DEPARTMENTS ||--o{ LECTURE_COURSES : "FK department_id"
    LECTURE_COURSES ||--|{ LECTURES : contains
    LECTURES ||--|{ LECTURE_MATERIALS : has

    STUDENT_GROUPS ||--|{ STUDENTS : contains
    SPECIALTIES ||--o{ STUDENT_GROUPS : "FK specialty_id"
    DEPARTMENTS ||--o{ STUDENT_GROUPS : "FK department_id"
    LECTURES ||--o{ SCHEDULE : "FK lecture_id"
    STUDENT_GROUPS ||--o{ SCHEDULE : "FK group_id"
    SCHEDULE ||--o{ ATTENDANCE : "FK schedule_id"
    STUDENTS ||--o{ ATTENDANCE : "FK student_id"
```

### Общие физические правила PostgreSQL

- идентификаторы — `UUID`, `DEFAULT gen_random_uuid()`;
- временные поля — `TIMESTAMPTZ`, значения хранятся в UTC;
- обязательные поля имеют `NOT NULL`;
- изменяемые статусы представлены `VARCHAR + CHECK`, а не PostgreSQL `ENUM`;
- все FK и частые поля фильтрации индексируются явно;
- `updated_at` обновляется приложением/генератором;
- единая база `university_db` имеет одного владельца `university_user` и общую
  миграцию Alembic (`shared/migrations/`).

### Домен учебной структуры (`university_db`)

| Таблица | Основные поля | Ключевые правила |
|---|---|---|
| `universities` | `id`, `name`, `short_name`, `address`, `website`, `founded_year`, timestamps | `founded_year > 0`, если задан |
| `institutes` | `id`, `university_id`, `name`, `short_name`, `dean`, timestamps | FK на `universities`, `ON DELETE RESTRICT` |
| `departments` | `id`, `institute_id`, `name`, `short_name`, `head`, `room`, timestamps | FK на `institutes`, `ON DELETE RESTRICT` |
| `specialties` | `id`, `name`, `code`, `degree_level`, `duration_years`, timestamps | уникальный `code`; degree: `bachelor`/`master`/`specialist` |
| `department_specialties` | `department_id`, `specialty_id`, `is_primary`, `created_at` | составной PK; каскадное удаление; одна primary-кафедра на специальность |
| `lecture_courses` | `id`, `specialty_id`, `department_id`, `name`, `description`, `semester`, часы, timestamps | FK на `specialties` и `departments` (`RESTRICT`); `semester` 1..12; сумма компонент не больше `total_hours` |
| `lectures` | `id`, `course_id`, `title`, `annotation`, `lecture_type`, `order_number`, `duration_minutes`, `requirements`, timestamps | FK на `lecture_courses` (`CASCADE`); уникально `(course_id, order_number)` |
| `lecture_materials` | `id`, `lecture_id`, `content_type`, `title`, `file_url`, `content_ref`, timestamps | FK на `lectures` (`CASCADE`); должен быть `content_ref` или `file_url` |

Допустимые `content_type`: `text`, `presentation`, `pdf`, `video_link`,
`code_sample`, `exercise`. Бинарные файлы в текущем объёме проекта не
загружаются: `file_url` остаётся внешней ссылкой, а `content_ref` ссылается на
документ MongoDB.

### Домен студентов и групп (`university_db`)

| Таблица | Основные поля | Ключевые правила |
|---|---|---|
| `student_groups` | `id`, FK `specialty_id`, FK `department_id`, `name`, `enrollment_year`, `curator`, timestamps | физические FK на `specialties` и `departments` (`RESTRICT`); уникальное имя; положительный год |
| `students` | `id`, FK `group_id`, ФИО, `email`, `phone`, `student_card_number`, `enrollment_date`, `status`, timestamps | FK на `student_groups` (`RESTRICT`); уникальные `email` и `student_card_number` |

Допустимые статусы студента: `active`, `academic_leave`, `expelled`,
`graduated`.

### Домен расписания (`university_db`)

Таблица `schedule` содержит `id`, физические FK `lecture_id` (`lectures.id`) и
`group_id` (`student_groups.id`), `scheduled_date`, `week_start_date`, время
начала и окончания, аудиторию, преподавателя, статус и timestamps.

Правила:

- `end_time > start_time`;
- `week_start_date` — понедельник (`ISODOW = 1`);
- статус: `scheduled`, `completed` или `cancelled`;
- индексы по `lecture_id`, `scheduled_date`, `week_start_date` и `(group_id, scheduled_date)`;
- `course_id` не дублируется и определяется через лекцию.

### Домен посещаемости (`university_db`)

Таблица `attendance` содержит `id`, физические FK `schedule_id` (`schedule.id`)
и `student_id` (`students.id`), `week_start_date`, признак присутствия,
`marked_at`, `marked_by` (nullable UUID без FK), примечание и timestamps.

Правила:

- RANGE-партиционирование по `week_start_date`, составной PK `(id, week_start_date)`;
- уникально `(schedule_id, student_id, week_start_date)`;
- `week_start_date` — понедельник (`ISODOW = 1`);
- индексы по `schedule_id`, `student_id` и `week_start_date`;
- `attendance` не дублируется в Neo4j.

### Недельные партиции посещаемости

Единая миграция `20261128_0001_unified_schema` создаёт `attendance` сразу с
`PARTITION BY RANGE (week_start_date)` и функцией
`public.ensure_attendance_partition(week date)`. Партиции
`attendance_w_YYYYMMDD` охватывают интервал от понедельника включительно до
следующего понедельника исключительно. При старте миграция создаёт партицию для
текущей недели.

Перед записью отметок `tools/data-seeder` в отдельной короткой транзакции
вызывает `public.ensure_attendance_partition(week)` для всех требуемых недель.
`pg_advisory_xact_lock(731031, 1)` и повторная проверка защищают создание от
гонок. `DEFAULT`-партиции нет.

Все запросы отчётов ЛР1 и ЛР3 к `attendance` передают диапазон
`week_start_date BETWEEN week_from AND week_to`, позволяя планировщику
PostgreSQL выполнять partition pruning и читать только нужные недельные
партиции.

### Физические внешние ключи `university_db`

Все доменные связи обеспечены настоящими физическими `FOREIGN KEY` на уровне
PostgreSQL:

```text
institutes.university_id             -> universities.id (RESTRICT)
departments.institute_id             -> institutes.id (RESTRICT)
department_specialties.department_id -> departments.id (CASCADE)
department_specialties.specialty_id  -> specialties.id (CASCADE)
lecture_courses.specialty_id         -> specialties.id (RESTRICT)
lecture_courses.department_id        -> departments.id (RESTRICT)
lectures.course_id                   -> lecture_courses.id (CASCADE)
lecture_materials.lecture_id         -> lectures.id (CASCADE)
student_groups.specialty_id          -> specialties.id (RESTRICT)
student_groups.department_id         -> departments.id (RESTRICT)
students.group_id                    -> student_groups.id (RESTRICT)
schedule.lecture_id                  -> lectures.id (RESTRICT)
schedule.group_id                    -> student_groups.id (RESTRICT)
attendance.schedule_id               -> schedule.id (RESTRICT)
attendance.student_id                -> students.id (RESTRICT)
```

Единственное ссылочное поле без FK:

```text
attendance.marked_by -> будущая auth-система (nullable UUID)
```

## 5. Polyglot persistence

PostgreSQL (`university_db`) является единым источником истины для
структурированных данных. Остальные хранилища имеют строго ограниченную
ответственность и синхронизируются единым генератором `tools/data-seeder`. При
отказе любой вторичной проекции (Elasticsearch, Neo4j, Redis) сервисы отчётов
автоматически переключаются на fallback-запрос в PostgreSQL и фиксируют это в
заголовке `X-Fallback`.

### MongoDB: содержимое материалов

Коллекция: `academic_content.lecture_material_contents`.

```text
_id          = UUID материала
content_text = полный текст (Markdown)
metadata     = произвольные metadata
```

В PostgreSQL (`lecture_materials`) остаются структурированные поля и ссылка
`content_ref = mongodb://academic_content/lecture_material_contents/<uuid>`.
`report-service` объединяет PostgreSQL и MongoDB в
`GET /api/v1/reports/lectures/{lecture_id}/materials` (внутренний `content_ref`
наружу не возвращается), а также проверяет наличие документов материалов в
ЛР1 и использует MongoDB при fallback-поиске, если Elasticsearch недоступен.

### Elasticsearch: поиск документов

Поисковая проекция создаётся в индексе `<ELASTICSEARCH_LECTURES_INDEX>_ru_v1`
(`lectures_ru_v1` по умолчанию). Анализатор `lecture_russian` применяет
`standard`-токенизацию, `lowercase` и встроенный русский стеммер Elasticsearch.
Стоп-слова не удаляются, чтобы сохранить их в поиске фраз (`match_phrase`).

Индекс пересобирается командами `seed-data` и `sync-projections` из PostgreSQL
(`lectures.annotation`) и MongoDB (`lecture_material_contents.content_text`).
Несовместимый mapping приводит к ошибке без автоматического удаления индекса.

Поисковый индекс содержит отдельные документы:

- `description` — аннотация лекции из PostgreSQL;
- `material` — текст одного материала из MongoDB.

Строгий mapping (`dynamic: strict`):

```text
document_type : keyword
lecture_id    : keyword
material_id   : keyword, optional
content_type  : keyword, optional
content       : text, analyzer lecture_russian
```

Название курса, полная карточка лекции и `metadata` MongoDB в индекс не
копируются. `report-service` выполняет поиск уникальных `lecture_id` через
`composite` aggregation с курсором. При недоступности Elasticsearch срабатывает
fallback на PostgreSQL + MongoDB (`X-Fallback: elasticsearch->postgresql+mongodb`).

### Redis: cache-aside студента

```text
student:card:{student_card_number} -> публичный Student JSON
student:id:{student_id}            -> публичный Student JSON
TTL = STUDENT_CACHE_TTL_SECONDS, по умолчанию 86400 секунд
```

`tools/data-seeder` прогревает оба ключа при `seed` и `sync`. В
`report-service` (`lowest-attendance`, `students/by-card/{card}`) и
`group-hours-report-service` (`group-lecture-hours`) карточки студентов сначала
читаются из Redis; при промахе или недоступности Redis сервисы читают
PostgreSQL, при доступном Redis догревают кэш и при отказе Redis выставляют
`X-Fallback: redis->postgresql`.

### Neo4j: связная read-модель

```text
(University)-[:HAS_INSTITUTE]->(Institute)
  -[:HAS_DEPARTMENT]->(Department)
  -[:OFFERS_SPECIALTY]->(Specialty)

(Department)-[:HAS_GROUP]->(StudentGroup)
(StudentGroup)-[:STUDIES_SPECIALTY]->(Specialty)
(StudentGroup)-[:HAS_STUDENT]->(Student)
(StudentGroup)-[:HAS_SCHEDULE]->(Schedule)
```

Все 7 типов узлов имеют уникальные ограничения по `id`. Проекция целиком
пересобирается из PostgreSQL единым генератором/синхронизатором пакетными
`UNWIND ... MERGE` запросами. Курсы, лекции и посещаемость в граф не
переносятся.

Neo4j напрямую используется в:
- `room-report-service` (ЛР2) — обход `Specialty <- StudentGroup -> active Student`
  для расчёта вместимости аудитории и чтение узлов `Schedule` за календарный год;
- `group-hours-report-service` (ЛР3) — обход `StudentGroup -> Student`,
  `StudentGroup -> Schedule` и список групп `/api/v1/reports/groups`.

При недоступности Neo4j оба сервиса автоматически выполняют эквивалентные
SQL-запросы к `university_db` и возвращают `X-Fallback: neo4j->postgresql`.

## 6. REST API и бизнес-правила

### Основные возможности

Все публичные методы доступны через Gateway с JWT-аутентификацией:

- **Лабораторная 1 (`report-service`)**:
  - `GET /api/v1/reports/lowest-attendance` — топ-10 студентов с минимальной
    посещаемостью лекций по термину/фразе и периоду;
  - `GET /api/v1/reports/lectures/{lecture_id}/materials` — материалы лекции
    (PostgreSQL + MongoDB);
  - `GET /api/v1/reports/students/by-card/{student_card_number}` — карточка
    студента (Redis cache-aside + PostgreSQL).
- **Лабораторная 2 (`room-report-service`)**:
  - `GET /api/v1/reports/classroom-capacity` — необходимая вместимость
    аудитории для занятий курса с техническими требованиями;
  - `GET /api/v1/reports/courses` — предметы с назначенными занятиями за
    выбранный календарный год.
- **Лабораторная 3 (`group-hours-report-service`)**:
  - `GET /api/v1/reports/group-lecture-hours` — плановые и посещённые
    академические часы по студентам группы и курсам специальности;
  - `GET /api/v1/reports/groups` — список учебных групп для выбора `group_id`.

### Валидация целостности

- ссылочная целостность между всеми доменами обеспечивается физическими
  `FOREIGN KEY` в `university_db`;
- бизнес-инварианты (соответствие семестра и года обучения, непустые
  параметры, допустимые диапазоны дат, совпадение `week_start_date` посещаемости
  и понедельника занятия) проверяются в коде сервисов отчётов и `CHECK`-ограничениях БД.

## 7. Миграции и запуск

Для единой базы `university_db` существует один migration job (`db-migrate`).
Сервисы отчётов стартуют только после успешного `alembic upgrade head` и
healthcheck необходимых баз данных. Наполнение и пересборка вторичных проекций
(MongoDB, Elasticsearch, Neo4j, Redis) выполняются единым контейнером
`tools/data-seeder` (`seed-data`, `sync-projections`, `verify-data`).

Healthcheck есть у Gateway, всех трёх сервисов отчётов и всех пяти хранилищ.
При остановке вторичной БД `/health` сервиса отчётов возвращает `200` со
статусом `degraded`, а при падении PostgreSQL — `503`.

## 8. Архитектурные инварианты

1. Доменных CRUD-микросервисов нет: прикладными контейнерами являются только
   Gateway и 3 сервиса отчётов, обращающиеся к БД напрямую.
2. Единая база PostgreSQL (`university_db`) — единственный источник истины для
   всех структурированных данных.
3. Все междоменные связи в `university_db` обеспечены настоящими физическими
   `FOREIGN KEY` (кроме nullable `attendance.marked_by`).
4. MongoDB хранит неструктурированные `content_text` и `metadata` материалов по
   ссылке `lecture_materials.content_ref`.
5. Elasticsearch, Neo4j и Redis — полностью пересобираемые проекции/кэш из
   PostgreSQL (+ MongoDB); UUID сущностей совпадают во всех хранилищах.
6. Отказ любой вторичной проекции (Elasticsearch, Neo4j, Redis) не ломает
   отчёты: сервисы автоматически выполняют fallback на PostgreSQL с заголовком
   `X-Fallback`. Отказ PostgreSQL всегда даёт `503`.
7. Gateway изолирован от `database-network`, обеспечивает JWT, прокидывает
   `X-Request-ID`, `X-Cache`, `X-Data-Sources`, `X-Fallback` и объединяет OpenAPI.
8. Актуальные диаграммы C4, DFD и UML хранятся в `docs/` (`C4.drawio`,
   `DFD.drawio`, `C4.dsl`, `DFD.puml`, `UML.puml`).

## Приложение A. Полная логическая модель и контракты данных

### Общая ER-модель `university_db`

Все 12 таблиц объединены в единой базе `university_db`; междоменные связи
являются настоящими PostgreSQL `FOREIGN KEY`.

```mermaid
erDiagram
    UNIVERSITIES ||--|{ INSTITUTES : contains
    INSTITUTES ||--|{ DEPARTMENTS : contains
    DEPARTMENTS ||--o{ DEPARTMENT_SPECIALTIES : has
    SPECIALTIES ||--o{ DEPARTMENT_SPECIALTIES : assigned_to
    SPECIALTIES ||--|{ LECTURE_COURSES : includes
    DEPARTMENTS ||--o{ LECTURE_COURSES : "FK department_id"
    LECTURE_COURSES ||--|{ LECTURES : contains
    LECTURES ||--|{ LECTURE_MATERIALS : has
    STUDENT_GROUPS ||--|{ STUDENTS : contains
    SPECIALTIES ||--o{ STUDENT_GROUPS : "FK specialty_id"
    DEPARTMENTS ||--o{ STUDENT_GROUPS : "FK department_id"
    LECTURES ||--o{ SCHEDULE : "FK lecture_id"
    STUDENT_GROUPS ||--o{ SCHEDULE : "FK group_id"
    SCHEDULE ||--o{ ATTENDANCE : "FK schedule_id"
    STUDENTS ||--o{ ATTENDANCE : "FK student_id"

    UNIVERSITIES {
        UUID id PK
        VARCHAR name
        TEXT address
        VARCHAR website
        TIMESTAMP created_at
        TIMESTAMP updated_at
    }

    INSTITUTES {
        UUID id PK
        UUID university_id FK
        VARCHAR name
        TIMESTAMP created_at
        TIMESTAMP updated_at
    }

    DEPARTMENTS {
        UUID id PK
        UUID institute_id FK
        VARCHAR name
        TIMESTAMP created_at
        TIMESTAMP updated_at
    }

    SPECIALTIES {
        UUID id PK
        VARCHAR name
        VARCHAR code UK
        VARCHAR degree_level
        INT duration_years
        TIMESTAMP created_at
        TIMESTAMP updated_at
    }

    DEPARTMENT_SPECIALTIES {
        UUID department_id PK, FK
        UUID specialty_id PK, FK
        BOOLEAN is_primary
        TIMESTAMP created_at
    }

    LECTURE_COURSES {
        UUID id PK
        UUID specialty_id FK
        UUID department_id FK
        VARCHAR name
        TEXT description
        INT semester
        INT total_hours
        INT lecture_hours
        INT practice_hours
        INT lab_hours
        TIMESTAMP created_at
        TIMESTAMP updated_at
    }

    LECTURES {
        UUID id PK
        UUID course_id FK
        VARCHAR title
        TEXT annotation
        VARCHAR lecture_type
        INT order_number
        TEXT requirements
        TIMESTAMP created_at
        TIMESTAMP updated_at
    }

    LECTURE_MATERIALS {
        UUID id PK
        UUID lecture_id FK
        VARCHAR content_type
        VARCHAR title
        VARCHAR file_url
        TEXT content_ref
        TIMESTAMP created_at
        TIMESTAMP updated_at
    }

    STUDENT_GROUPS {
        UUID id PK
        UUID specialty_id FK
        UUID department_id FK
        VARCHAR name UK
        INT enrollment_year
        TIMESTAMP created_at
        TIMESTAMP updated_at
    }

    STUDENTS {
        UUID id PK
        UUID group_id FK
        VARCHAR first_name
        VARCHAR last_name
        VARCHAR patronymic
        VARCHAR email UK
        VARCHAR phone
        VARCHAR student_card_number UK
        DATE enrollment_date
        VARCHAR status
        TIMESTAMP created_at
        TIMESTAMP updated_at
    }

    SCHEDULE {
        UUID id PK
        UUID lecture_id FK
        UUID group_id FK
        DATE scheduled_date
        DATE week_start_date
        TIME start_time
        TIME end_time
        VARCHAR classroom
        VARCHAR teacher_name
        VARCHAR status
        TIMESTAMP created_at
        TIMESTAMP updated_at
    }

    ATTENDANCE {
        UUID id PK
        UUID schedule_id FK
        UUID student_id FK
        DATE week_start_date PK
        BOOLEAN is_present
        TIMESTAMP marked_at
        UUID marked_by "nullable UUID"
        VARCHAR note
        TIMESTAMP created_at
        TIMESTAMP updated_at
    }
```

### Физические правила PostgreSQL

Полная физическая модель приведена в [приложении B](#приложение-b-полная-физическая-модель-postgresql).

#### Основные типы

- Все идентификаторы: `UUID PRIMARY KEY DEFAULT gen_random_uuid()`.
- `created_at`, `updated_at`, `marked_at`: `TIMESTAMPTZ NOT NULL DEFAULT now()`; время хранится в UTC.
- Годы, семестры, длительности и часы: `SMALLINT` с соответствующими `CHECK`.
- Статусы и типы: `VARCHAR` с `CHECK`, PostgreSQL `ENUM` не используется.
- Теги лекций: `JSONB NOT NULL DEFAULT '[]'::jsonb`.
- Обязательные поля: `NOT NULL`.

#### Настоящие PostgreSQL FK (единая БД `university_db`)

```text
Учебная структура:
  institutes.university_id             -> universities.id (ON DELETE RESTRICT)
  departments.institute_id             -> institutes.id (ON DELETE RESTRICT)
  department_specialties.department_id -> departments.id (ON DELETE CASCADE)
  department_specialties.specialty_id  -> specialties.id (ON DELETE CASCADE)
  lecture_courses.specialty_id         -> specialties.id (ON DELETE RESTRICT)
  lecture_courses.department_id        -> departments.id (ON DELETE RESTRICT)
  lectures.course_id                   -> lecture_courses.id (ON DELETE CASCADE)
  lecture_materials.lecture_id         -> lectures.id (ON DELETE CASCADE)

Студенты и группы:
  student_groups.specialty_id          -> specialties.id (ON DELETE RESTRICT)
  student_groups.department_id         -> departments.id (ON DELETE RESTRICT)
  students.group_id                    -> student_groups.id (ON DELETE RESTRICT)

Расписание и посещаемость:
  schedule.lecture_id                  -> lectures.id (ON DELETE RESTRICT)
  schedule.group_id                    -> student_groups.id (ON DELETE RESTRICT)
  attendance.schedule_id               -> schedule.id (ON DELETE RESTRICT)
  attendance.student_id                -> students.id (ON DELETE RESTRICT)
```

#### Внешние UUID без FK

```text
attendance.marked_by -> будущая auth-система (nullable UUID)
```

#### Важные физические решения

- `department_specialties` использует составной PK `(department_id, specialty_id)` и `ON DELETE CASCADE`.
- Для одной специальности разрешена только одна primary-кафедра через partial unique index (`WHERE is_primary = true`).
- Для `attendance` используется `PARTITION BY RANGE (week_start_date)` и составной `PRIMARY KEY (id, week_start_date)` с исходящими физическими FK на `schedule.id` и `students.id` (поддерживается в PostgreSQL 16).
- Все остальные FK используют безопасный `ON DELETE RESTRICT`.

### Контракты хранения материалов и поиска (MongoDB и Elasticsearch)

Полный `content_text` и произвольный `metadata` материала хранятся в MongoDB
в коллекции `academic_content.lecture_material_contents`. `_id` документа равен
UUID строки `lecture_materials`, а PostgreSQL `content_ref` явно указывает на
этот документ. `report-service` объединяет обе записи при выдаче материалов.

Elasticsearch содержит только поисковые документы аннотаций лекций и текстовых
материалов (`lectures_ru_v1`). Строгий mapping включает `document_type`,
`lecture_id`, опциональные `material_id` и `content_type`, а также поле
`content`. Аннотация и каждый материал индексируются отдельно.

Ключевые составные ограничения `university_db`:

```text
department_specialties:
  PRIMARY KEY (department_id, specialty_id)
  UNIQUE (specialty_id) WHERE is_primary = true

lectures:
  UNIQUE (course_id, order_number)

attendance:
  PRIMARY KEY (id, week_start_date)
  UNIQUE (schedule_id, student_id, week_start_date)
```

### Redis-проекция студента

PostgreSQL `university_db` остаётся источником истины. Сервисы отчётов
(`report-service`, `group-hours-report-service`) применяют cache-aside для
чтения карточек студентов:

```text
student:card:{student_card_number} -> полный публичный Student JSON
student:id:{student_id}            -> полный публичный Student JSON
TTL = STUDENT_CACHE_TTL_SECONDS (по умолчанию 86400 секунд / 24 часа)
```

При промахе или недоступности Redis выполняется запрос в PostgreSQL; при
доступном Redis кэш автоматически прогревается.

### Neo4j-проекция структуры, студентов и расписания

PostgreSQL `university_db` остаётся источником истины. Единый генератор
(`tools/data-seeder`) проецирует граф из PostgreSQL в Neo4j:

```text
(University)-[:HAS_INSTITUTE]->(Institute)
  -[:HAS_DEPARTMENT]->(Department)
  -[:OFFERS_SPECIALTY]->(Specialty)

(Department)-[:HAS_GROUP]->(StudentGroup)
(StudentGroup)-[:STUDIES_SPECIALTY]->(Specialty)
(StudentGroup)-[:HAS_STUDENT]->(Student)
(StudentGroup)-[:HAS_SCHEDULE]->(Schedule)
```

Курсы, лекции и посещаемость в Neo4j не сохраняются. Узлы имеют уникальные
ограничения по UUID. `room-report-service` и `group-hours-report-service`
используют Neo4j как основную read-модель для обходов групп, активных студентов
и расписания, автоматически переключаясь на PostgreSQL при отказе Neo4j.

## Приложение B. Полная физическая модель PostgreSQL (`university_db`)

Общая модель, правила типов и списки FK приведены в
[приложении A](#приложение-a-полная-логическая-модель-и-контракты-данных).
Здесь приведены дополнительные проверки значений (`CHECK`) и индексы.
PostgreSQL не создаёт индекс на FK автоматически, поэтому необходимые индексы
перечислены явно.

### Учебная структура

#### `universities`

```sql
CHECK (founded_year IS NULL OR founded_year > 0)
```

`name` не является `UNIQUE`: у организаций теоретически могут совпадать названия.

#### `institutes`

```sql
CREATE INDEX ix_institutes_university_id
ON institutes(university_id);
```

#### `departments`

```sql
CREATE INDEX ix_departments_institute_id
ON departments(institute_id);
```

#### `specialties`

```sql
CHECK (degree_level IN ('bachelor', 'master', 'specialist'))
CHECK (duration_years > 0)
```

Отдельный индекс на `code` не нужен: `UNIQUE` создаёт уникальный B-tree индекс.

#### `department_specialties`

Значение по умолчанию для `is_primary` — `false`.

```sql
CREATE INDEX ix_department_specialties_specialty_id
ON department_specialties(specialty_id);

CREATE UNIQUE INDEX uq_specialty_primary_department
ON department_specialties(specialty_id)
WHERE is_primary = true;
```

#### `lecture_courses`

Значения по умолчанию для `lecture_hours`, `practice_hours`, `lab_hours` — `0`.

```sql
CHECK (semester BETWEEN 1 AND 12)
CHECK (total_hours >= 0)
CHECK (lecture_hours >= 0)
CHECK (practice_hours >= 0)
CHECK (lab_hours >= 0)
CHECK (lecture_hours + practice_hours + lab_hours <= total_hours)

CREATE INDEX ix_lecture_courses_specialty_id
ON lecture_courses(specialty_id);
```

#### `lectures`

Значение по умолчанию для `duration_minutes` — `90`, для `tags` — `'[]'::jsonb`.

```sql
CHECK (lecture_type IN ('lecture', 'practice', 'lab'))
CHECK (order_number > 0)
CHECK (duration_minutes > 0)
UNIQUE (course_id, order_number)
```

Отдельный индекс на `course_id` не нужен: его покрывает индекс
`UNIQUE (course_id, order_number)`.

#### `lecture_materials`

```sql
CHECK (content_type IN (
    'text', 'presentation', 'pdf', 'video_link', 'code_sample', 'exercise'
))

CHECK (
    content_ref IS NOT NULL
    OR file_url IS NOT NULL
)

CREATE INDEX ix_lecture_materials_lecture_id
ON lecture_materials(lecture_id);
```

### Студенты и группы

#### `student_groups`

```sql
CHECK (enrollment_year > 0)

CREATE INDEX ix_student_groups_specialty_id
ON student_groups(specialty_id);

CREATE INDEX ix_student_groups_department_id
ON student_groups(department_id);
```

#### `students`

Значение по умолчанию для `status` — `'active'`.

```sql
CHECK (status IN ('active', 'academic_leave', 'expelled', 'graduated'))

CREATE INDEX ix_students_group_id
ON students(group_id);
```

### Расписание

#### `schedule`

Значение по умолчанию для `status` — `'scheduled'`.

```sql
CHECK (end_time > start_time)
CHECK (status IN ('scheduled', 'completed', 'cancelled'))
CHECK (EXTRACT(ISODOW FROM week_start_date) = 1)

CREATE INDEX ix_schedule_lecture_id
ON schedule(lecture_id);

CREATE INDEX ix_schedule_scheduled_date
ON schedule(scheduled_date);

CREATE INDEX ix_schedule_week_start_date
ON schedule(week_start_date);

CREATE INDEX ix_schedule_group_date
ON schedule(group_id, scheduled_date);
```

Отдельный индекс только на `group_id` не требуется: составной индекс
`(group_id, scheduled_date)` покрывает запросы по одной группе.

### Посещаемость

#### `attendance`

Значение по умолчанию для `is_present` — `false`; `marked_at` допускает `NULL`.
Таблица партиционирована `PARTITION BY RANGE (week_start_date)`.

```sql
CHECK (EXTRACT(ISODOW FROM week_start_date) = 1)

CREATE INDEX ix_attendance_schedule_id
ON attendance(schedule_id);

CREATE INDEX ix_attendance_student_id
ON attendance(student_id);

CREATE INDEX ix_attendance_week_start_date
ON attendance(week_start_date);
```

Отдельный составной индекс на `(schedule_id, student_id, week_start_date)` не
нужен: его создаёт `UNIQUE`.

## Приложение C. План наполнения, синхронизации и проверки данных

### 1. Границы работы

Наполнение, синхронизация вторичных проекций и кросс-БД верификация
выполняются единым инструментом `tools/data-seeder`. Брокеры сообщений,
outbox, шардирование и репликация не требуются.

### 2. Архитектурный принцип

Поскольку доменных CRUD-сервисов нет, генератор подключается напрямую к
хранилищам в изолированной сети `database-network`: сначала идемпотентно
записывает источник истины в PostgreSQL (`university_db`) и тексты материалов в
MongoDB (`content_ref`), а затем пересобирает проекции Elasticsearch, Neo4j и
Redis из PostgreSQL:

```text
tools/data-seeder (seed / sync / verify)
  ├── SQL     -> PostgreSQL (university_db, 12 таблиц + партиции attendance) [Source of Truth]
  ├── MongoDB -> academic_content.lecture_material_contents (content_text + metadata)
  ├── HTTP    -> Elasticsearch (lectures_ru_v1, 288 документов)
  ├── Bolt    -> Neo4j (1464 узла и 1496 связей)
  └── Redis   -> student:card:* и student:id:* (1000 карточек)
```

### 3. Целевой набор данных

| Сущность | Объём | Распределение |
|---|---:|---|
| Университеты | 2 | независимые учебные структуры |
| Институты | 4 | по 2 на университет |
| Кафедры | 8 | по 2 на институт |
| Специальности | 8 | по 1 на кафедру |
| Курсы | 16 | по 2 на специальность (семестры 1 и 2) |
| Лекции | 96 | по 6 на курс (1–3 `lecture`, 4–6 `practice`; 1–2 с тегом `специальная-дисциплина`; 1 и 4 с `requirements`) |
| Материалы | 192 | по 2 на лекцию (конспект + практическое задание, в MongoDB по `content_ref`) |
| Документы Elasticsearch | 288 | 96 аннотаций и 192 текстовых материала |
| Группы | 34 | по 17 на университет, не более 30 студентов |
| Студенты | 1000 | ровно по 500 на университет |
| Занятия расписания | 408 | 3 занятия × 4 недели × 34 группы |
| Отметки посещаемости | 4000 | одно занятие в неделю для каждого студента |
| Узлы Neo4j | 1464 | структура, 34 группы, 1000 студентов и 408 занятий |
| Связи Neo4j | 1496 | иерархия, группы, студенты и расписание |

Для каждого университета создаются 16 полных групп по 30 студентов и одна
группа из 20 студентов. Группы равномерно распределяются по специальностям.

### 4. Порядок загрузки

1. Дождаться готовности всех 5 баз данных и завершения `db-migrate`.
2. Идемпотентно создать в `university_db` структуру, курсы, лекции (с тегами и
   техническими требованиями), `lecture_materials` (с `content_ref`), группы,
   студентов и расписание.
3. В короткой транзакции вызвать `ensure_attendance_partition(week)` для всех
   недель расписания и выполнить пакетный upsert 4000 отметок посещаемости.
4. Записать 192 документа `content_text` + `metadata` в MongoDB.
5. Пересобрать Elasticsearch (`lectures_ru_v1`), граф Neo4j (пакетными
   `UNWIND ... MERGE`) и прогреть Redis (`student:card:*`, `student:id:*`).
6. Запустить встроенную кросс-БД проверку (`verify`).

### 5. Идемпотентность и воспроизводимость

- Все идентификаторы генерируются детерминированно через `uuid5` от стабильных
  ключей `SEED-*`.
- Все записи в PostgreSQL выполняются через `ON CONFLICT DO NOTHING / DO UPDATE`
  (включая партиционированную таблицу `attendance`).
- Повторный запуск `seed-data` не создаёт дубликатов и не меняет итоговые
  количества.
- Команда `sync-projections` пересобирает Elasticsearch, Neo4j и Redis из
  текущего состояния PostgreSQL + MongoDB без изменения исходных таблиц.
- Даты расписания фиксированы и начинаются с понедельника `2026-09-07`.

### 6. Подключение и запуск

Генератор оформлен тремя сервисами Docker Compose в профиле `tools` в сети
`database-network`:

```bash
docker compose up -d --build
docker compose --profile tools build seed-data sync-projections verify-data
docker compose --profile tools run --rm seed-data
docker compose --profile tools run --rm verify-data
```

Для пересборки вторичных проекций из PostgreSQL:

```bash
docker compose --profile tools run --rm sync-projections
```

### 7. Проверки готовности

- `docker compose --env-file .env.example --profile tools config` проходит без ошибок.
- `db-migrate` применяет единую схему с физическими FK и партициями.
- `seed-data` и повторный запуск идемпотентны; `verify-data` подтверждает
  совпадение всех 5 БД (1000 студентов, 34 группы <= 30, 192 документа MongoDB,
  288 документов Elasticsearch и русский поиск по слову `нормализация`, 1464
  узла и 1496 связей Neo4j, ключи Redis `student:card:*` и `student:id:*`).
- `pytest` и `ruff check .` проходят без ошибок, включая тесты primary-путей и
  fallback на PostgreSQL при отказе Elasticsearch, Neo4j и Redis.

## ЛР2: вместимость аудитории

`room-report-service` — отдельный HTTP-контейнер с прямым доступом к PostgreSQL
и Neo4j, доступный через JWT Gateway по `/api/v1/reports/classroom-capacity` и
`/api/v1/reports/courses`.

- Читает курс и занятия из PostgreSQL (`lecture_courses`, `lectures`), проверяет
  соответствие `semester` и `study_year`, вычисляет год набора
  `academic_year - study_year + 1`.
- Получает подходящие группы и число уникальных активных слушателей через обход
  графа Neo4j `(g:StudentGroup {enrollment_year})-[:STUDIES_SPECIALTY]->(:Specialty)`
  и `(g)-[:HAS_STUDENT]->(s:Student {status: 'active'})`. При недоступности
  Neo4j автоматически переключается на SQL-запрос к PostgreSQL
  (`X-Fallback: neo4j->postgresql`).
- Непустые `requirements` определяют подходящие занятия; необязательный
  `equipment_term` — регистронезависимая подстрока. Возвращает полный курс,
  занятия, группы и необходимое количество мест (`required_seats = 0`, если
  подходящих занятий нет).
- В `/api/v1/reports/courses` читает не отменённые узлы `Schedule` за
  календарный год из Neo4j (с fallback на PostgreSQL) и агрегирует даты и
  количество занятий по курсам из PostgreSQL.
- Неизвестный курс даёт `404`; противоречивые параметры — `422`; недоступность
  PostgreSQL — `503`.

## ЛР3: запланированные и посещённые часы группы

`group-hours-report-service` — отдельный HTTP-контейнер с прямым доступом к
Neo4j, Redis и PostgreSQL, доступный через JWT Gateway по
`/api/v1/reports/group-lecture-hours` и `/api/v1/reports/groups`.

- Через обход графа Neo4j получает карточку группы (`404` при отсутствии),
  студентов и расписание группы; при отказе Neo4j выполняет fallback на
  PostgreSQL (`X-Fallback: neo4j->postgresql`).
- Гидратирует полные карточки студентов через Redis cache-aside с fallback и
  прогревом из PostgreSQL (`X-Fallback: redis->postgresql` при отказе Redis).
- Из PostgreSQL загружает спецкурсы выпускающей кафедры группы
  (`lecture_courses.specialty_id = group.specialty_id` и
  `lecture_courses.department_id = group.department_id`), отбирает их лекции
  (`lecture_type = 'lecture'`) и читает партиционированные отметки `attendance` с
  ограничением недель (partition pruning) и проверкой совпадения недель (`503`
  при несогласованности).
- Одна лекция равна 2 академическим часам. Для каждой пары «студент — курс»
  возвращает `planned_hours`, `planned_hours_to_date` (включая день `as_of_date`)
  и `attended_hours` (только завершённые занятия до `min(now, end_of(as_of_date))`
  с `is_present = true`, не раньше `enrollment_date` студента).
