# University Reports System

Система аналитических отчётов университета на FastAPI с **прямым доступом
сервисов отчётов к базам данных**, единой базой **PostgreSQL** как источником
истины и полиглотными хранилищами (**MongoDB**, **Elasticsearch**, **Neo4j**,
**Redis**).

- [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) — архитектура, единая схема
  PostgreSQL с физическими FK, полиглотные проекции, стратегия fallback на
  PostgreSQL, контракты отчётов и правила эксплуатации.
- [docs/C4.dsl](docs/C4.dsl) / [docs/DFD.puml](docs/DFD.puml) / [docs/UML.puml](docs/UML.puml) —
  исходники и готовые PNG-схемы (`docs/C4_*.png`, `docs/DFD*.png`, `docs/UML_*.png`).
- [docs/README.md](docs/README.md) — краткая справка по запуску и проверке.

## Состав

| Компонент | Назначение | Используемые БД |
|---|---|---|
| `gateway` | единая внешняя точка (`:8000`), JWT, proxy и объединённый OpenAPI | без БД (config `dev-users.json`) |
| `report-service` | отчёт ЛР1 (минимальная посещаемость лекций), материалы лекции, карточка студента | Elasticsearch, MongoDB, PostgreSQL, Redis |
| `room-report-service` | отчёт ЛР2 (вместимость аудиторий и список запланированных курсов) | PostgreSQL, Neo4j |
| `group-hours-report-service` | отчёт ЛР3 (плановые и посещённые часы по группе) и список групп | Neo4j, Redis, PostgreSQL |
| `db-migrate` | единые Alembic-миграции схемы `university_db` | PostgreSQL |
| `tools/data-seeder` | единый идемпотентный генератор, синхронизатор проекций и верификатор всех 5 БД | PostgreSQL, MongoDB, Elasticsearch, Neo4j, Redis |

Доменных CRUD-микросервисов (`academic`, `student`, `schedule`, `attendance`) в
этой архитектуре нет. Сервисы отчётов доступны только во внутренних Docker-сетях;
снаружи API публикуется через Gateway: `http://localhost:8000`.

## Быстрый запуск

Подготовьте конфигурацию:

```bash
cp .env.example .env
```

Замените как минимум `JWT_SECRET` (минимум 32 символа) и при необходимости
локальные пароли. Затем соберите и запустите контейнеры:

```bash
docker compose up -d --build
docker compose ps
```

После успешных healthcheck:

- Swagger UI: `http://localhost:8000/docs`;
- ReDoc: `http://localhost:8000/redoc`;
- Gateway health: `http://localhost:8000/health`.

## Тестовые данные и синхронизация проекций

Единый генератор (`tools/data-seeder`) пишет структурированные данные напрямую в
PostgreSQL (источник истины), тексты материалов — в MongoDB (`content_ref`), а
затем проецирует данные в Elasticsearch, Neo4j и Redis:

```bash
docker compose --profile tools build seed-data sync-projections verify-data
docker compose --profile tools run --rm seed-data
```

Стандартный набор содержит:

- 2 университета, 4 института, 8 кафедр и 8 специальностей;
- 16 курсов, 96 лекций (с тегами и техническими требованиями) и 192 материала;
- 1000 студентов в 34 группах, не больше 30 человек в группе;
- 408 занятий и 4000 отметок посещаемости (в недельных партициях);
- 192 документа MongoDB и 288 поисковых документов Elasticsearch (`lectures_ru_v1`);
- 1464 узла и 1496 связей Neo4j;
- кэш карточек студентов в Redis (`student:card:*` и `student:id:*`).

Повторный запуск `seed-data` идемпотентен. Пересборка только вторичных проекций
(Elasticsearch, Neo4j, Redis) из текущего PostgreSQL:

```bash
docker compose --profile tools run --rm sync-projections
```

Независимая проверка согласованности всех 5 баз данных:

```bash
docker compose --profile tools run --rm verify-data
```

Объёмы настраиваются переменными `SEED_*` в `.env`.

## Авторизация

Получите JWT-токен (development-аккаунт `api-user` / `api-password`):

```bash
curl -s -X POST http://localhost:8000/api/v1/auth/token \
  -H "Content-Type: application/json" \
  -d '{"username":"api-user","password":"api-password"}'
```
