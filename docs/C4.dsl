# https://playground.structurizr.com/
workspace "University Reports System" "C4-модель системы аналитических отчётов с прямым доступом к БД и fallback на PostgreSQL" {
    model {
        user = person "Пользователь API" "Получает JWT и запрашивает отчёты ЛР1–ЛР3 через API Gateway."
        operator = person "Оператор (Docker)" "Запускает миграции db-migrate и единый генератор tools/data-seeder (seed / sync / verify)."

        university = softwareSystem "University Reports System" "Единый PostgreSQL (Source of Truth), полиглотные проекции и сервисы отчётов с прямым доступом к БД." {
            gateway = container "API Gateway" "Выдаёт и проверяет JWT, маршрутизирует /api/v1/reports/*, прокидывает X-Request-ID / X-Fallback и объединяет OpenAPI." "Python 3.12, FastAPI" {
                gwAuth = component "Выдача JWT (auth.py)" "Проверяет dev-users.json (Argon2), выдаёт короткоживущий JWT HS256." "PyJWT, pwdlib"
                gwGuard = component "Проверка JWT" "Проверяет подпись, iss, aud, iat, nbf, exp и jti для всех /api/v1/reports/*." "FastAPI Security"
                gwProxy = component "Прокси и OpenAPI (main.py, openapi.py)" "Маршрутизирует запросы к 3 сервисам отчётов, объединяет /openapi.json и прокидывает X-Request-ID, X-Cache, X-Data-Sources, X-Fallback." "FastAPI, httpx"
            }

            reportService = container "report-service (ЛР1)" "Топ-10 минимальной посещаемости лекций, материалы лекции и карточка студента по билету." "Python 3.12, FastAPI" "ReportService" {
                r1Router = component "Lab1 Report Router" "Эндпоинты lowest-attendance, lectures/{id}/materials, students/by-card/{card}; ранжирование Fraction, заголовки X-Data-Sources / X-Fallback." "FastAPI"
                r1Elastic = component "ElasticLectureStore" "Composite aggregation по lectures_ru_v1 (words / phrase); при отказе запускает fallback на PostgreSQL + MongoDB." "elasticsearch-py"
                r1Mongo = component "MongoMaterialStore" "Чтение content_text и metadata материалов по lecture_materials.content_ref." "PyMongo Async"
                r1Redis = component "RedisStudentCache" "Cache-aside карточек student:id:* и student:card:* с автоматическим fallback на PostgreSQL." "redis.asyncio"
                r1Pg = component "PostgreSQL Repo + Fallback" "Лекции, расписание, группы, партиции attendance (partition pruning) и fallback при отказе ES / Redis." "SQLAlchemy, asyncpg"
            }

            roomReportService = container "room-report-service (ЛР2)" "Расчёт необходимой вместимости аудиторий и список курсов по расписанию года." "Python 3.12, FastAPI" "ReportService" {
                r2Router = component "Lab2 Report Router" "Эндпоинты classroom-capacity и courses; валидация семестра/года, фильтр equipment_term, заголовки X-Fallback." "FastAPI"
                r2Neo = component "Neo4jGraphStore" "Обход Specialty <- StudentGroup -> active Student и не отменённых Schedule года." "neo4j async"
                r2Pg = component "PostgreSQL Repo + Fallback" "Чтение lecture_courses и lectures.requirements; автоматический SQL fallback при отказе Neo4j." "SQLAlchemy, asyncpg"
            }

            groupHoursService = container "group-hours-report-service (ЛР3)" "Расчёт плановых и посещённых академических часов группы (×2 ч/лекция) и список групп." "Python 3.12, FastAPI" "ReportService" {
                r3Router = component "Lab3 Report Router" "Эндпоинты group-lecture-hours и groups; расчёт planned_hours, planned_hours_to_date и attended_hours на as_of_date." "FastAPI"
                r3Neo = component "Neo4jGraphStore" "Обход StudentGroup -> Student и Schedule, список групп; fallback на PostgreSQL." "neo4j async"
                r3Redis = component "RedisStudentCache" "Пакетный cache-aside карточек student:id:* с прогревом и fallback на PostgreSQL." "redis.asyncio"
                r3Pg = component "PostgreSQL Repo + Fallback" "Чтение lecture_courses (department_id == group.department_id), lectures, партиций attendance (partition pruning) и fallback при отказе Neo4j / Redis." "SQLAlchemy, asyncpg"
            }

            migrate = container "db-migrate" "Применяет единую Alembic-миграцию: 12 таблиц, физические FK, партиции attendance и ensure_attendance_partition()." "Alembic, SQLAlchemy" "Tool"

            seeder = container "tools/data-seeder" "Единый генератор (seed), синхронизатор проекций (sync) и кросс-БД верификатор всех 5 хранилищ (verify)." "Python 3.12 async" "Tool" {
                genConfig = component "SeedConfig" "Читает параметры SEED_* и генерирует детерминированные uuid5." "Python dataclass"
                genPgMongo = component "Postgres & Mongo Seeder" "Идемпотентный upsert 12 таблиц + партиций в PG, 192 материалов в MongoDB и чтение эталона." "SQLAlchemy, PyMongo"
                genSync = component "Projection Sync" "Пересобирает Elasticsearch (lectures_ru_v1), Neo4j (UNWIND MERGE) и Redis из эталона." "ES, Neo4j, Redis"
                genVerify = component "Cross-DB Verifier" "Запускает кросс-БД сверку объёмов, поиска, графа и кэша по всем 5 хранилищам." "Python async"
            }

            postgres = container "PostgreSQL (university_db)" "Единый источник истины: 12 таблиц, физические FK, партиции attendance + fallback." "PostgreSQL 16" "Database"
            mongo = container "MongoDB (academic_content)" "Коллекция lecture_material_contents: content_text и metadata по content_ref." "MongoDB 7" "Database"
            search = container "Elasticsearch (lectures_ru_v1)" "Полнотекстовый индекс аннотаций и материалов с русским стеммером lecture_russian." "Elasticsearch 8.16" "Database"
            neo = container "Neo4j" "Графовая read-модель: структура университета, группы, студенты и расписание." "Neo4j 5" "Database"
            redis = container "Redis" "Cache-aside карточек студентов student:card:* и student:id:*." "Redis 7" "Database"
        }

        # Пользователь и Gateway (одна чистая связь на каждый сервис отчётов)
        user -> gwAuth "Получает JWT" "HTTP POST /api/v1/auth/token"
        user -> gwProxy "Запрашивает отчёты ЛР1–ЛР3 и Swagger UI" "HTTP GET · Bearer JWT"

        gwProxy -> gwGuard "Проверяет JWT" "FastAPI Depends"
        gwProxy -> r1Router "Маршрутизирует ЛР1 и читает OpenAPI" "HTTP :8000"
        gwProxy -> r2Router "Маршрутизирует ЛР2 и читает OpenAPI" "HTTP :8000"
        gwProxy -> r3Router "Маршрутизирует ЛР3 и читает OpenAPI" "HTTP :8000"

        # Компоненты report-service (ЛР1)
        r1Router -> r1Elastic "1. Поиск лекций"
        r1Router -> r1Mongo "2. Материалы"
        r1Router -> r1Redis "3. Кэш студентов"
        r1Router -> r1Pg "4. SQL + fallback"
        r1Elastic -> r1Pg "Fallback при отказе ES" "X-Fallback" "Fallback"
        r1Redis -> r1Pg "Fallback при miss / отказе Redis" "X-Fallback" "Fallback"
        r1Elastic -> search "Composite search (words / phrase)" "HTTP / JSON"
        r1Mongo -> mongo "get_many по UUID" "MongoDB wire"
        r1Redis -> redis "MGET / GET / SET" "RESP / TCP"
        r1Pg -> postgres "SQL + partition pruning + fallback" "SQL / asyncpg"

        # Компоненты room-report-service (ЛР2)
        r2Router -> r2Neo "1. Группы, активные, расписание года"
        r2Router -> r2Pg "2. Курсы, требования + fallback"
        r2Neo -> r2Pg "Fallback при отказе Neo4j" "X-Fallback" "Fallback"
        r2Neo -> neo "Cypher-обход Specialty <- Group -> Student / Schedule" "Cypher / Bolt"
        r2Pg -> postgres "SQL (lecture_courses, lectures + fallback)" "SQL / asyncpg"

        # Компоненты group-hours-report-service (ЛР3)
        r3Router -> r3Neo "1. Группа, студенты, расписание"
        r3Router -> r3Redis "2. Кэш студентов"
        r3Router -> r3Pg "3. Курсы, теги, attendance + fallback"
        r3Neo -> r3Pg "Fallback при отказе Neo4j" "X-Fallback" "Fallback"
        r3Redis -> r3Pg "Fallback при miss / отказе Redis" "X-Fallback" "Fallback"
        r3Neo -> neo "Cypher-обход StudentGroup -> Student / Schedule" "Cypher / Bolt"
        r3Redis -> redis "MGET / SET" "RESP / TCP"
        r3Pg -> postgres "SQL + partition pruning + fallback" "SQL / asyncpg"

        # Миграции и единый генератор (строго по 1 связи к каждой БД для чистого L2)
        operator -> migrate "Запускает миграции" "Docker Compose up"
        operator -> genConfig "Запускает seed / sync / verify" "Docker Compose --profile tools"

        migrate -> postgres "Alembic upgrade head (12 таблиц, FK, партиции)" "SQL / asyncpg"
        genConfig -> genPgMongo "Передаёт SeedConfig"
        genPgMongo -> genSync "Передаёт эталонный снимок"
        genSync -> genVerify "Передаёт статус проекций"
        genVerify -> genPgMongo "Сверяет эталон PG и MongoDB"

        genPgMongo -> postgres "Upsert 12 таблиц, партиций и сверка" "SQL / asyncpg"
        genPgMongo -> mongo "Запись и сверка 192 материалов" "MongoDB wire"
        genSync -> search "Пересборка и сверка lectures_ru_v1" "HTTP / bulk"
        genSync -> neo "Синхронизация и сверка графа" "Cypher / Bolt"
        genSync -> redis "Прогрев и сверка кэша" "RESP / pipeline"
    }

    views {
        systemContext university "L1_Context" {
            title "C4 Level 1 — Контекст University Reports System"
            include *
            autoLayout lr 300 120
        }

        container university "L2_Reports" {
            title "C4 Level 2 — Контейнеры: онлайн-отчёты (прямой доступ к БД + fallback)"
            include user gateway reportService roomReportService groupHoursService postgres mongo search neo redis
            autoLayout lr 320 120
        }

        container university "L2_DataPrep" {
            title "C4 Level 2 — Контейнеры: миграции и единый генератор данных"
            include operator migrate seeder postgres mongo search neo redis
            autoLayout lr 320 120
        }

        component gateway "L3_Gateway" {
            title "C4 Level 3 — Компоненты API Gateway"
            include *
            autoLayout lr 280 120
        }

        component reportService "L3_Lab1" {
            title "C4 Level 3 — Компоненты report-service (ЛР1)"
            include *
            autoLayout lr 280 120
        }

        component roomReportService "L3_Lab2" {
            title "C4 Level 3 — Компоненты room-report-service (ЛР2)"
            include *
            autoLayout lr 280 120
        }

        component groupHoursService "L3_Lab3" {
            title "C4 Level 3 — Компоненты group-hours-report-service (ЛР3)"
            include *
            autoLayout lr 280 120
        }

        component seeder "L3_Seeder" {
            title "C4 Level 3 — Компоненты tools/data-seeder"
            include *
            autoLayout lr 280 120
        }

        styles {
            element "Person" {
                shape Person
                background #083f75
                color #ffffff
            }
            element "Software System" {
                background #1061b0
                color #ffffff
            }
            element "Container" {
                background #2074a1
                color #ffffff
            }
            element "ReportService" {
                shape Hexagon
                background #2074a1
                color #ffffff
            }
            element "Component" {
                background #c4e5f8
                color #142f42
            }
            element "Tool" {
                background #2e7d32
                color #ffffff
            }
            element "Database" {
                shape Cylinder
                background #1b4f72
                color #ffffff
            }
            relationship "Fallback" {
                dashed true
                color #9a7d0a
            }
        }
    }
}
