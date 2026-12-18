"""One command surface for Desktop, Telegram, Tool Registry and MCP."""

import json
import re
from datetime import UTC, datetime, timedelta
from typing import Literal

from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import Field

from .automation_catalog import ACTIONS, LABELS, READS, WRITES, period, preset
from .automation_rules import Automation, Options, RuleError, Strict, next_time, zone
from .tools import ToolContext


class Key(Strict):
    id: str = Field(min_length=1, max_length=64)


class Search(Strict):
    query: str = Field(min_length=1, max_length=1200)


class Create(Strict):
    config: Automation


class Edit(Create, Key):
    pass


class Save(Create):
    id: str | None = None
    confirmed: bool = Field(False, strict=True)
    active: bool = True


class Pause(Key):
    until: datetime | None = None


class Operation(Strict):
    action: Literal["run", "pause", "resume", "cancel", "clone", "archive", "delete", "check"]
    confirmed: bool = Field(False, strict=True)


class Notice(Strict):
    action: Literal["archive", "read"]


def get_time(text):
    match = re.search(r"(?:\bв|\bна)\s+(\d{1,2})(?::(\d{2}))?(?:\s+(вечера|дня))?\b", text)
    if match:
        hour = int(match[1])
        return f"{hour + (12 if match[3] and hour < 12 else 0):02}:{match[2] or '00'}"
    return "19:00" if "вечер" in text else None


def interpret(text, now, tz):
    raw = text.casefold()
    if re.search(r"\bцен[ауыое]", raw):
        raise RuleError(
            "Для цены выберите шаблон и укажите JSON API, артикул и валюту или подключите MCP"
        )
    source = next(
        (
            key
            for word, key in (
                ("диск", "disk"),
                ("календар", "calendar"),
                ("встреч", "calendar"),
                ("релиз", "github"),
                ("верси", "github"),
                ("просроч", "overdue"),
                ("задач", "tasks"),
                ("напом", "reminder"),
                ("вечер", "evening"),
                ("сводк", "morning"),
            )
            if word in raw
        ),
        None,
    )
    if not source:
        return None
    d = preset(source)
    d.update(instruction=text, timezone=tz)
    if source == "reminder":
        d["name"] = text[:90]
    if source == "github" and "second mind" not in raw:
        repo = re.search(r"[\w.-]+/[\w.-]+", text)
        if not repo:
            raise RuleError("Уточните репозиторий GitHub в формате owner/repo")
        d["endpoint"] = repo[0]
    if source == "disk":
        threshold = re.search(r"(меньше|ниже|менее|больше)\s*(\d+(?:[.,]\d+)?)\s*ги?б", raw)
        d["conditions"] = (
            [
                {
                    "op": "gt" if threshold[1] == "больше" else "lt",
                    "target": float(threshold[2].replace(",", ".")),
                }
            ]
            if threshold
            else []
        )
    if value := get_time(raw):
        d["time"] = value
    days = [
        i
        for i, day in enumerate(
            ("понедельник", "вторник", "среду", "четверг", "пятниц", "суббот", "воскресен")
        )
        if day in raw
    ]
    every = re.search(r"каждые?\s*(\d+)\s*(час|мин)", raw)
    if "завтра" in raw and "кажд" not in raw:
        if not value:
            raise RuleError("Уточните время запуска")
        d.update(
            schedule="once", at=f"{now.astimezone(zone(tz)).date() + timedelta(days=1)}T{value}"
        )
    elif every:
        d.update(schedule="interval", minutes=int(every[1]) * (60 if every[2] == "час" else 1))
    elif days or "каждую неделю" in raw:
        d.update(schedule="weekly", days=days or [now.astimezone(zone(tz)).weekday()])
    elif "будн" in raw or "рабочи" in raw:
        d["schedule"] = "weekdays"
    elif not re.search("кажд|ежеднев|раз в день", raw):
        return None
    return Automation.model_validate(d)


