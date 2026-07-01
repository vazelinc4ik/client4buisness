# Approval Service

Backend-сервис согласования контента перед публикацией. Он хранит только внешние
идентификаторы workspace, пользователей и источников, изолирует данные по workspace,
контролирует конечные состояния заявки и атомарно пишет audit trail и outbox events.

Стек: Python 3.12+, FastAPI, Pydantic v2, SQLAlchemy 2, Alembic, PostgreSQL/SQLite,
pytest и ruff.

## Локальный запуск

```bash
python -m venv .venv
# Linux/macOS: source .venv/bin/activate
# Windows PowerShell:
.venv\Scripts\Activate.ps1
pip install -e ".[dev]"
alembic upgrade head
uvicorn app.main:app --reload
```

По умолчанию используется `sqlite:///./approval.db`. Другую БД можно задать через
`DATABASE_URL`. Swagger UI доступен на <http://localhost:8000/docs>.

```bash
pytest
ruff check .
```

## Docker

```bash
docker compose up --build
```

Compose поднимает PostgreSQL, ждёт healthcheck, а контейнер приложения выполняет
`alembic upgrade head` и запускает API на <http://localhost:8000>. Остановка:
`docker compose down`; для удаления локального тома БД: `docker compose down -v`.

Миграции вручную:

```bash
DATABASE_URL=postgresql+psycopg://approval:approval@localhost:5432/approval alembic upgrade head
```

## Auth-заглушка

Все бизнес-endpoint требуют три заголовка:

```text
X-Workspace-Id: ws_123
X-User-Id: usr_1
X-Permissions: approval:read,approval:create,approval:decide,approval:cancel
```

Отсутствующие заголовки дают `401`; несовпадение workspace в заголовке и path или
недостаток права — `403`. Права: `approval:read`, `approval:create`,
`approval:decide` (approve/reject) и `approval:cancel`.

Все `POST` также требуют `Idempotency-Key`. Его scope:
workspace + user + HTTP method + path. Повтор идентичного запроса возвращает
сохранённый status/body без новых записей. Тот же ключ с другим body даёт `409`.

## API и примеры

```text
GET  /health
GET  /ready
POST /api/v1/workspaces/{workspace_id}/approval-requests
GET  /api/v1/workspaces/{workspace_id}/approval-requests?limit=20&offset=0
GET  /api/v1/workspaces/{workspace_id}/approval-requests/{request_id}
POST /api/v1/workspaces/{workspace_id}/approval-requests/{request_id}/approve
POST /api/v1/workspaces/{workspace_id}/approval-requests/{request_id}/reject
POST /api/v1/workspaces/{workspace_id}/approval-requests/{request_id}/cancel
```

Общие заголовки в примерах:

```bash
curl -X POST http://localhost:8000/api/v1/workspaces/ws_123/approval-requests \
  -H "Content-Type: application/json" \
  -H "X-Workspace-Id: ws_123" -H "X-User-Id: usr_1" \
  -H "X-Permissions: approval:create" -H "Idempotency-Key: create-pub-123" \
  -d '{"sourceType":"publication","sourceId":"pub_123","title":"Instagram reel draft","description":"Needs final approval","reviewerUserIds":["usr_1","usr_2"]}'

curl -X POST http://localhost:8000/api/v1/workspaces/ws_123/approval-requests/REQUEST_UUID/approve \
  -H "Content-Type: application/json" \
  -H "X-Workspace-Id: ws_123" -H "X-User-Id: usr_1" \
  -H "X-Permissions: approval:decide" -H "Idempotency-Key: approve-REQUEST_UUID" \
  -d '{"comment":"Approved"}'

curl -X POST http://localhost:8000/api/v1/workspaces/ws_123/approval-requests/REQUEST_UUID/reject \
  -H "Content-Type: application/json" \
  -H "X-Workspace-Id: ws_123" -H "X-User-Id: usr_1" \
  -H "X-Permissions: approval:decide" -H "Idempotency-Key: reject-REQUEST_UUID" \
  -d '{"reason":"Brand tone is wrong"}'

curl -X POST http://localhost:8000/api/v1/workspaces/ws_123/approval-requests/REQUEST_UUID/cancel \
  -H "Content-Type: application/json" \
  -H "X-Workspace-Id: ws_123" -H "X-User-Id: usr_1" \
  -H "X-Permissions: approval:cancel" -H "Idempotency-Key: cancel-REQUEST_UUID" \
  -d '{"reason":"Draft was removed"}'
```

Схемы запрещают неизвестные поля (`extra="forbid"`). Raw request bodies не
логируются; audit/outbox содержат allowlist полей, а текст audit дополнительно
редактирует email, URL и похожие на секреты присваивания. Публичные ответы не
содержат внутренних provider payloads, storage keys или credentials.
