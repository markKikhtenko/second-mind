"""Small rotating technical log. Never persist arbitrary messages or external IDs."""

import asyncio
import json
import threading
from contextlib import suppress
from datetime import UTC, datetime, timedelta
from logging import LogRecord
from logging.handlers import RotatingFileHandler
from pathlib import Path
from uuid import UUID, uuid4

PERIODS = {
    15: "Последние 15 минут",
    60: "Последний час",
    1440: "Последние сутки",
    10080: "Последние 7 дней",
}
COMPONENTS = {
    "core": "Core",
    "desktop": "Desktop",
    "sqlite": "SQLite",
    "runtime": "LM Studio Runtime",
    "llm": "Основная LLM",
    "embedding": "Embedding",
    "whisper": "Whisper",
    "ocr": "OCR",
    "vision": "Vision",
    "telegram": "Telegram",
    "calendar": "Google Calendar",
    "mcp": "MCP",
    "queues": "Фоновые очереди",
    "automations": "Автоматизации",
    "backup": "Резервное копирование",
    "disk": "Диск",
    "ram": "RAM",
    "vram": "VRAM",
    "updates": "Обновления",
}
STATES = {
    "ok": "Работает",
    "disabled": "Отключён пользователем",
    "unset": "Не настроен",
    "offline": "Недоступен",
    "warning": "Предупреждение",
    "error": "Ошибка",
}
# Code is the only description persisted. Render both fields from this fixed dictionary.
REASONS = {
    "connection": ("Нет соединения с сервисом", "Проверьте запуск сервиса, адрес и порт."),
    "address": (
        "Некорректный адрес или порт",
        "Укажите локальный HTTP-адрес сервера LM Studio и порт 1–65535.",
    ),
    "timeout": ("Время ожидания истекло", "Проверьте нагрузку и результат до повтора."),
    "access": ("API отклонил авторизацию", "Проверьте ключ и разрешения."),
    "invalid_api": ("Некорректный ответ API", "Проверьте порт и совместимость API."),
    "missing": ("Модель отсутствует в каталоге", "Проверьте наличие модели в LM Studio."),
    "identifier": (
        "Неверный идентификатор или тип модели",
        "Сверьте идентификатор с каталогом Runtime.",
    ),
    "unloaded": ("Модель не загружена", "При необходимости загрузите её вручную."),
    "loading": ("Идёт загрузка модели", "Дождитесь окончания загрузки."),
    "unknown_load": ("API не сообщает состояние загрузки", "Проверьте модель в LM Studio."),
    "resources": ("Runtime сообщил о нехватке памяти", "Освободите память или уменьшите контекст."),
    "generation": ("Ошибка генерации", "Проверьте журнал Runtime и параметры модели."),
    "busy": ("Модель занята", "Повторите после окончания текущей операции."),
    "polling": ("Polling остановлен", "Проверьте токен и состояние бота."),
    "dns": ("Не удалось разрешить имя узла", "Проверьте DNS и адрес прокси."),
    "tls": ("Сбой защищённого соединения", "Проверьте часы и сертификаты системы."),
    "proxy": ("Прокси недоступен", "Проверьте адрес и авторизацию прокси."),
    "delivery": ("Есть недоставленные сообщения", "Проверьте Outbox и чат перед повтором."),
    "queue": ("Есть ошибки фоновых операций", "Проверьте журнал и состояние индекса."),
    "overdue": ("Нет актуальной резервной копии", "Проверьте расписание и место на диске."),
    "space": ("Мало свободного места", "Освободите место на диске данных."),
    "memory": ("Высокое использование памяти", "Проверьте нагрузку на память."),
    "migration": (
        "Набор миграций не соответствует версии",
        "Проверьте версию Core и резервную копию.",
    ),
    "dependency": ("Компонент не установлен или повреждён", "Проверьте комплектность установки."),
    "failed": ("Операция завершилась ошибкой", "Проверьте настройки компонента и журнал событий."),
    "probe": ("Проверка не выполнена", "Повторите проверку и проверьте настройки."),
    "version": ("Версии Desktop и Core различаются", "Перезапустите приложение после обновления."),
}
LEVELS = {"warning": "Предупреждение", "error": "Ошибка", "critical": "Критическая"}
MAX_BYTES = 512 * 1024
BACKUPS = 3
_lock = threading.Lock()


def timestamp(value):
    try:
        # Only UTC timestamps written by the application, never arbitrary strings.
        parsed = datetime.fromisoformat(value)
        if parsed.utcoffset() == timedelta(0):
            return parsed.isoformat()
    except (ValueError, TypeError, OverflowError):
        pass
    return None


class ErrorLog:
    def __init__(self, directory: Path):
        self.path = directory / "logs" / "errors.jsonl"

    def _append(self, event):
        with _lock, suppress(OSError):
            self.path.parent.mkdir(parents=True, exist_ok=True)
            handler = RotatingFileHandler(
                self.path, maxBytes=MAX_BYTES, backupCount=BACKUPS, encoding="utf-8"
            )
            try:
                handler.emit(LogRecord("diagnostics", 40, "", 0, json.dumps(event), (), None))
            finally:
                handler.close()

    async def record(self, component, code, level="error", operation_id=None):
        if component not in COMPONENTS or code not in REASONS or level not in LEVELS:
            return
        await asyncio.to_thread(
            self._append,
            dict(
                time=datetime.now(UTC).isoformat(),
                component=component,
                code=code,
                level=level,
                operation_id=operation_id or uuid4().hex,
            ),
        )

    def _groups(self, minutes, component, level):
        cutoff = datetime.now(UTC) - timedelta(minutes=minutes)
        groups = {}
        for n in range(BACKUPS + 1):
            path = Path(f"{self.path}.{n}") if n else self.path
            with _lock, suppress(OSError):
                with path.open("rb") as stream:
                    lines = stream.read(MAX_BYTES).splitlines()
                for line in reversed(lines):
                    try:
                        item = json.loads(line)
                        when = timestamp(item["time"])
                        part, severity, code = item["component"], item["level"], item["code"]
                        if not when or datetime.fromisoformat(when) < cutoff:
                            continue
                        if (component and component != part) or (level and level != severity):
                            continue
                        if part not in COMPONENTS or severity not in LEVELS:
                            continue
                        cause, action = REASONS[code]
                        operation = UUID(item["operation_id"])
                        if operation.version != 4:
                            continue
                        row = groups.setdefault(
                            (part, severity, code),
                            dict(
                                time=when,
                                component=part,
                                level=severity,
                                code=code,
                                operation_id=operation.hex,
                                cause=cause,
                                action=action,
                                count=0,
                            ),
                        )
                        row["count"] += 1
                    except (KeyError, ValueError, TypeError, AttributeError, RecursionError):
                        continue
        return list(groups.values())

    async def groups(self, minutes, component=None, level=None):
        return await asyncio.to_thread(self._groups, minutes, component, level)
