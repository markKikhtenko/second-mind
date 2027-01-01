"""Validated, clock-independent automation rules. All persisted instants are UTC."""

from __future__ import annotations

import json
import math
import operator
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from apscheduler.triggers.cron import CronTrigger
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

Clock = Annotated[str, Field(pattern=r"^(?:[01]\d|2[0-3]):[0-5]\d$")]
Channel = Literal["center", "desktop", "tray", "telegram"]
Event = Literal[
    "task_created",
    "task_updated",
    "task_due",
    "reminder_created",
    "incoming",
    "document_added",
    "memory_updated",
    "integration_changed",
    "automation_done",
]
Source = Literal[
    "local_file","local_folder",
    "morning",
    "evening",
    "week",
    "tomorrow",
    "tasks",
    "overdue",
    "deadlines",
    "reminder",
    "calendar",
    "memory",
    "disk",
    "cpu",
    "ram",
    "core",
    "backup",
    "integrations",
    "outbox",
    "bionic",
    "github",
    "rss",
    "http",
    "json",
    "price",
    "mcp",
    "suggestions",
]
NETWORK = {"github", "rss", "http", "json", "price", "mcp", "bionic"}


class RuleError(ValueError):
    """Safe, user-facing explanation."""


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False, str_strip_whitespace=True)


def zone(name):
    try:
        return ZoneInfo(name)
    except (ValueError, ZoneInfoNotFoundError) as exc:
        raise ValueError("Укажите часовой пояс IANA") from exc


class Options(Strict):
    enabled: bool = True
    timezone: str = "Europe/Moscow"
    suggestions: bool = False
    start: Clock = "00:00"
    end: Clock = "00:00"
    quiet_start: Clock = "23:00"
    quiet_end: Clock = "07:00"
    urgent_override: bool = True
    channels: list[Channel] = ["center", "desktop", "tray", "telegram"]
    importance: int = Field(1, ge=1, le=3)
    hourly: int = Field(12, ge=1, le=100)
    spacing: int = Field(0, ge=0, le=3600)
    network: int = Field(2, ge=1, le=6)
    llm_hourly: int = Field(4, ge=0, le=60)
    min_minutes: int = Field(5, ge=1, le=1440)
    cpu_limit: int = Field(90, ge=1, le=100)
    ram_limit: int = Field(95, ge=1, le=100)
    retention: int = Field(30, ge=1, le=365)
    model_failure: Literal["fallback", "fail"] = "fallback"

    @field_validator("timezone")
    @classmethod
    def validate_zone(cls, v):
        zone(v)
        return v


class Condition(Strict):
    op: Literal[
        "eq",
        "ne",
        "gt",
        "lt",
        "ge",
        "le",
        "contains",
        "excludes",
        "changed",
        "added",
        "removed",
        "approaching",
    ]
    target: float | str | bool | None = Field(default=None, union_mode="smart")
    field: str = Field("value", pattern=r"^[\w.-]{1,80}$")

    @model_validator(mode="after")
    def check(self):
        if self.op not in ("changed", "added", "removed") and self.target is None:
            raise ValueError("Укажите порог")
        if self.op in ("lt", "gt", "le", "ge", "approaching") and type(self.target) is not float:
            raise ValueError("Нужен числовой порог")
        return self


