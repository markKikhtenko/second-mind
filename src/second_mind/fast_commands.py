"""Shared direct commands for an authenticated Desktop or Telegram conversation."""

import asyncio
import contextlib
import json
import re
import secrets
import time
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta

from . import __version__
from .automation_catalog import period
from .automation_rules import zone
from .tools import ToolContext
from .user_errors import NO_MODEL, OFFLINE, TIMEOUT
from .workspace_records import dump

COMMANDS = {
    "start": "Начало работы",
    "help": "Справка",
    "new": "Новый диалог",
    "today": "Дела на сегодня",
    "tomorrow": "Дела на завтра",
    "week": "Планы на неделю",
    "tasks": "Активные задачи",
    "goals": "Активные цели",
    "projects": "Проекты",
    "briefing": "Персональная сводка",
    "automations": "Автоматизации",
    "notifications": "Уведомления",
    "status": "Состояние системы",
    "cancel": "Отменить текущий запрос",
}
TITLES = {
    **COMMANDS,
    "weekend": "Планы на выходные",
    "notes": "Последние заметки",
    "active_projects": "Активные проекты",
    "running": "Выполняющиеся поручения",
    "overdue": "Просрочено",
    "assignments": "Поручения",
    "initiatives": "Инициативы",
    "linked": "Связанные задачи",
    "active": "В работе",
}
QUICK = {
    "что сегодня": "today",
    "что у меня сегодня": "today",
    "что на сегодня": "today",
    "покажи задачи на сегодня": "today",
    "задачи на сегодня": "today",
    "какие планы на сегодня": "today",
    "что у меня завтра": "tomorrow",
    "покажи задачи на завтра": "tomorrow",
    "задачи на завтра": "tomorrow",
    "какие планы на завтра": "tomorrow",
    "а завтра": "tomorrow",
    "на выходных что": "weekend",
    "что на выходных": "weekend",
    "какие планы на выходные": "weekend",
    "какие планы на неделю": "week",
    "планы на неделю": "week",
    "покажи задачи на неделю": "week",
    "какие задачи просрочены": "overdue",
    "покажи просроченные задачи": "overdue",
    "покажи задачи": "tasks",
    "покажи мои задачи": "tasks",
    "покажи последние заметки": "notes",
    "последние заметки": "notes",
    "покажи активные проекты": "active_projects",
    "какие у меня цели": "goals",
    "какие сейчас выполняются поручения": "running",
    "какая модель загружена": "model",
    "состояние системы": "status",
    "покажи остальные": "more",
    "что дальше": "more",
    "какие планы": "today",
    "что завтра": "tomorrow",
    "что по задачам": "tasks",
    "что просрочено": "overdue",
    "какие цели": "goals",
    "покажи проекты": "projects",
    "что ты сейчас делаешь": "active",
    "что у тебя в работе": "active",
    "покажи поручения": "assignments",
    "покажи инициативы": "initiatives",
    "покажи предложения": "initiatives",
    "покажи свои предложения": "initiatives",
}
STATUS = {
    "open": "Открыта",
    "in_progress": "В работе",
    "completed": "Завершено",
    "cancelled": "Отменено",
    "review": "Нужна проверка",
    "ready": "Готово к запуску",
    "running": "Выполняется",
    "paused": "На паузе",
    "limited": "Достигнут лимит",
    "stale": "Устарело",
    "active": "Активен",
    "archived": "В архиве",
}
TASKS = {"today", "tomorrow", "week", "tasks", "overdue", "weekend", "linked"}
JOBS = {"assignments", "active", "running"}
ACTIONS = {
    "complete_task": "Выполнить",
    "update_task": "Перенести на завтра",
    "pause_assignment": "Приостановить",
    "resume_assignment": "Продолжить",
    "cancel_assignment": "Отменить",
    "accept_initiative": "Принять",
    "dismiss_initiative": "Отклонить",
    "postpone_initiative": "Отложить",
}
UUID = re.compile(r"[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}", re.I)
PAGE_SIZE = 4
LIFETIME = timedelta(minutes=30)
STALE = "Данные изменились или кнопка устарела. Откройте список заново."
DENIED = "Действие недоступно. Проверьте привязку профиля и разрешения в Desktop."


