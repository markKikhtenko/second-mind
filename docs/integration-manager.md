# Integration Manager v0.6.0

Integration Manager — подсистема модульного монолита Second Mind. Она не переносит интеллект в облако и не создаёт отдельный сервис. Core остаётся единственной точкой для SQLite, политик полномочий, журналирования и жизненного цикла подключений.

## Компоненты

- `IntegrationManager` хранит состояние, разрешения, метрики, историю операций и запускает фоновую синхронизацию.
- `OAuthManager` реализует installed-app flow через системный браузер, loopback callback, PKCE и `state`. Токены и Client Secret передаются только `SecretStore`/Windows Credential Manager.
- `GoogleCalendarProvider` вызывает Calendar REST API, обрабатывает refresh, rate limit, `Retry-After`, конфликты ETag, sync token и stale-aware кэш.
- `MCPClientManager` управляет исходящими MCP-сессиями. Входящий `second-mind-mcp` остаётся отдельной границей и не заменяется клиентом.
- `SystemTools` объединяет встроенные, интеграционные и внешние MCP tools. Идентификаторы внешних инструментов namespaced: `mcp__<server>__<tool>` и `integration__google_calendar__<operation>`.

## Состояния

`not_configured`, `disabled`, `connecting`, `connected`, `authorization_required`, `unavailable`, `limited`, `error` сохраняются в SQLite и отображаются без подмены фактических данных.

Подключение не назначает MCP-инструменты агентам. После discovery инструмент остаётся выключенным. Пользователь отдельно включает его и назначает конкретному агенту. Google Calendar использует встроенные календарные tools, но они недоступны до явной настройки permissions, OAuth и включения интеграции.

## Поток внешнего tool call

1. Agent Engine выбирает профиль, Skills и минимальный набор схем.
2. Tool Registry проверяет allowlist агента и `auto`/`confirm`/`deny`.
3. Pydantic или JSON Schema валидирует аргументы.
4. Integration Manager повторно проверяет доступность интеграции и tool.
5. Провайдер выполняет ограниченный вызов с timeout/cancellation/retry.
6. Результат и длительность записываются без секретов; успешность берётся только из провайдера.
7. Результат MCP помечается `trust=untrusted` и не может менять системный prompt или политики.

## Миграция 6

Миграция добавляет `integrations`, `oauth_clients`, `integration_tools`, `integration_operations`, `mcp_servers`, `integration_resources`, `calendar_sync_state` и `calendar_event_cache`. Старые таблицы не переписываются. OAuth/MCP secrets в новых таблицах отсутствуют.

## Работа без сети

Недоступная интеграция не блокирует Core, Desktop, локальные задачи, напоминания, память или Telegram. Чтение календаря может вернуть явно помеченный устаревший кэш. Внешние мутации не считаются выполненными без подтверждённого ответа либо сверки по детерминированному event ID.