class Automation(Strict):
    name: str = Field(min_length=1, max_length=100)
    description: str = Field("", max_length=400)
    instruction: str = Field("", max_length=1200)
    source: Source = "reminder"
    schedule: Literal[
        "once", "daily", "weekdays", "weekly", "monthly", "interval", "cron", "event", "manual"
    ] = "daily"
    time: Clock = "09:00"
    timezone: str = "Europe/Moscow"
    days: list[Annotated[int, Field(ge=0, le=6)]] = Field(default=[0], min_length=1, max_length=7)
    day: int = Field(1, ge=1, le=31)
    at: datetime | None = None
    minutes: int = Field(60, ge=1, le=525600)
    cron: str = Field("", max_length=96)
    event: Event | None = None
    missed: Literal["skip", "once", "limited"] = "once"
    catchup: int = Field(3, ge=1, le=5)
    conditions: list[Condition] = Field(default=[], max_length=8)
    logic: Literal["and", "or"] = "and"
    mode: Literal["always", "change", "first", "rising", "again", "delta", "error", "silent"] = (
        "always"
    )
    baseline: bool = False
    delta: float = Field(0, ge=0)
    cooldown: int = Field(0, ge=0, le=525600)
    channels: list[Channel] = ["center", "desktop"]
    recipient: str = Field("", pattern=r"^\d{0,19}$")
    importance: int = Field(1, ge=1, le=3)
    endpoint: str = Field("", max_length=512)
    local_http: bool = False
    field: str = Field("value", pattern=r"^[\w.-]{1,80}$")
    unit: str = Field("", max_length=30)
    identity: dict[str, str] = Field(default={}, max_length=12)
    sections: list[Literal["tasks", "calendar", "reminders", "results"]] = [
        "tasks",
        "calendar",
        "reminders",
        "results",
    ]
    memory_query: str = Field("", max_length=160)
    action: Literal["report", "agent", "create_task"] = "report"
    autonomy: int = Field(1, ge=1, le=3)
    agent: str = Field("automation", max_length=100)
    skills: list[str] = Field(default=[], max_length=4)
    tool: str = Field("", max_length=150)
    arguments: dict[str, Any] = Field(default={}, max_length=24)
    timeout: int = Field(45, ge=1, le=300)
    max_calls: int = Field(1, ge=0, le=1)
    max_tools: int = Field(1, ge=0, le=2)
    tokens: int = Field(512, ge=64, le=2048)
    priority: int = Field(1, ge=0, le=5)
    retries: int = Field(1, ge=0, le=3)

    @model_validator(mode="after")
    def validate_config(self):
        z = zone(self.timezone)
        if self.schedule == "once":
            if self.at is None:
                raise ValueError("Укажите дату запуска")
            if self.at.tzinfo is None:
                self.at = self.at.replace(tzinfo=z)
                if self.at.astimezone(UTC).astimezone(z) != self.at:
                    raise ValueError("Местное время отсутствует из-за перехода часов")
        if self.schedule == "cron":
            cron_trigger(self)
        if self.schedule == "event" and not self.event:
            raise ValueError("Выберите событие")
        if self.action == "create_task" and (
            self.autonomy != 3 or not self.instruction or self.schedule == "event"
        ):
            raise ValueError("Создание задачи требует уровня 3, текста и запуска без событий")
        if self.max_tools < int(self.source == "mcp") + int(self.action == "create_task"):
            raise ValueError("Недостаточный лимит вызовов инструментов")
        if self.memory_query and self.action != "agent":
            raise ValueError("Контекст памяти доступен для ответа агента")
        if self.action == "agent" and not self.max_calls:
            raise ValueError("Вызовы модели отключены")
        if self.source == "price" and not (
            self.identity.get("sku") and self.identity.get("currency")
        ):
            raise ValueError("Укажите артикул и валюту источника")
        if self.local_http and self.source != "http":
            raise ValueError("Локальная сеть доступна только для проверки HTTP")
        if len(json.dumps([self.arguments, self.identity])) > 4096:
            raise ValueError("Слишком большие параметры источника")
        return self


def cron_trigger(c):
    z = zone(c.timezone)
    if c.schedule == "cron":
        return CronTrigger.from_crontab(c.cron, timezone=z)
    hour, minute = c.time.split(":")
    kw = {}
    if c.schedule == "weekly":
        kw["day_of_week"] = ",".join(map(str, c.days))
    if c.schedule == "weekdays":
        kw["day_of_week"] = "mon-fri"
    if c.schedule == "monthly":
        kw["day"] = c.day
    return CronTrigger(hour=hour, minute=minute, timezone=z, **kw)


