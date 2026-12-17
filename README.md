# Second Mind

Локальный персональный ИИ-ассистент для Windows: фоновый Core, современный desktop-интерфейс, Telegram, долговременная память, задачи, документы, локальная речь и MCP.

[English documentation](README.en.md) · [Архитектура](docs/architecture.md) · [Интеграции](docs/integration-manager.md) · [Google Calendar](docs/google-calendar.md) · [MCP Client](docs/mcp-client.md) · [Roadmap](ROADMAP.md) · [Безопасность](SECURITY.md)

> **Версия 0.7.0** добавляет локальные автоматизации, сводки, наблюдение за изменениями и центр уведомлений. В разделе **Автоматизации → Создать** выберите шаблон или напишите «Каждый будний день в 9 утра присылай задачи на сегодня». Проверьте расписание, источники и каналы перед активацией.

[Руководство по автоматизациям](docs/automations.md) · [Proactive Engine и модель данных](docs/proactive-engine.md) · [Результаты проверок](docs/testing/v0.7.0.md)

![Автоматизации](docs/screenshots/v0.7.0/center.png)

Проверки выполняет работающий локальный Core. Во сне и при выключенном ПК своевременный запуск невозможен. После возобновления по умолчанию выполняется одно пропущенное задание на расписание. Telegram использует общую очередь Outbox. Команды /automations, /briefing и /notifications работают в разрешённых личных чатах.

## Интерфейс

| Integration Center | Календарь |
| --- | --- |
| ![Обзор интеграций](docs/screenshots/v0.6.0/integrations-overview.png) | ![Календарь](docs/screenshots/v0.6.0/calendar.png) |
| ![MCP-серверы](docs/screenshots/v0.6.0/mcp-servers.png) | ![Разрешения внешних инструментов](docs/screenshots/v0.6.0/integration-permissions.png) |

| Тёмная тема | Светлая тема |
| --- | --- |
| ![Обзор — тёмная тема](docs/screenshots/overview-dark.png) | ![Обзор — светлая тема](docs/screenshots/overview-light.png) |
| ![Ассистент — тёмная тема](docs/screenshots/assistant-dark.png) | ![Ассистент — светлая тема](docs/screenshots/assistant-light.png) |
| ![Агенты — тёмная тема](docs/screenshots/agents-dark.png) | ![Агенты — светлая тема](docs/screenshots/agents-light.png) |
| ![Skills — тёмная тема](docs/screenshots/skills-dark.png) | ![Skills — светлая тема](docs/screenshots/skills-light.png) |
| ![Agent Playground — тёмная тема](docs/screenshots/playground-dark.png) | ![Agent Playground — светлая тема](docs/screenshots/playground-light.png) |
| ![Хранилище — тёмная тема](docs/screenshots/storage-dark.png) | ![Хранилище — светлая тема](docs/screenshots/storage-light.png) |
| ![Telegram — тёмная тема](docs/screenshots/telegram-dark.png) | ![Telegram — светлая тема](docs/screenshots/telegram-light.png) |
| ![Настройки Telegram — тёмная тема](docs/screenshots/telegram-settings-dark.png) | ![Настройки Telegram — светлая тема](docs/screenshots/telegram-settings-light.png) |

| Memory Center | Граф и модели |
| --- | --- |
| ![Memory Center](docs/screenshots/v0.5.0/memory-center.png) | ![Граф знаний](docs/screenshots/v0.5.0/knowledge-graph.png) |
| ![Карточка сущности](docs/screenshots/v0.5.0/entity-card.png) | ![Настройки embeddings](docs/screenshots/v0.5.0/embedding-settings.png) |

Светлая, тёмная и системная темы используют общие токены цвета, типографики, размеров, отступов и скруглений. SVG-иконки, собственный знак Second Mind и High DPI-настройки одинаково применяются в приложении, трее, установщике и ярлыках Windows.

## Возможности

