# Подключение Google Calendar

Second Mind не содержит общего Client Secret и не может зарегистрировать OAuth-приложение вместо пользователя.

## Google Cloud Console

1. Создайте или выберите Google Cloud project.
2. Включите Google Calendar API.
3. Настройте OAuth consent screen. Для External/Testing добавьте свой Google-аккаунт в Test users.
4. Создайте OAuth Client ID с типом **Desktop app**.
5. Скопируйте Client ID и, если показан, Client Secret.

Официальные требования: [OAuth 2.0 for Desktop Apps](https://developers.google.com/identity/protocols/oauth2/native-app) и [Calendar scopes](https://developers.google.com/workspace/calendar/api/auth).

Важно: у External-приложения со статусом Testing refresh token для Calendar scopes может истечь через 7 дней. Это ограничение Google, а не Second Mind. Для постоянного личного использования настройте подходящий publishing status с учётом требований Google.

## Second Mind Desktop

1. Откройте **Интеграции → Каталог интеграций → Google Calendar**.
2. Введите Client ID/Secret, IANA timezone (`Europe/Moscow`), разрешения read/write и календари синхронизации.
3. При желании задайте длительность обычного события и рабочие часы. Пустое значение означает, что агент обязан уточнить его.
4. Нажмите **Открыть авторизацию**. Системный браузер вернёт результат на временный loopback callback.
5. После статуса `authorized` включите интеграцию и нажмите **Проверить**.

Scopes формируются минимально из выбранных permissions: calendar list read-only, events read-only или events write и free/busy при разрешённом чтении.

## Синхронизация и конфликты

Первичная синхронизация сохраняет external IDs и `nextSyncToken`; последующие обновления инкрементальны. HTTP 410 сбрасывает истёкший token и выполняет безопасную полную синхронизацию. Удалённые события помечаются удалёнными. ETag предотвращает тихое перезаписывание изменений, сделанных в Google Calendar.

Кэш используется только для чтения и всегда имеет `stale_after`. При недоступном Google интерфейс прямо сообщает, что данные могут быть устаревшими.

## Данные и приглашения

Локальная задача, локальное напоминание и событие Google остаются разными сущностями. Existing tasks не экспортируются автоматически. `sendUpdates=none` применяется по умолчанию; приглашения требуют явного намерения и backend confirmation policy.