class AutomationCommands:
    def __init__(self, core):
        self.core = core
        self.engine = core.automations
        core.tools.automation_mutations = set(WRITES)
        for name in READS + WRITES:
            schema = {
                "create_automation": Create,
                "update_automation": Edit,
                "pause_automation": Pause,
                "search_automations": Search,
            }.get(
                name,
                Strict
                if name
                in (
                    "list_automations",
                    "get_upcoming_runs",
                    "get_notifications",
                    "get_daily_briefing",
                    "get_weekly_review",
                )
                else Key,
            )

            async def handler(args, ctx, operation=name):
                return {"ok": True, "result": await self.invoke(operation, args, ctx)}

            core.tools._add(
                name,
                name.replace("_", " "),
                schema,
                handler,
                "external" if name in WRITES else "read",
            )

    async def invoke(self, name, args, ctx):
        e = self.engine
        if name in WRITES and not ctx.confirmed_action_id:
            raise RuleError("Требуется подтверждение")
        if name in ("get_daily_briefing", "get_weekly_review"):
            source = "week" if name == "get_weekly_review" else "morning"
            return (
                await e.sources.briefing(
                    Automation(**preset(source), timezone=(await e.options()).timezone),
                    e.clock(),
                    include_workspace=self.core.chat.profile.authorized(
                        await self.core.chat.profile.state(), ctx.transport, ctx.user_id
                    ),
                )
            )[1]
        if name == "get_notifications":
            return await e.notifications.recent()
        if name == "mark_notification_read":
            return await e.db.execute("UPDATE notifications SET is_read=1 WHERE id=?", (args.id,))
        if name in ("search_automations", "list_automations", "get_upcoming_runs"):
            rows = await e.listing()
            if name == "search_automations":
                rows = [r for r in rows if args.query.casefold() in r["config"]["name"].casefold()]
            if name == "get_upcoming_runs":
                rows = [r for r in rows if r["next_at"] and r["status"] == "active"]
            return rows[:100]
        if name in ("create_automation", "update_automation"):
            if args.config.source in ("local_file","local_folder"):
                raise RuleError("Выберите локальный источник в Desktop")
            return await e.save(args.config, getattr(args, "id", None), confirmed=True)
        if name == "get_automation_history":
            return await e.history(args.id)
        if name == "get_automation":
            return await e.get(args.id)
        if name == "check_source_status":
            c = Automation.model_validate((await e.get(args.id))["config"])
            await e.validate(c)
            return {"source": c.source, "configured": True}
        return await e.control(args.id, name.split("_")[0], getattr(args, "until", None))

    async def parse(self, text):
        e = self.engine
        tz = (await e.options()).timezone
        if len(text) > 1200:
            raise RuleError("Сократите поручение до 1200 символов")
        basic = interpret(text, e.clock(), tz)
        if basic:
            return basic
        agent = await self.core.agent_engine.get_agent("automation")
        if not agent or not agent["enabled"]:
            raise RuleError("Включите Automation Agent")
        schema = {
            "type": "function",
            "function": {
                "name": "propose",
                "description": "Draft a read-only automation for preview",
                "parameters": Automation.model_json_schema(),
            },
        }
        try:
            async with self.core.model_lock:
                result = await self.core.chat._complete(
                    [
                        {
                            "role": "system",
                            "content": agent["system_prompt"]
                            + f" Now {e.clock().isoformat()}, zone {tz}. Only propose. Never choose new permissions. Ask if ambiguous.",
                        },
                        {"role": "user", "content": text},
                    ],
                    [schema],
                    agent,
                )
            (call,) = result["tool_calls"]
            raw = call["function"]["arguments"]
            d = json.loads(raw) if isinstance(raw, str) else raw
            if (
                d.get("source") in ("local_file","local_folder","mcp", "memory", "price", "json", "http", "github", "rss")
                or d.get("action", "report") != "report"
            ):
                raise RuleError("Подтвердите источник и действие через конструктор")
            d.update(
                channels=["center", "desktop"],
                agent="automation",
                instruction=text,
                autonomy=1,
                local_http=False,
                memory_query="",
                timezone=tz,
            )
            return Automation.model_validate(d)
        except RuleError:
            raise
        except Exception as exc:
            raise RuleError(
                "Уточните расписание и источник или выберите шаблон. Модель не вернула проверяемую конфигурацию"
            ) from exc

    async def handle(self, text, transport, conversation, user):
        raw = text.strip().casefold()
        command = raw.partition(" ")[0].split("@")[0]
        if command in ("/confirm", "/deny", "/подтвердить", "/отклонить"):
            approval = await self.core.agent_engine.get_approval(text.partition(" ")[2].strip())
            if (
                approval
                and (approval["tool_name"] in WRITES or approval["tool_name"] in getattr(self.core.tools,"workspace_names",()))
                and transport == "telegram"
                and (
                    approval["transport"] != transport
                    or approval["user_id"] != user
                    or approval["conversation_id"] != conversation
                )
            ):
                return "Подтверждение относится к другому диалогу."
            return None
        listing = command == "/automations" or "какие автоматизац" in raw
        manage = re.match(
            r"^(приостанови|поставь на паузу|запусти|возобнови|измени время|отключи уведомления|отмени запуск|архивируй)",
            raw,
        )
        create = (
            command == "/automation"
            or re.search(r"завтра в \d+.*напомни", raw)
            or re.search(r"\b(кажд\w+|ежедневно|раз в день|следи за ценой)\b", raw)
        )
        if command in ("/task", "/remember", "/tasks", "/задача", "/запомни", "/задачи"):
            return None
        if not (listing or manage or create or command in ("/briefing", "/notifications")):
            return None
        await self.core.agent_engine.initialize()
        e = self.engine
        ctx = ToolContext(
            transport=transport, conversation_id=conversation, user_id=user, agent_id="automation"
        )
        try:
            if command in ("/briefing", "/notifications") or listing:
                tool = (
                    "list_automations"
                    if listing
                    else "get_notifications"
                    if command == "/notifications"
                    else "get_daily_briefing"
                )
                output = await self.core.tools.execute(tool, {}, ctx)
                if not output.get("ok"):
                    return "Нет разрешения на чтение"
                items = output["result"]
                if listing:
                    return (
                        "\n".join(
                            f"• {r['config']['name']} · {period(r['config'])}"
                            for r in items
                            if r["status"] == "active"
                        )
                        or "Нет активных заданий"
                    )
                if command == "/notifications":
                    return "\n".join(r["body"] for r in items[:8]) or "Нет уведомлений"
                return items
            if manage:
                words = re.findall(r"\w{3,}", raw[len(manage[0]) :])
                candidates = []
                for row in await e.listing():
                    if row["status"] == "archived":
                        continue
                    name = row["config"]["name"].casefold()
                    score = sum(w[:4] in name for w in words)
                    if score:
                        candidates.append((score, row))
                if not candidates and "этой проверке" in raw:
                    approvals = await self.core.db.fetch_one(
                        """SELECT arguments_json,result_json FROM tool_approvals
                        WHERE conversation_id=? AND status='completed' AND agent_id='automation' ORDER BY created_at DESC LIMIT 1""",
                        (conversation,),
                    )
                    if approvals:
                        params = json.loads(approvals["arguments_json"])
                        result = json.loads(approvals["result_json"] or "{}").get("result") or {}
                        ref = params.get("id") or result.get("id")
                        if ref:
                            candidates.append((1, await e.get(ref)))
                if not candidates:
                    return (
                        "Уточните название задания из /automations"
                        if "автоматизац" in raw or "сводк" in raw
                        else None
                    )
                best = max(score for score, _ in candidates)
                rows = [r for score, r in candidates if score == best]
                if len(rows) > 1:
                    return "Уточните задание · " + ", ".join(r["config"]["name"] for r in rows)
                row = rows[0]
                args = {"id": row["id"]}
                c = Automation.model_validate(row["config"])
                action = manage[0]
                name = {
                    "приостанови": "pause_automation",
                    "поставь на паузу": "pause_automation",
                    "возобнови": "resume_automation",
                    "запусти": "run_automation",
                    "отмени запуск": "cancel_automation_run",
                    "архивируй": "archive_automation",
                }.get(action, "update_automation")
                if name == "update_automation":
                    if action == "измени время":
                        if not get_time(raw) or c.schedule not in (
                            "daily",
                            "weekly",
                            "monthly",
                            "weekdays",
                        ):
                            return "Укажите время календарного запуска, например в 08:30."
                        c.time = get_time(raw)
                    else:
                        c.mode = "silent"
                    args["config"] = c.model_dump(mode="json")
                elif name == "pause_automation" and " до " in raw:
                    until = self.core.tools.date_resolver.resolve(
                        raw.split(" до ")[1], reference=e.clock().astimezone(zone(c.timezone))
                    )
                    args["until"] = (
                        (
                            until.due_at
                            or datetime.combine(
                                until.due_date, datetime.min.time(), zone(c.timezone)
                            )
                        )
                        .astimezone(UTC)
                        .isoformat()
                    )
            else:
                c = await self.parse(text.removeprefix("/automation ").strip())
                if transport == "telegram":
                    c.channels = ["center", "telegram"]
                    c.recipient = user or ""
                name = "create_automation"
                action = "Создать"
                args = {"config": c.model_dump(mode="json")}
            if name in (
                "create_automation",
                "update_automation",
                "run_automation",
                "resume_automation",
            ):
                await e.validate(c)
            result = await self.core.tools.execute(name, args, ctx)
            if result.get("requires_confirmation"):
                key = result["approval_id"]
                instant = next_time(c, e.clock())
                when = (
                    instant.astimezone(zone(c.timezone)).strftime("%d.%m %H:%M")
                    if instant
                    else period(c.model_dump(mode="json"))
                )
                conditions = " " + c.logic + " "
                rules = conditions.join(
                    f"{r.field} {r.op} {r.target if r.target is not None else ''}"
                    for r in c.conditions
                )
                return (
                    f"{action} · {c.name}\n{rules or 'Без условий'}\n{c.instruction[:300]}"
                    f"\n{period(c.model_dump(mode='json'))} · {c.timezone} · {when}\n"
                    f"{LABELS[c.source]} {c.endpoint or c.tool} · {ACTIONS[c.action]} · {c.mode}\n"
                    f"{', '.join(c.channels)} {c.recipient}\n{args.get('until', '')}\n"
                    f"Подтвердить /confirm {key}\nОтклонить /deny {key}"
                )
            return "Проверьте разрешения Automation Agent."
        except RuleError as exc:
            return str(exc)
        except (ValueError, TypeError):
            return "Уточните дату, источник и условие запуска."