def intent(text):
    raw = " ".join(text.casefold().split())
    if raw.startswith("/"):
        name = raw.split()[0].split("@")[0][1:]
        return (
            name
            if name in TITLES
            and name not in {"start", "help", "new", "status", "cancel", "linked", "active"}
            else None
        )
    raw = raw.rstrip("?!.").strip().replace("ё", "е")
    # Correct only known variants of read-only phrases. Never fuzzy-match a write.
    aliases = {
        "чо": "что",
        "че": "что",
        "севодня": "сегодня",
        "сегодя": "сегодня",
        "завтраа": "завтра",
        "завтро": "завтра",
        "покжы": "покажи",
        "покжи": "покажи",
        "задчи": "задачи",
        "задачям": "задачам",
        "задачь": "задач",
        "недлю": "неделю",
    }
    return QUICK.get(" ".join(aliases.get(word, word) for word in raw.split()))


DAY = (
    r"(?:сегодня|завтра|послезавтра|понедельник|вторник|среду|четверг|пятницу|субботу|воскресенье)"
)
MOVE = re.compile(rf"(?:перенеси(?: задачу)?|давай)(?: №?(\d+))? на ({DAY})")
COMPLETE = re.compile(r"(?:заверши задачу(?: №?(\d+))?|сделал[аи]?|это уже готово)")
REMIND = re.compile(rf"напомни ((?:в |во )?{DAY} в (?:[01]?\d|2[0-3]):[0-5]\d) (.+)", re.I)
CREATE = re.compile(r"создай задачу:? (.+)", re.I)
DISCUSSION = re.compile(
    r"\b(?:пример\w*|фраз\w*|команд\w*|кавычк\w*|цитат\w*|обсуди\w*|обсужда\w*|"
    r"как работает|звучит|объясни|переведи|если|означает|значит|написал[аи]?|сказал[аи]?|пишет|говорит|"
    r"не (?:надо|нужно|делай|создавай|выполняй|переноси|завершай)|или|но|вместо|затем|потом)\b",
    re.I,
)
ACTION = re.compile(
    r"\b(?:создай задачу|напомни|перенеси|заверши задачу|отмени последнее|сделал[аи]?|это уже готово)\b",
    re.I,
)


def parse(text):
    if view := intent(text):
        return view, ()
    clean = " ".join(text.strip().rstrip(".!").split())
    lower = clean.casefold().replace("ё", "е")
    for name, pattern in (("move", MOVE), ("complete", COMPLETE)):
        if match := pattern.fullmatch(lower):
            return name, match.groups()
    if lower == "отмени последнее":
        return "undo", ()
    if ACTION.search(clean) and (
        lower.startswith(("не ", "как ", "что будет", "допустим "))
        or DISCUSSION.search(clean)
        or re.search(r'[«»"“”?\n;]', text)
    ):
        return "clarify", ()
    for name, pattern in (("create", CREATE), ("remind", REMIND)):
        if match := pattern.fullmatch(clean):
            body = match.groups()[-1]
            if (
                not re.fullmatch(r"[\w-]+(?: [\w-]+){0,14}", body)
                or ACTION.search(body)
                or re.search(
                    rf"\b(?:{DAY}|и|это|так|вчера|возможно|наверное|может|не|например|шутка|тест|кажд\w*|ежедневно|еженедельно|срок\w*|приоритет\w*|проект\w*)\b",
                    body,
                    re.I,
                )
            ):
                return "clarify", ()
            return name, match.groups()
    if lower.startswith(
        (
            "создай задачу",
            "напомни ",
            "перенеси на ",
            "перенеси задачу на ",
            "давай на ",
            "заверши задачу ",
        )
    ) or lower in {
        "напомни",
        "перенеси",
        "перенеси задачу",
        "заверши",
    }:
        return "clarify", ()
    return None


def public(text):
    text = UUID.sub("…", text)
    if text.lstrip().startswith(("{", "[")):
        try:
            if isinstance(json.loads(text), (list, dict)):
                return "Ответ содержит технические данные. Подробности доступны в Desktop."
        except ValueError:
            pass
    if "Traceback (most recent call last)" in text:
        return "Не удалось выполнить запрос. Проверьте журнал в Desktop."
    return text


def short(value, limit=120):
    value = public(" ".join(str(value or "").split()))
    return value if len(value) <= limit else value[: limit - 1] + "…"


def local_due(task, now):
    if task["due_at"]:
        return datetime.fromisoformat(task["due_at"]).astimezone(now.tzinfo)
    if task["due_date"]:
        return date.fromisoformat(task["due_date"])