def next_time(c, after):
    after = after.astimezone(UTC)
    if c.schedule in ("event", "manual"):
        return None
    if c.schedule == "once":
        return c.at.astimezone(UTC) if c.at > after else None
    if c.schedule == "interval":
        return after + timedelta(minutes=c.minutes)
    trigger = cron_trigger(c)
    cursor = after + timedelta(seconds=1)
    for _ in range(125):
        candidate = trigger.get_next_fire_time(None, cursor)
        if not candidate:
            raise RuleError("Нет будущих запусков по расписанию")
        instant = candidate.astimezone(UTC)
        local = instant.astimezone(trigger.timezone)
        # APScheduler 3.11.4 normalizes a missing 02:30 to 03:30 before
        # returning it. Check the actual local time against the schedule.
        if (
            instant > after
            and not local.fold
            and all(field.get_next_value(local) == field.get_value(local) for field in trigger.fields)
        ):
            return instant
        cursor = max(cursor, instant) + timedelta(seconds=1)
    raise RuleError("Проверьте расписание и часовой пояс")


def due_slots(c, due, now):
    if due > now:
        return [], due
    missed = now - due > timedelta(seconds=60)
    count = 1 if not missed or c.missed == "once" else c.catchup if c.missed == "limited" else 0
    slots = []
    for _ in range(count):
        if not due or due > now:
            break
        slots.append(due)
        due = next_time(c, due)
    if due and due <= now:
        if c.schedule == "interval":
            step = timedelta(minutes=c.minutes)
            due += step * ((now - due) // step + 1)
        else:
            due = next_time(c, now)
    return slots, due


def window(at, start, end):
    return start <= at < end if start <= end else at >= start or at < end


def lookup(data, path):
    for key in path.split("."):
        if not isinstance(data, dict) or key not in data:
            raise RuleError("Поле источника отсутствует")
        data = data[key]
    if data is None or isinstance(data, float) and not math.isfinite(data):
        raise RuleError("Источник не вернул корректное значение")
    return data


def number(v):
    return type(v) in (float, int) and math.isfinite(v)


def compare(rule, data, previous, now):
    value = lookup(data, rule.field)
    target = rule.target
    if rule.op in ("changed", "added", "removed"):
        if previous is None:
            return False
        old = lookup(previous, rule.field)
        if rule.op == "changed":
            return old != value
        if not isinstance(value, list) or not isinstance(old, list):
            raise RuleError("Ожидался список записей")
        a, b = (old, value) if rule.op == "removed" else (value, old)
        return any(x not in b for x in a)
    if rule.op == "approaching":
        date = datetime.fromisoformat(value)
        return timedelta(0) <= date - now <= timedelta(hours=target)
    if rule.op in ("contains", "excludes"):
        if (
            not isinstance(value, (list, str))
            or isinstance(value, str)
            and not isinstance(target, str)
        ):
            raise RuleError("Ожидался текст или список")
        return (target in value) == (rule.op == "contains")
    if not (number(value) and number(target)) and (
        rule.op not in ("eq", "ne") or type(value) is not type(target)
    ):
        raise RuleError("Несовместимые типы данных")
    return getattr(operator, rule.op)(value, target)


def evaluate(c, data, previous, now):
    results = [compare(r, data, previous, now) for r in c.conditions]
    return not results or (all(results) if c.logic == "and" else any(results))


def should_notify(c, state, data, matched, now):
    if not matched or c.mode in ("silent", "error") or not state and c.baseline:
        return False
    if (
        state
        and state["notified_at"]
        and now - datetime.fromisoformat(state["notified_at"]) < timedelta(minutes=c.cooldown)
    ):
        return False
    if not state:
        return c.mode != "again"
    old = json.loads(state["current"])
    if c.mode == "delta":
        a, b = old["value"], data["value"]
        if not number(a) or not number(b):
            raise RuleError("Для разницы нужны числа")
        return abs(a - b) > c.delta
    return {
        "change": old != data,
        "first": not state["ever_matched"],
        "rising": not state["matched"],
        "again": state["ever_matched"] and not state["matched"],
    }.get(c.mode, True)