def register_api(router, core):
    e = core.automations

    @router.get("/automations")
    async def center():
        rows = await e.listing()
        agents = await core.agent_engine.list_agents()
        return {
            "items": rows,
            "history": await e.history(),
            "metrics": await e.metrics(),
            "settings": await e.options(),
            "notifications": await e.notifications.recent(),
            "recipients": core.settings.telegram_allowed_user_ids,
            "agents": [a["id"] for a in agents if a["enabled"]],
            "skills": [s["id"] for s in await core.agent_engine.list_skills(enabled=True)],
            "tools": [
                r["id"]
                for r in await core.db.fetch_all("""SELECT t.id FROM integration_tools t JOIN integrations i ON i.id=t.integration_id
            WHERE t.enabled=1 AND t.available=1 AND i.enabled=1 AND t.operation_type='read' AND json_extract(metadata_json,'$.annotations.readOnlyHint')=1""")
                if r["id"] in core.tools.specs
            ],
        }

    @router.get("/automations/upcoming")
    async def upcoming():
        return [r for r in await e.listing() if r["status"] == "active" and r["next_at"]]

    @router.get("/automations/briefing")
    async def briefing(period: Literal["morning", "evening", "week"] = "morning"):
        c = Automation(**preset(period), timezone=(await e.options()).timezone)
        return {"text": (await e.sources.briefing(c, e.clock()))[1]}

    @router.get("/notifications")
    async def notices():
        return await e.notifications.recent()

    @router.get("/automations/history")
    async def history(id: str | None = None):
        return await e.history(id)

    @router.put("/automations/settings")
    async def settings(payload: Options):
        return await e.configure(payload)

    @router.post("/automations/parse")
    async def parse(payload: Search):
        try:
            return await core.chat.automation_commands.parse(payload.query)
        except RuleError:
            raise
        except ValueError as exc:
            raise RuleError("Уточните расписание или источник данных") from exc

    @router.post("/automations/preview")
    async def preview(payload: Automation):
        return await e.preview(payload)

    @router.post("/automations")
    async def save(payload: Save):
        return await e.save(payload.config, payload.id, payload.active, payload.confirmed)

    @router.post("/automations/{aid}/control")
    async def control(aid: str, payload: Operation):
        if payload.action in ("resume", "delete", "run") and not payload.confirmed:
            raise HTTPException(409, "Подтвердите действие")
        return await e.control(aid, payload.action)

    @router.get("/automations/{aid}")
    async def get(aid: str):
        return await e.get(aid)

    @router.post("/notifications/pop")
    async def pop():
        return await e.notifications.pop()

    @router.post("/notifications/{nid}")
    async def notice(nid: str, payload: Notice):
        return await e.db.execute(
            "UPDATE notifications SET is_read=1,archived=? WHERE id=?",
            (payload.action == "archive", nid),
        )


async def rejected(_: Request, exc: Exception):
    detail = str(exc) if isinstance(exc, RuleError) else "Проверьте поля и расписание"
    return JSONResponse(status_code=422, content={"detail": detail})