def matches(task, view, now):
    due = local_due(task, now)
    day = due.date() if isinstance(due, datetime) else due
    today = now.date()
    if view == "overdue":
        return due is not None and (due < now if isinstance(due, datetime) else day < today)
    if view == "weekend":
        saturday = today + timedelta(days=5 - today.weekday())
        return day in (saturday, saturday + timedelta(days=1))
    if view == "week":
        return day is not None and today <= day < today + timedelta(days=7)
    if view in ("today", "tomorrow"):
        return day == today + timedelta(days=int(view == "tomorrow"))
    return True


@dataclass
class Page:
    text: str
    rows: list = field(default_factory=list)
    actions: dict = field(default_factory=dict)

    def row(self, *buttons):
        row = []
        for label, action in buttons:
            key = secrets.token_urlsafe(16)
            self.actions[key] = action
            row.append([label, key])
        self.rows.append(row)


class FastCommands:
    def __init__(self, chat, transport, user, conversation):
        self.chat = chat
        self.user = user
        self.transport = transport
        self.context = {}
        self.tools = []
        self.outcome = "completed"
        self.conversation = conversation
        self.db = chat.engine.db

    async def owner(self):
        state = await self.chat.profile.state()
        if self.chat.profile.authorized(state, self.transport, self.user):
            return state["generation"]
        return None

    async def call(self, name, args=None, version=None):
        self.tools.append(name)
        agent = (
            "workspace"
            if name in self.chat.tools.workspace_names
            else (
                "automation"
                if name in {"get_notifications", "get_daily_briefing", "list_automations"}
                else "task"
            )
        )
        ctx = ToolContext(
            transport=self.transport,
            user_id=self.user,
            conversation_id=self.conversation,
            agent_id={"search_notes": "memory", "create_reminder": "calendar"}.get(name, agent),
            active_tasks=name == "get_tasks",
            expected_version=version,
        )
        result = await self.chat.tools.execute(name, args or {}, ctx)
        if result.get("timeout"):
            raise TimeoutError
        return result

    async def read(self, name, args=None):
        result = await self.call(name, args)
        if not result.get("ok"):
            raise PermissionError
        return result.get(
            "result", result.get("projects", result.get("notes", result.get("tasks")))
        )

    async def local_time(self):
        engine = self.chat.workspace.engine
        return self.chat.clock().astimezone(zone((await engine.options()).timezone))

    async def items(self, view, now, parent):
        if view in TASKS:
            if view == "linked":
                goal = await self.read("get_goal_progress", {"id": parent["key"]})
                if goal["updated_at"] != parent["version"]:
                    raise ValueError
                linked = set(goal["task"])
            rows = await self.read("get_tasks")
            return [
                r for r in rows if (view != "linked" or r["id"] in linked) and matches(r, view, now)
            ]
        if view == "notes":
            return await self.read("search_notes", {"limit": 12})
        if view in ("projects", "active_projects"):
            projects = await self.read("get_projects", {"limit": 100})
            return [r for r in projects if view == "projects" or r["status"] == "active"]
        if view == "running":
            return [r for r in await self.read("list_assignments") if r["status"] == "running"]
        if view == "goals":
            return [r for r in await self.read("list_goals") if r["status"] == "active"]
        if view in JOBS:
            return [
                r
                for r in await self.read("list_assignments")
                if view == "assignments" or r["status"] not in ("completed", "cancelled", "stale")
            ]
        if view == "initiatives":
            return await self.read("list_initiatives")
        if view == "automations":
            return [r for r in await self.read("list_automations") if r["status"] == "active"]
        return await self.read("get_notifications")

    def describe(self, r, view, now, projects, detail):
        if view in TASKS:
            due = local_due(r, now)
            when = (
                due.strftime("%d.%m.%Y %H:%M" if isinstance(due, datetime) else "%d.%m.%Y")
                if due
                else "Без срока"
            )
            project = projects.get(r["project_id"])
            text = f"{short(r['title'], 500 if detail else 120)}\n{STATUS[r['status']]} · {when}"
            if project:
                text += " · " + short(project, 80)
            if detail and r["description"]:
                text += "\n" + r["description"]
            return text
        if view == "goals":
            text = short(r["title"], 500 if detail else 120) + "\n" + r["progress"]
            if r["due"]:
                text += " · до " + date.fromisoformat(r["due"]).strftime("%d.%m.%Y")
            text += "\n→ " + short(r["next"], 500 if detail else 140)
            if detail:
                text += "".join("\n" + r[k] for k in ("description", "criteria", "outcome") if r[k])
            return text
        if view == "notes":
            return short(r["content"], 400)
        if view in ("projects", "active_projects"):
            return (
                short(r["name"])
                + " · "
                + STATUS.get(r["status"], "Закрыт")
                + "\n"
                + short(r["description"])
            )
        if view in JOBS:
            return f"{short(r['request'], 500 if detail else 120)}\n{STATUS.get(r['status'], 'Ожидает')} · шагов {r['done']}/{r['total']}"
        if view == "initiatives":
            return (
                short(r["reason"])
                + "\n→ "
                + short(r["action"])
                + ("\n" + r["benefit"] if detail else "")
            )
        if view == "automations":
            return short(r["config"]["name"]) + " · " + period(r["config"])
        return short(r["body"], 450)

    async def render(self, a):
        view = a["view"]
        now = await self.local_time()
        if view == "briefing":
            p = Page(await self.read("get_daily_briefing") or "Нет актуальных записей.")
            p.row(("Поручения", dict(view="assignments")), ("Инициативы", dict(view="initiatives")))
            p.row(("Обновить", a))
            return p
        items = await self.items(view, now, a.get("parent"))
        projects = {}
        if view in TASKS and any(r["project_id"] for r in items):
            with contextlib.suppress(PermissionError):
                projects = {
                    r["id"]: r["name"] for r in await self.read("get_projects", {"limit": 100})
                }
        total = max(1, (len(items) + PAGE_SIZE - 1) // PAGE_SIZE)
        index = min(a.get("page", 0), total - 1)
        back = dict(view=view, page=index, parent=a.get("parent"))
        if "key" in a:
            r = next((x for x in items if x["id"] == a["key"]), None)
            if not r or self.version(view, r) != a["version"]:
                p = Page(STALE)
            elif "tool" in a:
                return await self.mutate(a, r, now, back)
            else:
                p = Page(self.describe(r, view, now, projects, True))
                if view in TASKS:
                    self.focus(r)
                    p.row(("Выполнить", dict(a, tool="complete_task")))
                    p.row(("Перенести на завтра", dict(a, tool="update_task", day=str(now.date()))))
                elif view == "goals":
                    goal = await self.read("get_goal_progress", {"id": r["id"]})
                    if a.get("next"):
                        p.text = "**Следующий шаг**\n" + goal["next"]
                    p.row(
                        ("Связанные задачи", dict(view="linked", parent=a)),
                        ("Следующий шаг", dict(a, next=True)),
                    )
                elif view == "initiatives":
                    p.row(
                        *[
                            (ACTIONS[t], dict(a, tool=t))
                            for t in ACTIONS
                            if t.endswith("_initiative")
                        ]
                    )
                elif view in JOBS:
                    job = await self.read(
                        "get_assignment_results" if a.get("result") else "get_assignment_status",
                        {"id": r["id"]},
                    )
                    if a.get("result"):
                        result = job["result"]
                        p.text += "\n\n" + (
                            result
                            if isinstance(result, str) and result
                            else "Результат пока не готов."
                        )
                    else:
                        p.text += "".join("\n• " + step["spec"]["label"] for step in job["steps"])
                    p.row(
                        ("Статус", dict(a, result=False)),
                        ("Посмотреть результат", dict(a, result=True)),
                    )
                    controls = []
                    if r["status"] in ("running", "ready"):
                        controls.append("pause_assignment")
                    if r["status"] == "paused":
                        controls.append("resume_assignment")
                    if r["status"] not in ("completed", "cancelled", "stale"):
                        controls.append("cancel_assignment")
                    if controls:
                        p.row(*[(ACTIONS[t], dict(a, tool=t)) for t in controls])
            p.row(("← К списку", back))
            return p

        if index + 1 < total:
            self.context["next"] = dict(back, page=index + 1)
        if view in TASKS:
            if len(items) == 1:
                self.focus(items[0])
            self.context["choices"] = {
                str(i): [r["id"], r["updated_at"]]
                for i, r in enumerate(
                    items[index * PAGE_SIZE : (index + 1) * PAGE_SIZE], index * PAGE_SIZE + 1
                )
            }
        page = Page(
            f"**{TITLES[view]}** · {len(items)}" + (f" · {index + 1}/{total}" if total > 1 else "")
        )
        if not items:
            page.text += "\nНет записей."
        for n, r in enumerate(
            items[index * PAGE_SIZE : (index + 1) * PAGE_SIZE], index * PAGE_SIZE + 1
        ):
            page.text += f"\n\n{n}. " + self.describe(r, view, now, projects, False)
            if view in TASKS | JOBS | {"goals", "initiatives"}:
                action = dict(back, key=r["id"], version=self.version(view, r))
                page.row((f"{n} · Подробнее", action))
        nav = []
        if index:
            nav.append(("← Назад", dict(back, page=index - 1)))
        nav.append(("Обновить", back))
        if index + 1 < total:
            nav.append(("Далее →", dict(back, page=index + 1)))
        page.row(*nav)
        if view == "linked":
            page.row(("← К цели", a["parent"]))
        if view == "notifications":
            page.row(
                ("Инициативы", dict(view="initiatives")), ("Поручения", dict(view="assignments"))
            )
        if view == "active":
            page.row(("Все поручения", dict(view="assignments")))
        return page

    @staticmethod
    def version(view, r):
        return dump(r) if view == "initiatives" else r["updated_at"]

    async def mutate(self, a, r, now, back):
        name = a["tool"]
        args = {"id": r["id"]}
        if a["view"] in TASKS:
            args = {"task_id": r["id"]}
            if name == "update_task":
                if a["day"] != str(now.date()):
                    raise ValueError
                args.update(self.deadline(r, now, "завтра"))
        result = await self.call(name, args, a["version"])
        if name == "update_task" and result.get("ok"):
            self.moved(result, r)
        title = short(r.get("title") or r.get("request") or r.get("action"))
        if result.get("requires_confirmation"):
            p = Page(f"**Подтвердите действие**\n{ACTIONS[name]} · {title}")
            self.buttons(p, result["approval_id"], a)
        else:
            p = Page(("Готово · " + title) if result.get("ok") else DENIED)
        p.row(("← К списку", back))
        return p

    @staticmethod
    def buttons(page, key, source=None):
        page.row(
            ("Подтвердить", dict(approval=key, confirm=True, source=source)),
            ("Отклонить", dict(approval=key, confirm=False, source=source)),
        )

    def focus(self, task):
        self.context["task"] = [task["id"], task["updated_at"]]

    def moved(self, result, old):
        self.focus(result["task"])
        if not result.get("unchanged"):
            self.context["undo"] = {k: old[k] for k in ("due_at", "due_date")}

    def deadline(self, task, now, day):
        target = self.chat.tools.date_resolver.resolve(day, reference=now).due_date
        due = local_due(task, now)
        if isinstance(due, datetime):
            when = datetime.combine(target, due.timetz())
            if when.astimezone(UTC).astimezone(now.tzinfo) != when:
                raise ValueError
            return {"due_at": when.isoformat()}
        return {"due_date": target.isoformat()}

    async def previous(self, message, generation):
        # Only the immediately preceding assistant turn may supply a target.
        row = await self.db.fetch_one(
            """SELECT role,transport,metadata_json,created_at FROM messages
               WHERE conversation_id=? AND rowid < (SELECT rowid FROM messages WHERE id=?)
               ORDER BY rowid DESC LIMIT 1""",
            (self.conversation, message["id"]),
        )
        if (
            row
            and row["role"] == "assistant"
            and row["transport"] == self.transport
            and datetime.now(UTC) - datetime.fromisoformat(row["created_at"]) < LIFETIME
        ):
            data = json.loads(row["metadata_json"])
            if data.get("generation") == generation and data.get("user") == self.user:
                return data.get("fast", {})
        return {}

    async def save(self, page, generation):
        await self.chat.conversations.add_message(
            self.conversation,
            "assistant",
            page.text,
            self.transport,
            metadata=dict(private=True, fast=self.context, generation=generation, user=self.user),
        )

    async def status(self, model_only=False):
        health = {}
        with contextlib.suppress(OSError, TimeoutError):
            async with asyncio.timeout(4):
                health = await self.chat.llm.health()
        loaded = health.get("loaded_models") or (
            [health["current_model"]] if health.get("loaded") else []
        )
        if not health.get("available"):
            model = OFFLINE
        elif not loaded:
            model = NO_MODEL
        else:
            model = "Загружено · " + ", ".join(map(short, loaded))
        if model_only:
            return Page(model)
        metrics = await self.chat.telegram_status()
        active = "нет доступа"
        if await self.owner() is not None:
            with contextlib.suppress(PermissionError):
                await self.read("list_assignments")
                count = await self.db.fetch_one(
                    "SELECT count(*) AS n FROM assignments WHERE status NOT IN ('completed','cancelled','stale')"
                )
                active = str(count["n"])
        return Page(
            f"**Second Mind v{__version__}**\nCore · работает\n"
            f"Runtime · {'доступен' if health.get('available') else 'недоступен'}\n"
            f"Модель · {model}\n"
            f"Telegram · {'на связи' if metrics['api_available'] else 'нет подтверждения'}\n"
            f"Активных поручений · {active}\n"
            f"Доставка · в очереди {metrics['queued']}, ошибок {metrics['failed_deliveries']}"
        )

    def clarify(self, text):
        self.outcome = "clarification"
        return Page(text)

    async def apply(self, kind, args, previous):
        if kind in ("model", "status"):
            return await self.status(kind == "model")
        if kind == "more":
            if previous.get("next"):
                return await self.render(previous["next"])
            return self.clarify("Какой список продолжить? Можно попросить показать задачи.")
        if kind in TITLES:
            return await self.render(dict(view=kind))
        if kind == "clarify":
            return self.clarify("Ничего не изменил. Уточните действие отдельной командой.")
        now = await self.local_time()
        old = None
        if kind == "create":
            name = "create_task"
            fields = {"title": args[0]}
            label = "Создать задачу · " + args[0]
            success = "Задача создана · " + args[0]
        elif kind == "remind":
            due = self.chat.tools.date_resolver.resolve(args[0], reference=now).due_at
            if not due or due <= now or due.astimezone(UTC).astimezone(now.tzinfo) != due:
                return self.clarify("Укажите будущую дату и точное время напоминания.")
            name = "create_reminder"
            fields = dict(text=args[1], due_at=due.isoformat(), target_transport=self.transport)
            label = f"Напомнить {due:%d.%m.%Y в %H:%M} · {args[1]}"
            success = f"Напоминание создано · {args[1]} · {due:%d.%m.%Y %H:%M}"
        else:
            if kind == "undo" and "undo" not in previous:
                return self.clarify(
                    "Отменить можно только последний перенос задачи в этом диалоге."
                )
            target = (
                previous.get("choices", {}).get(args[0])
                if args and args[0]
                else previous.get("task")
            )
            if not target:
                self.context = {"choices": previous.get("choices", {})}
                return self.clarify("Какую задачу? Откройте список и укажите номер в команде.")
            old = next(
                (r for r in await self.read("get_tasks") if [r["id"], r["updated_at"]] == target),
                None,
            )
            if not old:
                return self.clarify(STALE)
            name = "complete_task" if kind == "complete" else "update_task"
            fields = {"task_id": old["id"]}
            if kind == "move":
                fields.update(self.deadline(old, now, args[1]))
                label = "Перенести на " + args[1]
                success = "Задача перенесена на " + args[1]
            elif kind == "undo":
                fields.update(previous["undo"])
                label = "Вернуть прежний срок"
                success = "Прежний срок восстановлен"
            else:
                label = "Завершить задачу"
                success = "Задача завершена"
            label += " · " + short(old["title"])
            success += " · " + short(old["title"])
        result = await self.call(name, fields, old["updated_at"] if old else None)
        if result.get("requires_confirmation"):
            self.outcome = "pending_confirmation"
            p = Page("Подтвердите действие · " + label)
            if self.transport == "telegram":
                self.buttons(p, result["approval_id"])
            else:
                p.text += "\nОткройте «MCP и инструменты» → «Подтверждения»."
            return p
        if not result.get("ok"):
            raise PermissionError
        if kind == "move":
            self.moved(result, old)
        elif kind in ("create", "undo"):
            self.focus(result["task"])
        if result.get("unchanged"):
            self.outcome = "unchanged"
            return Page("Срок уже установлен · " + short(old["title"]))
        return Page(success)

    async def handle(self, parsed, message, generation, started):
        kind, args = parsed
        await self.chat.engine.initialize()
        try:
            previous = (
                await self.previous(message, generation)
                if kind in {"more", "move", "complete", "undo"}
                else {}
            )
            page = await self.apply(kind, args, previous)
        except TimeoutError:
            self.outcome = "timeout"
            page = Page(TIMEOUT)
        except PermissionError:
            self.outcome = "denied"
            page = Page(DENIED)
        except ValueError:
            page = self.clarify("Уточните данные команды или откройте список заново.")
        await self.save(page, generation)
        await self.record(kind, started)
        return page

    async def record(self, kind, started):
        self.duration = int((time.perf_counter() - started) * 1000)
        await self.chat.logs.add(
            self.transport,
            kind,
            self.outcome,
            self.duration,
            dict(
                route="fast",
                llm_generated=False,
                llm_calls=0,
                tools=self.tools,
                result=self.outcome,
            ),
        )
