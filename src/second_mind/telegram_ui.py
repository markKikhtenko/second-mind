"""Owner-only Telegram views. Only opaque, single-use keys leave the gateway."""

import contextlib
import json
import re
import secrets
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from .automation_catalog import period
from .automation_rules import zone
from .tools import ToolContext
from .workspace_records import OPEN, dump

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
    "overdue": "Просрочено",
    "assignments": "Поручения",
    "initiatives": "Инициативы",
    "linked": "Связанные задачи",
    "active": "В работе",
}
QUICK = {
    "что сегодня": "today",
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
TASKS = {"today", "tomorrow", "week", "tasks", "overdue", "linked"}
JOBS = {"assignments", "active"}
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
    return QUICK.get(raw.rstrip("?!."))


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

    @staticmethod
    def keyboard(rows):
        if rows:
            return InlineKeyboardMarkup(
                inline_keyboard=[
                    [InlineKeyboardButton(text=title, callback_data=key) for title, key in row]
                    for row in rows
                ]
            )


class TelegramUI:
    def __init__(self, chat, user, conversation):
        self.chat = chat
        self.user = str(user)
        self.conversation = conversation
        self.db = chat.engine.db

    async def owner(self):
        state = await self.chat.profile.state()
        if self.chat.profile.authorized(state, "telegram", self.user):
            return state["generation"]
        return None

    async def call(self, name, args=None, version=None):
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
            transport="telegram",
            user_id=self.user,
            conversation_id=self.conversation,
            agent_id=agent,
            expected_version=version,
        )
        return await self.chat.tools.execute(name, args or {}, ctx)

    async def read(self, name, args=None):
        result = await self.call(name, args)
        if not result.get("ok"):
            raise PermissionError
        return result.get("result", result.get("projects"))

    async def local_time(self):
        engine = self.chat.workspace.engine
        return self.chat.clock().astimezone(zone((await engine.options()).timezone))

    async def items(self, view, now, parent):
        if view in TASKS:
            # Apply the same read policy before selecting active rows across both statuses.
            engine = self.chat.engine
            if (
                not await engine.agent_allows_tool("task", "get_tasks")
                or await engine.tool_policy("task", "get_tasks", "read") != "auto"
            ):
                raise PermissionError
            if view == "linked":
                goal = await self.read("get_goal_progress", {"id": parent["key"]})
                if goal["updated_at"] != parent["version"]:
                    raise ValueError
                linked = set(goal["task"])
            rows = await self.chat.tasks.active()
            return [
                r for r in rows if (view != "linked" or r["id"] in linked) and matches(r, view, now)
            ]
        if view == "projects":
            return await self.read("get_projects", {"limit": 100})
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
        if view == "projects":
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
                tomorrow = now.date() + timedelta(days=1)
                due = local_due(r, now)
                if isinstance(due, datetime):
                    args["due_at"] = datetime.combine(tomorrow, due.timetz()).isoformat()
                else:
                    args["due_date"] = tomorrow.isoformat()
        result = await self.call(name, args, a["version"])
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

    async def pending(self, key):
        row = await self.chat.engine.get_approval(key)
        if (
            not row
            or row["status"] != "pending"
            or row["transport"] != "telegram"
            or row["user_id"] != self.user
            or row["conversation_id"] != self.conversation
        ):
            raise ValueError
        return row

    async def resolve(self, a):
        row = await self.pending(a["approval"])
        key = row["id"]
        source = a.get("source")
        if not a["confirm"]:
            changed = await self.db.execute(
                "UPDATE tool_approvals SET status='denied',resolved_at=? WHERE id=? AND status='pending'",
                (datetime.now(UTC).isoformat(), key),
            )
            p = Page("Действие отклонено." if changed else STALE)
        else:
            version = None
            if source:
                now = await self.local_time()
                items = await self.items(source["view"], now, source.get("parent"))
                r = next((x for x in items if x["id"] == source["key"]), None)
                if (
                    not r
                    or self.version(source["view"], r) != source["version"]
                    or source.get("day", str(now.date())) != str(now.date())
                ):
                    raise ValueError
                version = source["version"]
            elif row["tool_name"] in ("complete_task", "update_task"):
                task = await self.chat.tasks.get(row["arguments"]["task_id"])
                if not task or task["status"] not in OPEN or task["updated_at"] > row["created_at"]:
                    raise ValueError
                version = task["updated_at"]
            elif row["tool_name"] in self.chat.tools.automation_mutations and row["arguments"].get(
                "id"
            ):
                current = await self.db.fetch_one(
                    "SELECT updated_at FROM automations WHERE id=?", (row["arguments"]["id"],)
                )
                if not current or current["updated_at"] > row["created_at"]:
                    raise ValueError
            result = await self.chat.tools.approve(key, expected_version=version)
            p = Page(
                "Действие подтверждено и выполнено."
                if result.get("ok")
                else "Действие не выполнено. Проверьте состояние и разрешения."
            )
        if source:
            p.row(("← К списку", {k: source[k] for k in ("view", "page", "parent")}))
        if a.get("remaining"):
            await self.prompts(p, a["remaining"])
        return p

    async def reply(self, result):
        """Use actual ToolEvents or an Automation Agent preview, never model-proposed actions."""
        events = getattr(result, "tool_events", [])
        approvals = [
            e.result["approval_id"] for e in events if e.result.get("requires_confirmation")
        ]
        if approvals:
            p = Page("**Требуется подтверждение**")
            await self.prompts(p, approvals)
            return p
        if any(not e.result.get("ok") for e in events):
            return Page("Часть действий не выполнена. Проверьте данные и разрешения.")
        if getattr(result, "automation_approval", None):
            row = await self.pending(result.automation_approval)
            preview = result.text.rsplit("\nПодтвердить /confirm ", 1)[0]
            p = Page(preview.replace("telegram " + self.user, "Telegram · этот чат"))
            self.buttons(p, row["id"])
            return p
        return Page(result.text)

    async def prompts(self, p, approvals):
        for n, key in enumerate(approvals, 1):
            row = await self.pending(key)
            args = row["arguments"]
            name = row["tool_name"]
            label = ACTIONS.get(
                name,
                {
                    "create_task": "Создать задачу",
                    "save_memory": "Сохранить в памяти",
                    "create_reminder": "Создать напоминание",
                    "send_telegram_message": "Отправить сообщение",
                }.get(name),
            )
            if not label:
                spec = self.chat.tools.specs.get(name)
                label = short(spec.description) if spec else "Операция"
            details = " · ".join(
                short(v, 300)
                for k, v in args.items()
                if isinstance(v, str)
                and not k.endswith("id")
                and k not in ("token", "password", "api_key")
            )
            if args.get("task_id") and (task := await self.chat.tasks.get(args["task_id"])):
                details = short(task["title"]) + " · " + details
            p.text += f"\n{n}. {label} · {details}"
            if len(approvals) == 1:
                self.buttons(p, key)
            else:
                remaining = [other for other in approvals if other != key]
                p.row(
                    (f"Подтвердить {n}", dict(approval=key, confirm=True, remaining=remaining)),
                    (f"Отклонить {n}", dict(approval=key, confirm=False, remaining=remaining)),
                )
