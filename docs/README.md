# University Reports System

Аналитический backend университетской системы на FastAPI с прямым доступом
сервисов отчётов к PostgreSQL, MongoDB, Elasticsearch, Neo4j и Redis.

- [ARCHITECTURE.md](ARCHITECTURE.md) — контейнеры отчётов, единая модель
  данных PostgreSQL, полиглотные проекции и архитектурные правила.

## Состав

| Компонент | Назначение |
|---|---|
| `gateway` | единая внешняя точка, JWT, proxy и объединённый OpenAPI |
| `report-service` | отчёт ЛР1 по минимальной посещаемости лекций + материалы и карточка студента |
| `room-report-service` | отчёт ЛР2 по вместимости аудиторий и курсам в расписании |
| `group-hours-report-service` | отчёт ЛР3 по плановым и посещённым часам группы |
| `db-migrate` | миграции единой базы `university_db` |
| `tools/data-seeder` | идемпотентное заполнение, синхронизация проекций и проверка всех 5 БД |

## Быстрый запуск

```bash
cp .env.example .env
docker compose up -d --build
docker compose --profile tools build seed-data sync-projections verify-data
docker compose --profile tools run --rm seed-data
docker compose --profile tools run --rm verify-data
```

После запуска:

- Swagger UI: `http://localhost:8000/docs`;
- ReDoc: `http://localhost:8000/redoc`;
- Gateway health: `http://localhost:8000/health`.