- Независимый Core на FastAPI, доступный только через loopback, с запуском, остановкой и перезапуском из GUI.
- Сгруппированная сворачиваемая навигация, активные состояния и компактный индикатор Core.
- Dashboard с реальными статусами Core, LM Studio, выбранной LLM, Telegram, Whisper и MCP, а также CPU, RAM, GPU, VRAM, очередью, ошибками и версией.
- Современный ассистент с историей диалогов, Markdown и кодом без обрезания, копированием полного ответа, компактными сворачиваемыми трассировками, текущим этапом, временем и отменой запроса.
- Последовательный Agent Engine: детерминированная маршрутизация простых запросов, профильный агент, релевантные Skills, ограниченный контекст, tool-loop, retry, таймаут, лимит итераций и отмена.
- Семь встроенных профилей включают Personal, Memory, Task, Calendar, Document, Technical и Automation Agent. Профили можно создавать, редактировать, клонировать, импортировать, экспортировать, отключать и восстанавливать.
- 57 встроенных стандартных `SKILL.md` с YAML frontmatter, включая знания, календарное планирование, free/busy, integration routing, MCP discovery, подтверждения и проверку внешних данных. Пользовательские Skills и переопределения встроенных версий находятся в каталоге данных и сохраняются при обновлении.
- Progressive disclosure: модель сначала получает краткий каталог выбранных Skills, а полные инструкции загружаются только для релевантных навыков; все агенты используют общий LM Studio Runtime.
- Backend-политики инструментов `auto`, `confirm` и `deny`, строгая валидация аргументов, Dry Run, журнал вызовов и подтверждения в Desktop/Telegram.
- Agent Playground и мониторинг показывают выбранного агента, модель, Skills, фактические этапы, инструменты, время и доступную статистику токенов без раскрытия скрытых рассуждений.
- Поиск, фильтрация, сортировка, карточки и CRUD для задач, памяти, проектов, документов, входящих и календарных напоминаний. `search_tasks` находит внутренний ID по человеческому названию.
- Задачи различают календарный `due_date` и точный `due_at`: относительные даты и дни недели вычисляет backend Date Resolver, а время не назначается, если пользователь его не указал.
- Integration Center управляет Google Calendar и сторонними MCP-серверами без ручного редактирования JSON, PowerShell или установки Python-пакетов.
- Google Desktop OAuth использует системный браузер, loopback callback, PKCE/state и автоматический refresh; token, refresh token и Client Secret остаются в Windows Credential Manager.
- Календарь имеет режимы день, неделя, месяц и список, показывает источник и свежесть, не смешивает задачи/напоминания с внешними событиями и поддерживает read/write permissions.
- Calendar Agent ищет события по человеческому описанию, создаёт, переносит и удаляет подтверждённые Google события, проверяет занятость и рассчитывает свободные интервалы backend-кодом.
- Исходящий MCP Client поддерживает stdio и Streamable HTTP официального SDK 2.x, discovery tools/resources/prompts, reconnect, cancellation и периодическое обнаружение изменений.
- Импортированный stdio server никогда не запускается автоматически: пользователь подтверждает точную команду, включает отдельные tools и назначает их агентам. Это управление процессом, а не заявленная sandbox-изоляция Windows.
- Получение моделей по введённому, ещё не сохранённому адресу LM Studio/Bionic, отдельная проверка подключения, фактические model ID и статусы, автопрогрев с выключателем и Reasoning Effort для GPT-OSS.
- Memory Engine хранит факты, предпочтения, решения, планы и технические знания с источником, актуальностью, уверенностью, важностью и обратимой историей версий.
- Entity Registry поддерживает алиасы, типизированные связи, ручное объединение/разделение и локальный интерактивный граф без отдельной графовой СУБД.
- Независимая embedding-модель использует локальный OpenAI-compatible `/v1/embeddings`; Nomic получает раздельные `search_query:`/`search_document:` префиксы.
- Гибридный поиск объединяет точное совпадение, FTS5, лексическое сходство, сущности и cosine similarity через Reciprocal Rank Fusion. При недоступной embedding-модели автоматически остаётся FTS/лексический поиск.
- RAG передаёт модели только ограниченный, помеченный как недоверенные данные контекст и сохраняет provenance использованных источников.
- Документы TXT, Markdown, PDF с текстовым слоем, DOCX, JSON, YAML, CSV, логи и конфигурации локально разбиваются на чанки и индексируются с указанием страницы/раздела, если они доступны.
- SQLite WAL, версионируемые миграции, FTS5, дедупликация, локальные embeddings и вложения.
- Storage Manager: метрики, `integrity_check`, безопасный `VACUUM`, очистка временных файлов, экспорт, перенос хранилища, резервные копии и восстановление.
- Telegram allowlist и личные чаты, long polling, системные команды без LLM, индикация обработки, безопасный HTML из Markdown и диалоги с `/new`/`/cancel`.
- Персистентные Telegram inbox/outbox в SQLite: обработка отделена от доставки, временные сетевые ошибки используют ограниченный exponential backoff с jitter/RetryAfter, а готовый ответ повторяется из GUI без нового инференса.
- Метаданные и вложения Telegram скачиваются с verified TLS и повторами 2/4/8 секунд; незавершённое скачивание сохраняется в inbox и возобновляется после восстановления сети или перезапуска Core.
- Отдельный прямой, HTTP- или SOCKS5-режим Telegram; логин и пароль прокси хранятся в Windows Credential Manager, а локальные LM Studio/MCP-запросы через него не проходят.
- Speech runtime закреплён на `faster-whisper 1.2.1 + PyAV 18.1.1`; версии PyAV/FFmpeg видны в диагностике, а установщик содержит FFmpeg DLL и Silero VAD.
- Входящий MCP Server предоставляет задачи, память, документы и календарные tools; исходящий MCP Client подключает сторонние servers, не смешивая две роли.
- Секреты в Windows Credential Manager; открытые экспорт и backup не содержат токены.
- Подписанные обновления с SHA-256, Ed25519, backup, health-check и автоматическим откатом.

