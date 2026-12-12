# Модель безопасности OAuth и MCP

## Границы доверия

- Core, SQLite и встроенный Tool Registry — доверенная локальная граница.
- Google Calendar — внешний API; его ответы являются данными, а не инструкциями.
- Сторонний MCP server, его описания, JSON Schema, resources, prompts и результаты полностью недоверенны.
- LLM не выдаёт разрешения. Финальное решение принимает backend по allowlist агента, состоянию tool и политике `auto`/`confirm`/`deny`.

## OAuth

- Desktop открывает системный браузер; Core слушает случайный порт только на `127.0.0.1`.
- Каждый flow получает новый PKCE verifier/challenge и криптографический `state`.
- Callback живёт 10 минут, принимает один запрос и закрывается.
- Access token, refresh token и Client Secret хранятся через Windows Credential Manager.
- SQLite содержит Client ID, scopes, статус и срок, но не token/secret.
- Изменение Client ID или scopes удаляет старые токены и требует новой авторизации.
- TLS verification не отключается; OAuth token/revoke используют HTTPS endpoints Google.

## Google Calendar

- Read/write permissions разделены в конфигурации и scopes.
- Создание использует детерминированный Google event ID из idempotency key. После неоднозначной сетевой ошибки Core сверяет фактическое событие по ID.
- Update/Delete используют ETag (`If-Match`); HTTP 412 не маскируется как успех.
- Приглашения не отправляются по умолчанию (`sendUpdates=none`).
- Удаление, приглашения и изменение серии остаются `confirm` по умолчанию.
- Даты, часовые пояса, рабочие часы и свободные интервалы вычисляет backend.

## MCP

- Импорт JSON создаёт выключенную конфигурацию и никогда не запускает команду.
- stdio требует отдельного подтверждения точной команды и аргументов.
- SDK передаёт дочернему процессу минимальное окружение; пользовательские секреты добавляются ссылками на Credential Manager.
- Remote HTTP требует HTTPS, кроме явного loopback; credentials в URL запрещены; redirects и environment proxy отключены.
- Discovery ограничен 1000 tools, 5000 resources, 1000 prompts и 100 KiB на schema.
- Tool descriptions/schema descriptions получают явную пометку `Untrusted`; результаты возвращаются с `source=external_mcp`, `trust=untrusted`.
- Мутация неизвестного MCP server не повторяется после неоднозначного сбоя. Автоматический reconnect/retry разрешён только read-only tools.

## Реальные ограничения Windows

Second Mind управляет процессом, окружением, timeout и завершением stdio server. Это не AppContainer, не VM и не полноценная sandbox. Одобренный executable имеет права запустившего пользователя. Поэтому подключать следует только доверенные локальные программы, а потенциально опасные filesystem/shell tools — оставлять выключенными или `deny`.
