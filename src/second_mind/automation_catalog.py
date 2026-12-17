"""Inactive presets shared by the wizard, interpreter and Agent Engine."""

LABELS = {
    "local_file":"Распознать выбранный файл","local_folder":"Индексировать новые файлы папки",
    "morning": "Утренняя сводка",
    "evening": "Вечерняя сводка",
    "week": "План на неделю",
    "tomorrow": "Подготовка к завтра",
    "tasks": "Открытые задачи",
    "deadlines": "Ближайшие сроки",
    "overdue": "Просроченные задачи",
    "reminder": "Напоминание",
    "calendar": "Встречи Google Calendar",
    "memory": "Поиск в памяти",
    "suggestions": "Предложения по обязательствам",
    "bionic": "Доступность Bionic",
    "core": "Состояние Core",
    "backup": "Контроль резервных копий",
    "disk": "Свободное место на диске",
    "cpu": "Загрузка процессора",
    "ram": "Использование памяти",
    "integrations": "Состояние интеграций",
    "outbox": "Очередь Telegram",
    "github": "Релизы GitHub",
    "rss": "Публикации RSS / Atom",
    "http": "Доступность HTTP",
    "json": "Публичный JSON",
    "price": "Мониторинг цены",
    "mcp": "Показатель MCP",
}
SCHEDULES = {
    "daily": "Ежедневно",
    "weekdays": "По будням",
    "weekly": "По дням недели",
    "monthly": "Ежемесячно",
    "interval": "Через интервал",
    "once": "Один раз",
    "event": "По событию",
    "manual": "Вручную",
    "cron": "Cron",
}
EVENTS = {
    "task_created": "Создана задача",
    "task_updated": "Изменена задача",
    "task_due": "Приближается срок задачи",
    "reminder_created": "Создано напоминание",
    "incoming": "Входящее сообщение",
    "document_added": "Добавлен документ",
    "memory_updated": "Изменена память",
    "integration_changed": "Изменена интеграция",
    "automation_done": "Завершено задание",
}
DAYS = ["Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс"]
MODES = {
    "always": "При каждом выполнении",
    "change": "При изменении результата",
    "first": "Первое совпадение",
    "rising": "Переход к совпадению",
    "again": "Повторное совпадение",
    "delta": "Разница больше порога",
    "error": "Только ошибки проверки",
    "silent": "Только журнал",
}
ACTIONS = {
    "report": "Сообщить результат",
    "agent": "Подготовить ответ агента",
    "create_task": "Создать локальную задачу",
}
CHANNELS = {"center": "Центр", "desktop": "Desktop", "tray": "Трей", "telegram": "Telegram"}


def period(c):
    kind = c["schedule"]
    if kind == "weekly":
        return ", ".join(DAYS[i] for i in c["days"]) + " · " + c["time"]
    if kind == "interval":
        return f"Каждые {c['minutes']} мин"
    if kind == "event":
        return EVENTS.get(c["event"], "Событие")
    if kind == "cron":
        return c["cron"]
    if kind == "once":
        return str(c["at"])[:16].replace("T", " ")
    if kind == "manual":
        return "Вручную"
    return (
        SCHEDULES[kind] + (f" · {c['day']} числа" if kind == "monthly" else "") + " · " + c["time"]
    )


def preset(key):
    c = {"source": key, "name": LABELS[key]}
    if key in ("tasks", "overdue", "deadlines", "suggestions"):
        c["sections"] = ["tasks"]
    if key == "calendar":
        c["sections"] = ["calendar"]
    if key == "suggestions":
        c.update(autonomy=2, cooldown=1440)
    if key in ("evening", "tomorrow", "week"):
        c["time"] = "19:00"
    if key == "week":
        c.update(schedule="weekly", days=[6])
    if key in ("overdue", "deadlines", "suggestions", "outbox"):
        c.update(conditions=[{"op": "gt", "target": 0}], mode="change")
    if key in ("github", "rss", "json", "mcp", "integrations", "memory"):
        c.update(mode="change", baseline=True)
    if key in ("local_file","local_folder"):
        c.update(timeout=240,mode="change",retries=0)
    if key == "github":
        c.update(endpoint="markKikhtenko/second-mind")
    if key == "price":
        c.update(field="price", mode="rising", conditions=[{"op": "lt", "target": 30000}])
    if key in ("disk", "cpu", "ram", "backup"):
        c.update(
            mode="rising",
            conditions=[
                {
                    "op": "lt" if key == "disk" else "gt",
                    "target": {"disk": 20, "cpu": 90, "ram": 90, "backup": 48}[key],
                }
            ],
        )
    if key in ("http", "core", "bionic"):
        c.update(mode="rising", conditions=[{"op": "eq", "target": False}])
    return c


READS = [
    "list_automations",
    "search_automations",
    "get_automation",
    "get_automation_history",
    "get_upcoming_runs",
    "get_notifications",
    "get_daily_briefing",
    "get_weekly_review",
    "check_source_status",
]
WRITES = [
    "create_automation",
    "update_automation",
    "pause_automation",
    "resume_automation",
    "run_automation",
    "cancel_automation_run",
    "archive_automation",
    "mark_notification_read",
]
SKILLS = [
    "automation-creation",
    "schedule-parsing",
    "recurring-task-management",
    "trigger-selection",
    "condition-extraction",
    "automation-routing",
    "source-monitoring",
    "change-detection",
    "notification-planning",
    "daily-briefing",
    "weekly-review",
    "commitment-tracking",
    "background-research",
    "proactive-suggestions",
    "automation-result-validation",
]
