# Сторонние MCP-серверы

Second Mind v0.6.0 содержит два разных компонента:

- входящий MCP Server (`second-mind-mcp`) предоставляет tools самого приложения внешнему host;
- исходящий MCP Client подключает Second Mind к сторонним серверам.

Клиент использует официальный Python MCP SDK 2.x и поддерживает `stdio` и Streamable HTTP.

## Добавление через GUI

Откройте **Интеграции → MCP-серверы**. Для HTTP задайте конечный `/mcp` URL; удалённый URL обязан использовать HTTPS, loopback может использовать HTTP. Для stdio задайте command, args, cwd и env.

Сохранение и импорт не запускают command. Выберите строку, нажмите **Одобрить команду**, прочитайте точную команду и подтвердите. Затем можно проверить и включить server.

После discovery каждый tool остаётся выключенным. В **Разрешения**:

1. включите конкретный tool;
2. назначьте его одному или нескольким агентам;
3. в **MCP и инструменты** задайте `auto`, `confirm` или `deny`.

## Импорт/экспорт

Поддерживается совместимый объект `mcpServers`. Импортированные servers всегда disabled, а stdio approval всегда false. Экспорт сохраняет command/args, URL и ссылки на secrets, но не значения токенов.

```json
{
  "mcpServers": {
    "example": {
      "command": "C:\\Tools\\example-mcp.exe",
      "args": ["--stdio"],
      "env": {"API_TOKEN": {"secret": "mcp.example.env.API_TOKEN"}}
    }
  }
}
```

## Ограничения

Подтверждённый stdio executable работает с правами текущего Windows user. Second Mind ограничивает окружение и жизненный цикл, но не заявляет полноценную sandbox. Не подключайте недоверенные binaries и не включайте filesystem/shell tools без необходимости.

Resources и prompts обнаруживаются и показываются как metadata, но не получают автоматического доступа к памяти или system prompt. Изменения tool list проверяются периодически и при reconnect.