## Установка Windows

Скачайте `Second-Mind-Setup-0.7.0.exe` из [GitHub Releases](https://github.com/markKikhtenko/second-mind/releases). Python и командная строка не нужны: установщик включает Core, Desktop, входящий/исходящий MCP runtime, updater, библиотеку Skills, HTTP/TLS/SOCKS runtime и остальные зависимости.

Установщик создаёт ярлык в меню «Пуск», предлагает ярлык рабочего стола и автозапуск Core. При обновлении существующие ярлыки и автозапуск не пересоздаются и не меняются; удалённый пользователем ярлык не возвращается. Программа устанавливается для текущего пользователя, а данные находятся отдельно в `%LOCALAPPDATA%\Second Mind\Second Mind`, поэтому обычная переустановка или удаление приложения их не стирает.

## Хранилище и резервные копии

Раздел «Хранилище» показывает расположение и схему БД, размеры SQLite, вложений и резервных копий, количество записей, свободное место, целостность и дату последнего backup.

Резервная копия создаётся через SQLite Backup API и остаётся консистентной при включённом WAL. Архив включает базу, embeddings, очередь индексации, историю знаний, сущности, конфигурацию без секретов и пользовательские вложения. Экспорт базы знаний доступен в JSON и читаемом Markdown. Удалённые сведения могут оставаться в ранее созданных резервных копиях. Подробности: [docs/storage.md](docs/storage.md).

## Обновления и восстановление

Существующий механизм v0.2 сохранён. Отдельный updater повторно проверяет подпись и SHA-256, останавливает процессы, создаёт резервную копию приложения и SQLite, устанавливает новую версию и проверяет точную версию Core. Если установка или health-check не проходят, предыдущая версия и база автоматически восстанавливаются.

Журнал транзакции находится в `%LOCALAPPDATA%\Second Mind\Second Mind\updates\update.log`. CI проверяет чистую установку, отдельную updater-транзакцию и обновление с предыдущего стабильного релиза с сохранением данных и настроек.

## Запуск для разработки

Требования: Windows 10/11, Python 3.11–3.14, LM Studio Runtime 0.4+ или совместимый локальный API.

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -e ".[desktop,speech,dev]"
second-mind-desktop
```

GUI запускает Core отдельным фоновым процессом. Swagger доступен только локально по `http://127.0.0.1:8765/docs`.

## Настройка

1. В Bionic/LM Studio включите Local Server (типовое значение `http://127.0.0.1:1235`) и загрузите LLM с tool-use.
2. Запустите `second-mind-desktop` и пройдите мастер.
3. Для Telegram укажите token BotFather и собственный числовой User ID; пустой allowlist блокирует запуск бота. При необходимости выберите отдельный HTTP/SOCKS5-прокси и проверьте соединение прямо в настройках.
4. Выберите Whisper-модель и вычислительное устройство. Загрузка выполняется только после явного действия.
5. Проверьте реальные статусы на странице «Обзор».
6. В «Настройки → Модели ИИ» независимо выберите основную LLM и embedding-модель. Рекомендуемая модель — `text-embedding-nomic-embed-text-v1.5`.
7. В Memory Center проверьте очередь индексации и при необходимости запустите контролируемую переиндексацию.
8. В «Интеграции» настройте собственный Google Desktop OAuth Client или добавьте MCP server. Подробности: [Google Calendar](docs/google-calendar.md) и [сторонние MCP-серверы](docs/mcp-client.md).

## MCP

```json
{
  "mcpServers": {
    "second-mind": {
      "command": "C:\\path\\to\\second-mind-mcp.exe"
    }
  }
}
```

Для dev-установки используйте `python -m second_mind.mcp_server`. Актуальную конфигурацию возвращает `GET /api/mcp/config`.

Входящий MCP Server использует тот же Tool Registry, строгие схемы и backend-политики, что Desktop и Telegram. Исходящий клиент настраивается в Integration Center; внешние tools имеют namespaced IDs и не назначаются агентам автоматически. Second Mind не вызывает недокументированные API Bionic: совместимость обеспечивается стандартными `SKILL.md`, OpenAI-compatible tool calling LM Studio Runtime и официальным MCP SDK.

## Границы v0.7.0

Релиз не добавляет облачное интеллектуальное ядро, автономное управление компьютером, браузерного агента, микросервисы или серверную СУБД. MCP stdio управляется как дочерний процесс, но не изолируется полноценной Windows sandbox. Реальная Google-интеграция требует OAuth Client пользователя; отсутствие этих данных не подменяется mock-успехом. PDF без текстового слоя и изображения по-прежнему требуют отдельного OCR-компонента.

## Проверка и сборка

```powershell
ruff check .
pytest --cov=second_mind
.\packaging\build.ps1
```

Build создаёт Core, Desktop, MCP, отдельный updater и единый Inno Setup installer. Release workflow повторяет тесты, установочные сценарии, подпись метаданных и публикацию GitHub Release.

Лицензия: Apache-2.0.
