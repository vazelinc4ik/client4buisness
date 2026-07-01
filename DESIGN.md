# Design

## Границы и модель

Сервис владеет workflow согласования, но не workspace, пользователями, публикациями
или сценариями. Поэтому внешние сущности представлены только стабильными ID и не
проверяются сетевыми вызовами: это сохраняет автономность и не создаёт
распределённую транзакцию на пути записи.

`approval_requests` — aggregate root; `approval_request_reviewers` хранит внешний
список согласующих. `audit_log` — неизменяемая история действий, `outbox_events` —
интеграционные события, `idempotency_keys` — сохранённые результаты команд.
Reviewer, audit и outbox несут `workspace_id` явно: это упрощает обязательную
фильтрацию, диагностику и будущую партиционизацию.

Маршрут вызывает сервисный слой в одной SQLAlchemy-транзакции. Создание/переход,
audit, outbox и idempotency response либо фиксируются вместе, либо откатываются.

## Изоляция, права и состояния

Auth-заглушка строит principal из headers. Сначала проверяется равенство workspace
из principal и path, затем permission. Любой запрос к aggregate содержит условие
`id + workspace_id`; поэтому существование записи другого workspace не раскрывается
и возвращается `404`.

State machine допускает только:

```text
pending -> approved
pending -> rejected
pending -> cancelled
```

Решение читает строку с `SELECT ... FOR UPDATE` (PostgreSQL), затем проверяет
`pending`. Конечный aggregate отвечает `409`. Для более высокой конкурентной
нагрузки production-версия может дополнительно применить optimistic version column.

## Idempotency

Ключ scoped по workspace, user, method и фактическому path. SHA-256 считается от
канонического JSON body. Для существующего ключа одинаковый hash воспроизводит
сохранённые status/body, другой — `409`. Уникальный индекс защищает от конкурентной
вставки; победивший результат перечитывается. Записываются только успешные команды:
ошибку можно безопасно исправить и повторить с тем же ключом.

## Audit, outbox и защита данных

Audit фиксирует actor, переход и ограниченные comment/reason. Outbox payload
формируется по allowlist (aggregate ID, workspace, status, actor), а не копированием
request. Общий sanitizer редактирует подозрительные ключи; текстовый sanitizer —
email, URL и присваивания token/secret/password/storage key. Pydantic запрещает
extra fields, raw body не логируется.

Будущий publisher выбирает непубликованные события пакетами (`FOR UPDATE SKIP
LOCKED`), отправляет в Kafka/RabbitMQ/SNS/SQS и ставит `published_at`. Доставка
будет at-least-once, поэтому consumer должен дедуплицировать по event `id`. Retry,
backoff, метрики возраста outbox и dead-letter policy добавляются вместе с worker.

## Компромиссы и production hardening

Локальная auth-модель намеренно не проверяет подписи. В production нужны JWT/mTLS,
централизованная авторизация и correlation ID; rate limiting; structured logging и
метрики без payload; TLS и secret manager; шифрование/retention audit; PostgreSQL
RLS как дополнительная workspace-защита; ограничение размера headers/body;
connection-pool tuning, backup/restore и миграционный pipeline.

SQLite удобен для быстрых тестов, но не моделирует PostgreSQL row locks. Конкурентные
и интеграционные тесты с реальным PostgreSQL должны дополнять unit/API suite.
