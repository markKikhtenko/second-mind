"""Owner-only Telegram callbacks and delivery of Core responses."""

from datetime import UTC, datetime

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from .fast_commands import ACTIONS, STALE, FastCommands, Page, short
from .user_errors import INTEGRATION, TIMEOUT
from .workspace_records import OPEN


def keyboard(rows):
    if rows:
        return InlineKeyboardMarkup(
            inline_keyboard=[
                [InlineKeyboardButton(text=title, callback_data=key) for title, key in row]
                for row in rows
            ]
        )


class TelegramUI(FastCommands):
    def __init__(self, chat, user, conversation):
        super().__init__(chat, "telegram", str(user), conversation)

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
        if any(e.result.get("timeout") for e in events):
            return Page(TIMEOUT)
        if any(
            not e.result.get("ok") and e.name.startswith(("integration__", "mcp__")) for e in events
        ):
            return Page(INTEGRATION)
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
